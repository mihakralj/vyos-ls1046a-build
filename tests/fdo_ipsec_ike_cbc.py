r"""W1-1: real IKEv2/ESP with FDO Phase 1 and a strongSwan 6.1 software peer.

Run this file as a CLI, not through the shared bench runner. Stage this same
file on both endpoints. Use the existing ASK_{DUT,WAN}_SSH_{HOST,USER,KEY}
and ASK_SSH_KNOWN_HOSTS environment for management, and optionally
ASK_WAN_NETNS for a dedicated peer namespace. Example:

  python3 tests/fdo_ipsec_ike_cbc.py --dut-script /path/to/fdo_ipsec_ike_cbc.py \
    --peer-script /path/to/fdo_ipsec_ike_cbc.py --dut-if eth4 --peer-if testwan \
    --dut-outer 198.18.237.1 --peer-outer 198.18.237.2 \
    --dut-inner 198.18.238.1 --peer-inner 198.18.238.2 \
    --cold-boot-id <operator-attested-boot-uuid> --image /boot/<test-image>

The operator must cold power-cycle the named test image with fdo.ipsec=1
(kernel command line, or `options fdo ipsec=1 ipsec_ports=<mask>` in
/etc/modprobe.d), steering off and IPv4 offload on the DUT test port.
`fdo.ipsec_ports` limits the offer to the test port's FMan RX port ID. A boot UUID binds the
attestation to one boot; Linux cannot independently prove a cold power cycle.
Reserve both endpoint network contexts exclusively. Pre-provision directly
connected outer addresses on the named ports and inner /32s on loopback,
with routes to both remote addresses by the test ports. The selected path
must allow IKE, native ESP and test ICMP without NAT. This test never changes
interfaces, routes, firewall rules, services, or standing IKE configuration.
It refuses existing IKE listeners or XFRM objects and does not change them.
Keep every other ESP-offload-capable DUT interface down throughout the test:
stock strongSwan installs IKE bypass policies on all active ESP offload
interfaces. If the management port advertises ESP offload, this harness
refuses to start; do not change eth0 to make this gate pass.
Both sides need charon-systemd, swanctl and kernel-netlink/socket-default.
The daemon config and VICI socket live in a private directory under
/etc/swanctl, away from conf.d. The ephemeral PSK stays in an anonymous
memory-backed file. The only traffic is one bounded, paced ping stream.

Host-only checks: pytest --noconftest -m host tests/fdo_ipsec_ike_cbc.py.
Natural expiry, forced replay/reordering, hardware resource reclamation
and a separate kernel/debugfs key audit are not qualified by this test.
"""

from contextlib import ExitStack
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import resource
import secrets
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid

if __name__ != "__main__":
    import pytest

    pytestmark = pytest.mark.host


IKE, CHILD, REQID = "fdo-w11", "fdo-w11-cbc", 50217
SUITE = "AES_CBC-128/HMAC_SHA2_256_128"
REKEY_DELAY = 12
PROBES = 2500
MIN_PACKETS = 100
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
BENCH = ipaddress.IPv4Network("198.18.0.0/15")


class GateError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise GateError(message)


def run(*argv, timeout=5, pass_fds=()):
    # Never propagate command output, environment, or input in an exception.
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                                pass_fds=pass_fds)
    except (OSError, subprocess.TimeoutExpired):
        raise GateError(f"{Path(argv[0]).name} could not complete within its budget") from None
    require(result.returncode == 0, f"{Path(argv[0]).name} {argv[1]} exited {result.returncode}")
    return result.stdout


def swanctl_version(text):
    found = re.search(r"^strongSwan (\d+\.\d+\.\d+) swanctl$", text, re.M)
    return found[1] if found else None


def boot_gate(boot_id, cmdline, ipsec, steer, features, expected_boot, expected_image):
    require(boot_id == expected_boot, "DUT boot UUID does not match the operator's cold boot")
    args = cmdline.split()
    require([a for a in args if a.startswith("vyos-union=")] == [f"vyos-union={expected_image}"],
            "DUT is not running the requested VyOS test image")
    # The parameter is 0444, so Y was set when fdo.ko loaded in this boot, from the
    # command line or from /etc/modprobe.d; a contradicting command line is refused.
    stale_ask = [a for a in args if re.match(r"^ask\.[A-Za-z0-9_]+=", a)]
    require(not stale_ask,
            f"stale ask.*= cmdline parameter(s) ignored by fdo.ko: {' '.join(stale_ask)}")
    require([a for a in args if a.startswith("fdo.ipsec=")] in ([], ["fdo.ipsec=1"]) and ipsec == "Y",
            "DUT must load fdo.ko with ipsec=1 and expose it as enabled")
    require(steer == "N", "DUT IPsec steering must be off for Phase 1")
    require(re.search(r"^\s*esp-hw-offload:\s+on\b", features, re.M),
            "DUT test interface does not offer ESP hardware offload")


def xfrm_mib(path=Path("/proc/net/xfrm_stat")):
    try:
        values = dict(line.split() for line in path.read_text().splitlines())
    except FileNotFoundError:
        raise GateError("XFRM error counters unavailable; CONFIG_XFRM_STATISTICS is required") from None
    require({"XfrmInStateProtoError", "XfrmInStateSeqError"} <= values.keys(),
            "expected receive-side XFRM error accounting not available")
    return values


def connection(local, remote, inner, far_inner, hardware, secret):
    return f"""
connections {{
 {IKE} {{
  version = 2
  local_addrs = {local}
  remote_addrs = {remote}
  proposals = aes128-sha256-prfsha256-modp2048
  mobike = no
  rekey_time = 0
  reauth_time = 0
  local {{ auth = psk
           id = {local} }}
  remote {{ auth = psk
            id = {remote} }}
  children {{
   {CHILD} {{
    local_ts = {inner}/32
    remote_ts = {far_inner}/32
    esp_proposals = aes128-sha256-noesn
    reqid = {REQID}
    replay_window = 32
    rekey_time = 0
    life_time = 600s
    hw_offload = {"auto" if hardware else "no"}
   }}
  }}
 }}
}}
secrets {{ ike-test {{ id-1 = {local}
                     id-2 = {remote}
                     secret = 0x{secret} }} }}
"""


def negotiated(text):
    """Only return the installed CHILD IDs, SPI identities and negotiated suite."""
    header = re.search(rf"^{IKE}: #(\d+), ESTABLISHED, IKEv2,", text, re.M)
    result = []
    if header:
        for stanza in re.split(r"(?m)(?=^  \S+: #)", text)[1:]:
            child = re.match(rf"  {CHILD}: #(\d+), reqid {REQID}, INSTALLED, (\S+), ESP:(\S+)", stanza)
            if not child:
                continue
            spis = dict(re.findall(r"^    (in|out)\s+([0-9a-f]{8}),", stanza, re.M))
            require(set(spis) == {"in", "out"} and all(int(v, 16) for v in spis.values()),
                    "installed CHILD lacks its SPI pair")
            require(child.groups()[1:] == ("TUNNEL", SUITE), "wrong negotiated ESP mode or suite")
            result.append({"ike": int(header[1]), "child": int(child[1]), "suite": SUITE, **spis})
    return result


def state_rows(text, local, remote):
    """Sanitize iproute2's nokeys output; match reqid and both outer addresses."""
    rows = {}
    for stanza in re.split(r"(?m)(?=^src )", text):
        outer = re.match(r"src (\S+) dst (\S+)", stanza)
        if not outer or outer.groups() not in ((local, remote), (remote, local)):
            continue
        esp = re.search(rf"\bproto esp spi 0x([0-9a-f]{{8}})\b[^\n]*\breqid {REQID}\b", stanza)
        if not esp:
            continue
        direction = "out" if outer[1] == local else "in"
        offload = re.search(r"^\s*crypto offload parameters:\s+dev (\S+) dir (in|out)(?: mode (\S+))?",
                            stanza, re.M)
        packets = re.search(r"lifetime current:\s*\d+\(bytes\),\s*(\d+)\(packets\)", stanza)
        errors = re.search(r"stats:\s*replay-window (\d+) replay (\d+) failed (\d+)", stanza)
        window = re.search(r"^\s*replay-window (\d+)", stanza, re.M)
        key = f"{direction}/{esp[1]}"
        require(key not in rows, "ambiguous XFRM state identity")
        rows[key] = {
            "offload": (list(offload.groups()) if offload else
                        ["unknown"] if "offload parameters:" in stanza else None),
            "packets": int(packets[1]) if packets else None,
            "errors": list(map(int, errors.groups())) if errors else None,
            "window": int(window[1]) if window else None,
            "suite_ok": bool(re.search(r"^\s*enc cbc\(aes\) <<Keys hidden>>\s*$", stanza, re.M)
                             and re.search(r"^\s*auth-trunc hmac\(sha256\) <<Keys hidden>> 128\s*$",
                                           stanza, re.M)
                             and re.search(r"\bmode tunnel\b", stanza)
                             and not re.search(r"^\s*encap |\bflag [^\n]*\besn\b", stanza, re.M)),
        }
    return rows


def admitted(view, child, interface):
    """Enforce exact SPI-side match, packet offload on DUT, software on peer."""
    keys = [f"{d}/{child[d]}" for d in ("in", "out")]
    if not set(keys) <= view.keys():
        return None
    counts = {}
    for direction, key in zip(("in", "out"), keys):
        row = view[key]
        want = [interface, direction, "packet"] if interface else None
        require(row["offload"] == want, f"{key}: expected {want!r}, saw {row['offload']!r}")
        require(row["suite_ok"] and (direction == "out" or row["window"] == 32),
                f"{key}: unexpected XFRM transform, mode, or inbound replay window")
        require(row["packets"] is not None and row["errors"] == [0, 0, 0],
                f"{key}: missing accounting or an SA replay/integrity error")
        counts[direction] = row["packets"]
    return counts


def transition(view, old, new):
    """Rekeyed outbound state may go first; the old inbound must overlap."""
    require(new["ike"] == old["ike"] and new["child"] != old["child"]
            and all(new[d] != old[d] for d in ("in", "out")),
            "replacement is not a new CHILD on the same IKE SA")
    old_in, old_out = (f"{d}/{old[d]}" for d in ("in", "out"))
    if old_in in view and f"in/{new['in']}" in view:
        return "overlap"
    if old_in not in view and old_out not in view:
        return "retired"
    return "pending"


def stop_owned(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


def wait_for(predicate, seconds, message):
    deadline = time.monotonic() + seconds
    while True:
        value = predicate()
        if value:
            return value
        require(time.monotonic() < deadline, message)
        time.sleep(0.15)


class Side:
    def __init__(self, args):
        self.args = args
        self.boot = BOOT_ID.read_text().strip()
        self.hardware = bool(args.cold_boot_id)
        self.daemon = None
        self.ping = None
        self.uri = None

    def raw_states(self):
        return run("ip", "-s", "xfrm", "state", "list", "nokeys")

    def idle(self):
        require(not self.raw_states().strip() and not run("ip", "xfrm", "policy", "list").strip(),
                "XFRM context is not empty; existing objects will not be reused or deleted")
        require(not run("ss", "-Hlun", "( sport = :500 or sport = :4500 )").strip(),
                "IKE port already in use; the existing listener will not be used or stopped")

    def safe_offload_scope(self):
        # kernel-netlink's IKE bypass scan ignores charon.interfaces_use.
        # Never let this test program an offloaded policy on a foreign port.
        for link in json.loads(run("ip", "-j", "link", "show", "up")):
            dev = link["ifname"]
            if dev != self.args.interface:
                require(not re.search(r"^\s*esp-hw-offload:\s+on\b", run("ethtool", "-k", dev), re.M),
                        f"strongSwan could install an IKE bypass on non-test interface {dev}")

    def preflight(self):
        a = self.args
        require(os.geteuid() == 0, "root is required in the reserved network context")
        xfrm_mib()
        tools = ["ip", "ss", "swanctl", "charon-systemd", "ping"]
        if self.hardware:
            tools += ["ethtool"]
        missing = [tool for tool in tools if not shutil.which(tool)]
        require(not missing, "missing required programs: " + ", ".join(missing))
        require(Path("/etc/swanctl").is_dir(), "missing /etc/swanctl for the private test config")
        if self.hardware:
            require(os.path.samefile("/proc/self/ns/net", "/proc/1/ns/net"),
                    "DUT test must run in its initial network namespace")
            params = Path("/sys/module/fdo/parameters")
            boot_gate(self.boot, Path("/proc/cmdline").read_text(),
                      (params / "ipsec").read_text().strip(), (params / "ipsec_steer").read_text().strip(),
                      run("ethtool", "-k", a.interface), a.cold_boot_id, a.image)
            self.safe_offload_scope()
        for dev, address in ((a.interface, a.local), ("lo", a.inner)):
            links = json.loads(run("ip", "-j", "-4", "address", "show", "dev", dev))
            require(len(links) == 1 and "UP" in links[0]["flags"] and any(
                row["local"] == address and (dev != "lo" or row["prefixlen"] == 32)
                for row in links[0]["addr_info"]), f"missing required test address on {dev}")
        for source, dest in ((a.local, a.remote), (a.inner, a.far_inner)):
            route, = json.loads(run("ip", "-j", "route", "get", dest, "from", source))
            require(route.get("dev") == a.interface, f"route from {source} to {dest} uses the wrong device")
            if source == a.local:
                require(not route.get("gateway"), "outer ESP peer must be directly connected")
        self.idle()
        # `swanctl --version` needs a running daemon; `--help` names the local build.
        version = swanctl_version(run("swanctl", "--help"))
        require(version is not None, "unable to identify strongSwan version")
        require(self.hardware or version.startswith("6.1."), "W1-1 requires a strongSwan 6.1 peer")
        return {"boot_id": self.boot, "kernel": os.uname().release, "strongswan": version,
                "image": a.image if self.hardware else None}

    def swan(self, op, *args, timeout=5, pass_fds=()):
        require(self.daemon is not None and self.daemon.poll() is None, "private IKE daemon stopped")
        return run("swanctl", op, "--uri", self.uri, *args, timeout=timeout, pass_fds=pass_fds)

    def load_config(self, secret):
        a = self.args
        fd = os.memfd_create("w11-swanctl", os.MFD_CLOEXEC)
        with os.fdopen(fd, "w", encoding="ascii") as config:
            config.write(connection(a.local, a.remote, a.inner, a.far_inner, self.hardware, secret))
            config.flush()
            path = f"/proc/self/fd/{fd}"
            loaded = self.swan("--load-conns", "--file", path, pass_fds=(fd,))
            require(f"loaded connection '{IKE}'" in loaded, "private test connection was not loaded")
            self.swan("--load-creds", "--noprompt", "--file", path, pass_fds=(fd,))

    def start(self, stack, secret):
        self.idle()
        if self.hardware:
            self.safe_offload_scope()
        require(re.fullmatch(r"[a-f0-9]{64}", secret), "invalid ephemeral credential")
        os.chdir("/etc/swanctl")
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="ask-w11-", dir="."))).absolute()
        self.uri = f"unix://{root}/vici"
        daemon = root / "strongswan.conf"
        plugins = "\n".join(f"  {name} {{ load = yes }}" for name in
                            ("aes", "sha2", "hmac", "kdf", "nonce", "random", "gmp", "openssl"))
        # The software peer need not scan its interfaces for hardware bypass.
        feature_dev = "lo" if self.hardware else "w11-none"
        daemon.write_text(f"""
charon {{
 load_modular = yes
 interfaces_use = {self.args.interface}
 install_routes = no
 delete_rekeyed_delay = {REKEY_DELAY}
 plugins {{
{plugins}
  kernel-netlink {{
   load = yes
   hw_offload_feature_interface = {feature_dev}
  }}
  vici {{
   load = yes
   socket = {self.uri}
  }}
  socket-default {{
   load = yes
   use_ipv6 = no
  }}
 }}
}}
charon-systemd {{ journal {{ default = -1 }} }}
""")
        exe = shutil.which("charon-systemd")
        self.daemon = subprocess.Popen([exe], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL,
                                       env={**os.environ, "STRONGSWAN_CONF": str(daemon)})
        stack.callback(self.check_cleanup)
        stack.callback(stop_owned, self.daemon)

        def ready():
            require(self.daemon.poll() is None, "private charon-systemd failed to start")
            with socket.socket(socket.AF_UNIX) as probe:
                try:
                    probe.connect(str(root / "vici"))
                except (FileNotFoundError, ConnectionRefusedError):
                    return False
            return True

        wait_for(ready, 5, "private VICI socket did not become ready")
        version = re.search(r"strongSwan (\d+\.\d+\.\d+) charon-systemd",
                            self.swan("--version", "--daemon"))
        require(version is not None, "unable to identify private charon-systemd version")
        require(self.hardware or version[1].startswith("6.1."), "peer IKE daemon must be strongSwan 6.1")
        self.load_config(secret)
        return version[1]

    def check_cleanup(self):
        # Charon owns the policies and SAs, including delayed-rekey and
        # optional IKE bypass policies. Never flush the context to fix teardown.
        require(not self.raw_states().strip() and not run("ip", "xfrm", "policy", "list").strip(),
                "XFRM objects remain after daemon shutdown; inspect the reserved context")

    def snapshot(self):
        a = self.args
        require(BOOT_ID.read_text().strip() == self.boot, "endpoint boot changed during the test")
        children = negotiated(self.swan("--list-sas", "--ike", IKE))
        mib = xfrm_mib()
        return {"children": children, "states": state_rows(self.raw_states(), a.local, a.remote),
                "mib": {k: int(v) for k, v in mib.items() if k.startswith("XfrmIn")}}

    def traffic(self, stack):
        self.ping = subprocess.Popen(["ping", "-n", "-q", "-I", self.args.inner, "-s", "1200",
                                      "-i", "0.02", "-c", str(PROBES), "-w", "55", self.args.far_inner],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True)
        stack.callback(self.ping.stdout.close)
        stack.callback(stop_owned, self.ping)

    def traffic_result(self):
        text, _ = self.ping.communicate(timeout=58)
        counts = re.search(r"(\d+) packets transmitted, (\d+) (?:packets )?received", text)
        require(self.ping.returncode == 0 and counts and tuple(map(int, counts.groups())) == (PROBES, PROBES),
                "paced traffic did not complete without echo loss"
                + (f" (sent={counts[1]}, received={counts[2]})" if counts else ""))
        return {"sent": PROBES, "received": PROBES, "payload_bytes": 1200, "interval_s": 0.02}


def worker(args):
    # A transport close or the outer lease timeout takes the same cleanup
    # path as success; only the processes we started are ever signalled.
    def interrupt(*_):
        raise GateError("endpoint lease interrupted")

    signal.signal(signal.SIGTERM, interrupt)
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        side = Side(args)
        with ExitStack() as stack:
            print(json.dumps({"result": side.preflight()}), flush=True)
            operations = {
                "start": lambda s: side.start(stack, s),
                "initiate": lambda: side.swan("--initiate", "--child", CHILD, "--timeout", "12", timeout=15),
                "snapshot": side.snapshot,
                "rekey": lambda i: side.swan("--rekey", "--child-id", str(i)),
                "traffic": lambda: side.traffic(stack),
                "traffic_result": side.traffic_result,
            }
            for line in sys.stdin:
                op, argv = json.loads(line)
                if op == "close":
                    break
                result = operations[op](*argv)
                print(json.dumps({"result": None if op in ("initiate", "rekey") else result}), flush=True)
        print(json.dumps({"result": "clean"}), flush=True)
    except Exception as error:
        message = str(error) if isinstance(error, GateError) else type(error).__name__
        print(json.dumps({"error": message}), flush=True)
        return 1
    return 0


class Session:
    def __init__(self, endpoint, path, values):
        self.role = endpoint.role
        self.proc = subprocess.Popen(endpoint.command(
            ["timeout", "-k", "35", "160", "python3", path, "--worker", *values]),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)

    def receive(self, timeout=20):
        require(select.select([self.proc.stdout], [], [], timeout)[0],
                f"{self.role}: no response within {timeout}s; not retrying")
        line = self.proc.stdout.readline()
        require(line, f"{self.role}: worker disconnected")
        message = json.loads(line)
        require("error" not in message, f"{self.role}: {message.get('error')}")
        return message["result"]

    def call(self, operation, *values, timeout=20):
        try:
            self.proc.stdin.write(json.dumps([operation, values]) + "\n")
            self.proc.stdin.flush()
        except BrokenPipeError:
            raise GateError(f"{self.role}: worker disconnected") from None
        return self.receive(timeout)

    def close(self, verify=False):
        try:
            if verify:
                require(self.call("close", timeout=15) == "clean", f"{self.role}: cleanup not confirmed")
        finally:
            try:
                self.proc.stdin.close()
                try:
                    require(self.proc.wait(timeout=15) == 0,
                            f"{self.role}: worker exited unsuccessfully; cleanup not confirmed")
                except subprocess.TimeoutExpired:
                    stop_owned(self.proc)
                    raise GateError(f"{self.role}: cleanup unconfirmed; remote lease bounds termination") from None
            finally:
                self.proc.stdout.close()


def exercise(dut, peer, interface):
    """Poll both kernel tables while one continuous probe stream crosses rekey."""
    parties = ((dut, interface), (peer, None))
    initial = {}
    replacement = {}

    def sample(current, previous=None):
        result = {}
        for side, dev in parties:
            view = side.call("snapshot")
            if previous is None:
                choices = view["children"]
            else:
                choices = [c for c in view["children"] if c != previous[side]]
            if len(choices) != 1:
                return None
            child, = choices
            counts = admitted(view["states"], child, dev)
            if counts is None:
                return None
            if side in current:
                require(current[side] == child, f"{side.role}: unexpected CHILD replacement")
            current[side] = child
            result[side] = {"child": child, "counts": counts, "view": view}
        require(all(current[dut][d] == current[peer][p] for d, p in (("in", "out"), ("out", "in"))),
                "DUT and peer SPIs do not mirror each other")
        return result

    def progress(start, end):
        if end:
            return all(end[side]["counts"][d] - start[side]["counts"][d] >= MIN_PACKETS
                       for side, _ in parties for d in ("in", "out")) and end

    dut.call("initiate")
    before = wait_for(lambda: sample(initial), 8, "initial negotiated/admitted SA pair not found")
    dut.call("traffic")
    warmed = wait_for(lambda: progress(before, sample(initial)), 12,
                      "initial ESP pair did not sustain traffic in both directions")
    dut.call("rekey", initial[dut]["child"])
    overlaps = {}

    def retired():
        observed = sample(replacement, initial)
        if observed is None:
            return None
        for side, _ in parties:
            view = observed[side]["view"]["states"]
            stage = transition(view, initial[side], replacement[side])
            if stage == "overlap":
                key = f"in/{initial[side]['in']}"
                old = view[key]
                require(old["offload"] == before[side]["view"]["states"][key]["offload"]
                        and old["suite_ok"] and old["window"] == 32 and old["errors"] == [0, 0, 0],
                        f"{side.role}: the overlapping old inbound SA lost its qualified state")
                overlaps.setdefault(side.role, {
                    "old_in": old,
                    "new_in": view[f"in/{replacement[side]['in']}"],
                })
        if all(transition(observed[s]["view"]["states"], initial[s], replacement[s]) == "retired"
               for s, _ in parties):
            require(len(overlaps) == 2, "rekey retired an SA without observed old/new inbound overlap")
            return observed

    switched = wait_for(retired, REKEY_DELAY + 12, "child rekey/retirement not observed on both endpoints")
    wait_for(lambda: progress(switched, sample(replacement, initial)), 12,
             "replacement ESP pair did not sustain traffic after retirement")
    traffic = dut.call("traffic_result", timeout=58)
    after = sample(replacement, initial)
    require(after, "replacement SA is missing from the final accounting")
    for side, _ in parties:
        final = after[side]["view"]
        require(transition(final["states"], initial[side], replacement[side]) == "retired",
                f"{side.role}: old SA reappeared after retirement")
        require(final["mib"] == before[side]["view"]["mib"],
                f"{side.role}: receive-side XFRM error counters changed")
    return {
        "initial": {side.role: warmed[side] for side, _ in parties},
        "inbound_overlap": overlaps,
        "retired": {side.role: switched[side] for side, _ in parties},
        "replacement": {side.role: after[side] for side, _ in parties},
        "traffic": traffic,
        "not_checked": ["natural expiry", "forced replay/reordering", "SEC resource reclamation",
                        "independent kernel/debugfs key audit"],
    }


def controller(args):
    from ask_orch.lab import Endpoint

    known_hosts = os.environ.get("ASK_SSH_KNOWN_HOSTS")
    require(known_hosts and Path(known_hosts).is_file(),
            "set ASK_SSH_KNOWN_HOSTS to the pinned bench management host keys")
    endpoints = [Endpoint.from_env(role) for role in ("dut", "wan")]
    require(not endpoints[0].namespace and endpoints[0].host != endpoints[1].host,
            "use the DUT initial namespace and a separate software-peer host")
    sessions = []
    verified = False
    try:
        for end, path, dev, local, remote, inner, far in (
            (endpoints[0], args.dut_script, args.dut_if,
             args.dut_outer, args.peer_outer, args.dut_inner, args.peer_inner),
            (endpoints[1], args.peer_script, args.peer_if,
             args.peer_outer, args.dut_outer, args.peer_inner, args.dut_inner),
        ):
            values = [dev, local, remote, inner, far]
            if end.role == "dut":
                values += ["--cold-boot-id", args.cold_boot_id, "--image", args.image]
            sessions.append(Session(end, path, values))
        provenance = {side.role: side.receive() for side in sessions}
        secret = secrets.token_hex(32)
        for side in sessions:
            provenance[side.role]["charon"] = side.call("start", secret, timeout=30)
        del secret
        report = {"boot": provenance, **exercise(*sessions, args.dut_if)}
        verified = True
    finally:
        errors = []
        for side in sessions:
            try:
                side.close(verify=verified)
            except (GateError, OSError) as error:
                errors.append(str(error))
        if errors:
            print("cleanup: " + "; ".join(errors), file=sys.stderr)
            if verified:
                raise GateError("test evidence is incomplete without clean teardown")
    print(json.dumps(report, indent=2))


def bench_ip(value):
    addr = ipaddress.IPv4Address(value)
    if addr not in BENCH:
        raise argparse.ArgumentTypeError("use reserved IPv4 benchmark addresses (198.18.0.0/15)")
    return str(addr)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    internal = sys.argv[1:2] == ["--worker"]
    if internal:
        parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
        parser.add_argument("interface")
        for name in ("local", "remote", "inner", "far_inner"):
            parser.add_argument(name, type=bench_ip)
    else:
        for name in ("dut-script", "peer-script", "dut-if", "peer-if"):
            parser.add_argument("--" + name, required=True)
        for name in ("dut-outer", "peer-outer", "dut-inner", "peer-inner"):
            parser.add_argument("--" + name, required=True, type=bench_ip)
    parser.add_argument("--cold-boot-id", required=not internal, type=lambda s: str(uuid.UUID(s)))
    parser.add_argument("--image", required=not internal)
    args = parser.parse_args()
    devs = (args.interface,) if internal else (args.dut_if, args.peer_if)
    addresses = ((args.local, args.remote, args.inner, args.far_inner) if internal else
                 (args.dut_outer, args.peer_outer, args.dut_inner, args.peer_inner))
    if (len(set(addresses)) != 4 or
            any(dev in {"eth0", "lo"} or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", dev) for dev in devs)):
        parser.error("use distinct addresses and dedicated non-management data interfaces")
    if bool(args.cold_boot_id) != bool(args.image) or (
            args.image and not re.fullmatch(r"/boot/[A-Za-z0-9_.-]+", args.image)):
        parser.error("provide both the cold boot UUID and the exact vyos-union=/boot/<image> path")
    if not internal and not all(Path(p).is_absolute() for p in (args.dut_script, args.peer_script)):
        parser.error("provide absolute paths to the staged scripts on both endpoints")
    if internal:
        return worker(args)
    try:
        controller(args)
    except (GateError, KeyError, OSError, ValueError) as error:
        print(f"W1-1 failed: {error}", file=sys.stderr)
        return 1
    return 0


def test_boot_gate_rejects_wrong_image_boot_or_offload():
    good = ["current-boot", "boot=live vyos-union=/boot/w11 fdo.ipsec=1",
            "Y", "N", "esp-hw-offload: on", "current-boot", "/boot/w11"]
    boot_gate(*good)
    boot_gate(*([good[0], "boot=live vyos-union=/boot/w11"] + good[2:]))
    for index, wrong in ((0, "later-boot"), (1, "vyos-union=/boot/other fdo.ipsec=1"),
                         (1, "vyos-union=/boot/w11 fdo.ipsec=0"),
                         (1, "vyos-union=/boot/w11 ask.ipsec=1"),
                         (2, "N"), (3, "Y"), (4, "esp-hw-offload: off")):
        actual = good.copy()
        actual[index] = wrong
        with pytest.raises(GateError):
            boot_gate(*actual)


def test_xfrm_mib_requires_error_counters_before_starting():
    with pytest.raises(GateError, match="CONFIG_XFRM_STATISTICS"):
        xfrm_mib(Path("/missing/xfrm_stat"))


def test_swanctl_version_is_read_without_a_daemon():
    assert swanctl_version("strongSwan 6.1.0 swanctl\nloaded plugins: aesni random\nusage:\n") == "6.1.0"
    assert swanctl_version("error: connecting to 'default' URI failed\n") is None


def test_swanctl_loads_ephemeral_config_from_an_inherited_memfd(monkeypatch):
    side = Side(argparse.Namespace(local="198.18.0.1", remote="198.18.0.2",
                                   inner="198.18.1.1", far_inner="198.18.1.2",
                                   cold_boot_id=None))
    calls = []

    def fake_swan(op, *args, pass_fds):
        path = args[-1]
        assert os.readlink(path).startswith("/memfd:")
        assert run(sys.executable, "-c", "import pathlib, sys; print(pathlib.Path(sys.argv[1]).read_text())",
                   path, pass_fds=pass_fds).count("secret = 0x" + "0" * 64) == 1
        calls.append((op, path))
        return f"loaded connection '{IKE}'"

    monkeypatch.setattr(side, "swan", fake_swan)
    side.load_config("0" * 64)
    assert [op for op, _ in calls] == ["--load-conns", "--load-creds"]
    assert not Path(calls[0][1]).exists()


def test_offload_scope_refuses_global_ike_bypass_on_management(monkeypatch):
    args = argparse.Namespace(interface="eth4", cold_boot_id="boot")

    def fake_run(*argv):
        if argv == ("ip", "-j", "link", "show", "up"):
            return '[{"ifname": "eth4"}, {"ifname": "eth0"}]'
        assert argv == ("ethtool", "-k", "eth0")
        return "esp-hw-offload: on"

    monkeypatch.setattr(sys.modules[__name__], "run", fake_run)
    with pytest.raises(GateError, match="non-test interface eth0"):
        Side(args).safe_offload_scope()


def test_negotiated_spis_must_have_intended_admission_and_suite():
    text = f"""{IKE}: #7, ESTABLISHED, IKEv2, 0123456789abcdef_i* 0123456789abcdef_r
  {CHILD}: #8, reqid {REQID}, INSTALLED, TUNNEL, ESP:{SUITE}
    in  c9781234,      0 bytes,     0 packets
    out 12349127,      0 bytes,     0 packets
"""
    child, = negotiated(text)
    with pytest.raises(GateError, match="wrong negotiated ESP"):
        negotiated(text.replace(SUITE, "AES_GCM_16-128"))
    lo, hi = "198.18.237.1", "198.18.237.2"

    def stanza(src, dst, direction, replay):
        return f"""src {src} dst {dst}
  proto esp spi 0x{child[direction]}(12345) reqid {REQID}(0x0000c429) mode tunnel
  replay-window {replay} seq 0x00000000 flag af-unspec
  auth-trunc hmac(sha256) <<Keys hidden>> 128
  enc cbc(aes) <<Keys hidden>>
  crypto offload parameters: dev eth4 dir {direction} mode packet
  lifetime current:
    240000(bytes), 200(packets)
  stats:
    replay-window 0 replay 0 failed 0
"""
    output = stanza(hi, lo, "in", 32) + stanza(lo, hi, "out", 0)
    rows = state_rows(output, lo, hi)
    assert admitted(rows, child, "eth4") == {"in": 200, "out": 200}
    with pytest.raises(GateError, match="mode|expected"):
        admitted(state_rows(output.replace("mode packet", "mode crypto"), lo, hi), child, "eth4")
    with pytest.raises(GateError, match="expected None"):
        admitted(rows, child, None)
    with pytest.raises(GateError, match="replay window"):
        admitted(state_rows(output.replace("replay-window 32", "replay-window 0"), lo, hi), child, "eth4")
    assert admitted(rows, {**child, "in": "aaaaaaaa"}, "eth4") is None


def test_rekey_requires_both_replacement_spis_and_inbound_overlap():
    old = {"ike": 10, "child": 1, "in": "10000001", "out": "20000001"}
    new = {"ike": 10, "child": 2, "in": "10000002", "out": "20000002"}
    replacing = {"in/10000002", "out/20000002"}
    assert transition(replacing | {"in/10000001"}, old, new) == "overlap"
    assert transition(replacing | {"out/20000001"}, old, new) == "pending"
    assert transition(replacing, old, new) == "retired"
    for field in ("ike", "in", "out"):
        invalid = {**new, field: old[field] if field != "ike" else 11}
        with pytest.raises(GateError, match="same IKE SA"):
            transition(replacing, old, invalid)


if __name__ == "__main__":
    sys.exit(main())
