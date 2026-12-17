"""ESP packet offload admission and interoperability against a software peer.

The initial admission gate allows AES-CBC with HMAC-SHA-256 and a 128-bit ICV.
The remaining transform descriptions are qualification candidates, not an
allow-list. Explicit packet offload must refuse them until they are qualified;
the automatic software retry has its own test.

For each admitted transform, the DUT installs a tunnel-mode SA pair with packet offload on
the WAN port, and the WAN host installs the mirror in software. Linux's own ESP
is the reference. The DUT pings the peer's inner address, and the case proves:

  - both of the DUT's states are offloaded to the WAN port in packet mode;
  - every echo is answered;
  - the peer decrypted and authenticated exactly the echoes the DUT sent. The
    SA shows no replay or integrity failure and no XfrmIn* counter on the host
    moves;
  - the DUT's inbound SA accounts for exactly the replies. SEC encrypted every
    echo the CPU handed it, and the replies reached SEC through the classifier,
    not through a CPU-fed decrypt;
  - no IV repeats. The counter modes (GCM, CCM, CTR) need an IV that is only
    unique, so each SA's IVs count up from a random start of its own, one per
    sequence number; Linux's seqiv likewise salts each SA's sequence numbers.
    SEC's random IVs are 64 bits there, and two collide after about 2^32
    frames: under GCM that gives away the authentication key. CBC keeps random
    IVs, which it needs unpredictable.

Each transform and each direction gets its own key, and no key is one repeated
byte. A repeated byte hides a key, salt or nonce read from the wrong offset,
and one key for both directions hides a direction using the other SA's key.

The GCM descriptor qualification and GMAC refusal also have separate gates.

The file builds the inner addresses, the routes between them, the NAT
exemption and the policies once. Each case adds and removes only its SAs.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import aiohttp
import pytest
import pytest_asyncio
from _flowtable_qos import dut_ping
from _flowtable_rig import WAN_IP, artifact_dir, command, console_command, read
from _flowtable_service_ipsec import xfrm
from _flowtable_service_ipsec_replay import xfrm_mib
from _ipsec_inbound_flow_offload import sec_counter
from _topology import TARGET_WAN_IF
from ask_orch.client import Agent
from ask_orch.uart import Console

pytestmark = [
    # The fixture's aiohttp session belongs to the loop that built it, and the
    # file's pieces are built once. Every case therefore runs on that loop.
    pytest.mark.asyncio(loop_scope="module"),
]

# This file's own documentation-range pair: the DUT's inner address and the
# peer's, each on its host's loopback. No other test uses 198.18.109.0/24, these
# reqids or the 0xB109 SPIs.
DUT_INNER, PEER_INNER = "198.18.109.3", "198.18.109.2"
# Keyed by the direction of the DUT's SA. The peer's mirror of each shares it.
REQIDS = {"out": "49601", "in": "49602"}
SPI_BASE = 0xB1090000
COUNT = 8
EXPIRY_SECONDS = 20
EXPIRY_PROBES = 1600
# The adapter's accounting pass publishes SEC's per-SA figures about once a
# second, so a few passes are allowed for.
ACCOUNTING_SECONDS = 5
# The image masquerades whatever leaves the WAN port. Rewritten, the DUT's
# inner source would no longer match its policy, and the echo would leave in
# plaintext instead of through the SA.
EXEMPT = ["POSTROUTING", "-s", DUT_INNER, "-d", PEER_INNER, "-j", "ACCEPT"]


def key(case, direction, part, size):
    """A key of `size` bytes that no other case, direction or part shares.
    It is derived rather than random, so a failure reruns with the same keys.
    `ecb(cipher_null)` takes an empty key."""
    if not size:
        return ""
    return "0x" + hashlib.shake_256(f"{case}/{direction}/{part}".encode()).hexdigest(size)


@dataclass(frozen=True)
class Transform:
    """One transform as `ip xfrm state` takes it: a cipher with an
    authenticator, or a combined mode when `auth` is None. Key sizes are in
    bytes and include the nonce or salt that RFC 3686, 4106 and 4309 append to
    the key. The ICV is in bits: the authenticator's truncation, or the
    combined mode's tag length."""
    cipher: str
    cipher_key: int
    icv: int
    auth: str | None = None
    auth_key: int = 0

    @property
    def iv_size(self):
        """The bytes of IV each ESP frame carries after its sequence number."""
        if self.counter_iv or self.cipher in ("cbc(des3_ede)", "cbc(des)"):
            return 8
        return 16 if self.cipher == "cbc(aes)" else 0

    @property
    def counter_iv(self):
        """Whether the mode needs its IVs unique rather than unpredictable."""
        return self.cipher.startswith(("rfc4106", "rfc4309", "rfc3686"))

    def algorithms(self, case, direction):
        if self.auth is None:
            return ("aead", self.cipher, key(case, direction, "aead", self.cipher_key), str(self.icv))
        return ("enc", self.cipher, key(case, direction, "enc", self.cipher_key),
                "auth-trunc", self.auth, key(case, direction, "auth", self.auth_key), str(self.icv))


TRANSFORMS = {
    "cbc128-sha256": Transform("cbc(aes)", 16, 128, "hmac(sha256)", 32),
    "cbc256-sha256": Transform("cbc(aes)", 32, 128, "hmac(sha256)", 32),
    "cbc-sha1": Transform("cbc(aes)", 16, 96, "hmac(sha1)", 20),
    "cbc-md5": Transform("cbc(aes)", 16, 96, "hmac(md5)", 16),
    "cbc-sha384": Transform("cbc(aes)", 16, 192, "hmac(sha384)", 48),
    "cbc-sha512": Transform("cbc(aes)", 16, 256, "hmac(sha512)", 64),
    "cbc-xcbc": Transform("cbc(aes)", 16, 96, "xcbc(aes)", 16),
    "ctr-sha256": Transform("rfc3686(ctr(aes))", 20, 128, "hmac(sha256)", 32),
    "rfc4309-icv8": Transform("rfc4309(ccm(aes))", 19, 64),
    "rfc4309-icv12": Transform("rfc4309(ccm(aes))", 19, 96),
    "rfc4309-icv16": Transform("rfc4309(ccm(aes))", 19, 128),
    "rfc4106-icv12": Transform("rfc4106(gcm(aes))", 20, 96),
    "rfc4106-aes256-icv16": Transform("rfc4106(gcm(aes))", 36, 128),
    "3des-sha1": Transform("cbc(des3_ede)", 24, 96, "hmac(sha1)", 20),
    "des-sha1": Transform("cbc(des)", 8, 96, "hmac(sha1)", 20),
    "null-sha256": Transform("ecb(cipher_null)", 0, 128, "hmac(sha256)", 32),
    # SEC's other two HMAC lengths: SHA-1 and MD5 untruncated.
    "cbc-sha1-160": Transform("cbc(aes)", 16, 160, "hmac(sha1)", 20),
    "cbc-md5-128": Transform("cbc(aes)", 16, 128, "hmac(md5)", 16),
    "cbc192-sha256": Transform("cbc(aes)", 24, 128, "hmac(sha256)", 32),
}
ADMITTED = ("cbc128-sha256", "cbc192-sha256", "cbc256-sha256")
REFUSED = ("rfc4106-icv12", "ctr-sha256", "cbc-sha384")


def spi(case, direction):
    """A fixed SPI per case and direction, so a failure reruns with the same
    SPIs as well as the same keys."""
    return SPI_BASE | list(TRANSFORMS).index(case) << 4 | (1 if direction == "out" else 2)


def selector(direction):
    """The inner traffic the DUT sends (`out`) or receives (`in`)."""
    src, dst = (DUT_INNER, PEER_INNER) if direction == "out" else (PEER_INNER, DUT_INNER)
    return ["src", src + "/32", "dst", dst + "/32"]


def owned_state(state):
    return any(re.search(r"\breqid " + reqid + r"\b", state) for reqid in REQIDS.values())


def owned_policy(policy):
    return DUT_INNER + "/32" in policy.splitlines()[0]


def peer_mib():
    """The peer's xfrm MIB. The WAN host is this host, as in the replay
    tests, and its agent serves no file reads."""
    return xfrm_mib(Path("/proc/net/xfrm_stat").read_text())


def peer_errors(before, after):
    """What the peer's receive path refused between two readings of
    /proc/net/xfrm_stat. Every XfrmIn* counter there counts a refusal."""
    return {name: after[name] - before.get(name, 0) for name in after
            if name.startswith("XfrmIn") and after[name] != before.get(name, 0)}


# Where each counter-mode case's SA started its IVs, so no two start alike.
IV_STARTS = {}


class EspCapture:
    """The DUT's frames under one SA as they reach this host: each one's
    sequence number and the IV that follows it. A raw socket on the peer's
    interface, which is this host's."""

    def __init__(self, ifname, source, spi, iv_size, *, check_plaintext=False, outgoing=False):
        self.source, self.spi, self.iv_size = socket.inet_aton(source), spi, iv_size
        self.frames = []
        self.check_plaintext = check_plaintext
        self.plaintext = 0
        self.last_seen = None
        # Only an ETH_P_ALL socket is shown what this host sends, and it is shown
        # that below the qdisc: in the order of the wire.
        self.sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW,
                                  socket.htons(0x0003 if outgoing else 0x0800))
        self.sock.bind((ifname, 0))
        self.sock.settimeout(0.1)
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.done.is_set():
            try:
                frame = self.sock.recv(128)
            except TimeoutError:
                continue
            ip = frame[14:]
            if len(ip) < 20 or ip[0] >> 4 != 4:
                continue
            if (self.check_plaintext and ip[9] == socket.IPPROTO_ICMP
                    and ip[12:20] == socket.inet_aton(DUT_INNER) + socket.inet_aton(PEER_INNER)):
                self.plaintext += 1
            if ip[9] != socket.IPPROTO_ESP or ip[12:16] != self.source:
                continue
            esp = ip[(ip[0] & 0xf) * 4:]
            if len(esp) < 8 + self.iv_size:
                continue
            spi, seq = struct.unpack(">II", esp[:8])
            if spi == self.spi:
                self.frames.append((seq, esp[8:8 + self.iv_size]))
                self.last_seen = time.monotonic()

    def stop(self):
        self.done.set()
        self.thread.join()
        self.sock.close()
        return sorted(self.frames)


class Interop:
    """The pieces the file builds once, and the SAs a case holds."""

    def __init__(self, target, wan, session):
        self.target, self.wan, self.session = target, wan, session
        self.states = []

    def state(self, direction, spi):
        src, dst = (self.outer, WAN_IP) if direction == "out" else (WAN_IP, self.outer)
        return ["src", src, "dst", dst, "proto", "esp", "spi", hex(spi)]

    def template(self, direction):
        src, dst = (self.outer, WAN_IP) if direction == "out" else (WAN_IP, self.outer)
        return ["tmpl", "src", src, "dst", dst, "proto", "esp", "mode", "tunnel",
                "reqid", REQIDS[direction], "level", "required"]

    async def add_state(self, agent, identity, *options):
        await command(agent, self.session, "ip", "xfrm", "state", "add", *identity, *options)
        self.states.append((agent, identity))

    async def add_offloaded_pair(self, case, window):
        """Both SAs of a case on both hosts, the DUT's offloaded, with a
        replay window wherever an SA receives."""
        for direction in ("out", "in"):
            state = self.state(direction, spi(case, direction))
            crypto = ["mode", "tunnel", "reqid", REQIDS[direction],
                      *TRANSFORMS[case].algorithms(case, direction)]
            replay = ["replay-window", str(window)]
            await self.add_state(self.wan, state, *crypto, *(replay if direction == "out" else []))
            await self.add_state(self.target, state, *crypto, *(replay if direction == "in" else []),
                                 "offload", "packet", "dev", TARGET_WAN_IF, "dir", direction)

    async def dut_mib(self):
        return xfrm_mib(await read(self.target, self.session, "/proc/net/xfrm_stat"))

    async def remove_states(self):
        """Delete every SA still held, newest first, and return what could
        not be deleted. Exact identities only: other SAs on either host are
        not this file's to touch."""
        failures = []
        while self.states:
            agent, identity = self.states.pop()
            try:
                result = await command(agent, self.session, "ip", "xfrm", "state", "delete", *identity,
                                       check=False)
                if result["rc"]:
                    failures.append(result)
            except Exception as error:
                failures.append(repr(error))
        return failures

    async def leftovers(self):
        """This file's states and policies still on either host."""
        found = {}
        for agent in (self.target, self.wan):
            states = [s for s in await xfrm(self, agent, "state") if owned_state(s)]
            policies = [p for p in await xfrm(self, agent, "policy") if owned_policy(p)]
            if states or policies:
                found[str(agent)] = {"states": states, "policies": policies}
        return found

    async def figures(self, agent, identity):
        """`ip -s xfrm state` figures for one SA on either host: what went
        through it, and its replay-window, replay and integrity failures where
        the state shows them."""
        text = (await command(agent, self.session, "ip", "-s", "xfrm", "state", "list",
                              "nokeys", *identity))["stdout"]
        current = re.search(r"lifetime current:\s*(\d+)\(bytes\), (\d+)\(packets\)", text)
        assert current, text
        stats = re.search(r"stats:\s*replay-window (\d+) replay (\d+) failed (\d+)", text)
        return {"bytes": int(current.group(1)), "packets": int(current.group(2)),
                "failures": [int(value) for value in stats.groups()] if stats else None}

    async def accounted(self, identity, count):
        """The DUT's figures for one of its SAs once they reach `count`
        packets, or as they stand after a few accounting passes."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + ACCOUNTING_SECONDS
        while True:
            figures = await self.figures(self.target, identity)
            if figures["packets"] >= count or loop.time() >= deadline:
                return figures
            await asyncio.sleep(0.25)

    def record(self, name, data):
        artifact_dir().mkdir(parents=True, exist_ok=True)
        (artifact_dir() / f"{name}.json").write_text(json.dumps(data, indent=2) + "\n")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def interop(target_agent):
    """The inner addresses, the routes between them, the NAT exemption and
    both hosts' policies, built once for the file.

    The policies do not depend on the transform: they name their SAs by
    reqid, so each case installs and removes a pair of states under them. The
    DUT's are offloaded as its states are. xfrm_state_find() skips a
    packet-offloaded state that a software policy reached.

    The DUT's console carries the ping, which the agent's argv allowlist does
    not.

    This fixture has its own aiohttp session, because conftest's is
    function-scoped and bound to each test's loop."""
    async with aiohttp.ClientSession() as session:
        wan = Agent("wan", f"http://{os.environ.get('ASK_WAN_IP', '127.0.0.1')}:9110")
        ctx = Interop(target_agent, wan, session)
        cleanup, console = [], None
        try:
            dut = json.loads((await command(target_agent, session, "ip", "-j", "-4", "addr", "show",
                                            "dev", TARGET_WAN_IF))["stdout"])
            ctx.outer = next(a["local"] for i in dut for a in i["addr_info"] if a["family"] == "inet")
            peer = json.loads((await command(wan, session, "ip", "-j", "-4", "addr"))["stdout"])
            ctx.wan_if = next((i["ifname"] for i in peer if any(a.get("local") == WAN_IP for a in i["addr_info"])),
                              None)
            assert ctx.wan_if, (f"the WAN agent's host does not own {WAN_IP}: set ASK_WAN_IP to the "
                                "host that runs the peer", peer)
            for agent in (target_agent, ctx.wan):
                addresses = json.loads((await command(agent, session, "ip", "-j", "-4", "addr"))["stdout"])
                taken = [a["local"] for i in addresses for a in i["addr_info"]
                         if a.get("local") in (DUT_INNER, PEER_INNER)]
                assert not taken, (str(agent), "test-owned inner addresses already exist", taken)
                for address in (DUT_INNER, PEER_INNER):
                    routes = json.loads((await command(agent, session, "ip", "-j", "route", "show", "table", "all",
                                                       "exact", address + "/32"))["stdout"])
                    assert not routes, (str(agent), "test-owned inner routes already exist", routes)
            leftovers = await ctx.leftovers()
            assert not leftovers, ("test-owned XFRM states or policies already exist", leftovers)
            steps = [
                (target_agent, ["ip", "addr", "add", DUT_INNER + "/32", "dev", "lo"],
                 ["ip", "addr", "del", DUT_INNER + "/32", "dev", "lo"]),
                (ctx.wan, ["ip", "addr", "add", PEER_INNER + "/32", "dev", "lo"],
                 ["ip", "addr", "del", PEER_INNER + "/32", "dev", "lo"]),
                (target_agent, ["ip", "route", "add", PEER_INNER + "/32", "via", WAN_IP, "dev", TARGET_WAN_IF,
                                "src", DUT_INNER],
                 ["ip", "route", "del", PEER_INNER + "/32", "via", WAN_IP, "dev", TARGET_WAN_IF]),
                (ctx.wan, ["ip", "route", "add", DUT_INNER + "/32", "via", ctx.outer, "dev", ctx.wan_if,
                           "src", PEER_INNER],
                 ["ip", "route", "del", DUT_INNER + "/32", "via", ctx.outer, "dev", ctx.wan_if]),
                (target_agent, ["iptables", "-t", "nat", "-I", *EXEMPT], ["iptables", "-t", "nat", "-D", *EXEMPT]),
            ]
            for direction in ("out", "in"):
                mirror = "in" if direction == "out" else "out"
                steps += [
                    (target_agent, ["ip", "xfrm", "policy", "add", *selector(direction), "dir", direction,
                                    *ctx.template(direction), "offload", "packet", "dev", TARGET_WAN_IF],
                     ["ip", "xfrm", "policy", "delete", *selector(direction), "dir", direction]),
                    (ctx.wan, ["ip", "xfrm", "policy", "add", *selector(direction), "dir", mirror,
                               *ctx.template(direction)],
                     ["ip", "xfrm", "policy", "delete", *selector(direction), "dir", mirror]),
                ]
            for agent, argv, undo in steps:
                await command(agent, session, *argv)
                cleanup.append((agent, undo))
            console = Console.target(log_path=str(artifact_dir() / "ipsec-interop-uart.log"))
            await asyncio.to_thread(console.login, "root", None)
            ctx.console = console
            yield ctx
        finally:
            # Whatever a failed case could not remove, then the shared pieces
            # in reverse.
            failures = await ctx.remove_states()
            try:
                # Nothing to find is not a failure: conntrack says so with a
                # nonzero exit.
                await command(target_agent, session, "conntrack", "-D", "-p", "icmp", "--orig-src", DUT_INNER,
                              "--orig-dst", PEER_INNER, check=False)
            except Exception as error:
                failures.append(repr(error))
            for agent, argv in reversed(cleanup):
                try:
                    result = await command(agent, session, *argv, check=False)
                    if result["rc"]:
                        failures.append(result)
                except Exception as error:
                    failures.append(repr(error))
            if console:
                console.close()
            if cleanup:
                leftovers = await ctx.leftovers()
                if leftovers:
                    failures.append(leftovers)
            assert not failures, ("interop teardown failed", failures)


@pytest.mark.parametrize("case", ADMITTED)
async def test_ipsec_offload_transform_interop(interop, case, splat_window):
    """One offloaded transform carries a tunnel both ways with a Linux
    software peer.

    The assertions follow the traffic. If the peer refuses the DUT's frames,
    the outbound SA is at fault. If the peer accepts them and the replies go
    missing, the inbound SA is."""
    ctx, transform = interop, TRANSFORMS[case]
    record = {"case": case, "spi": {d: hex(spi(case, d)) for d in ("out", "in")}}
    try:
        for direction in ("out", "in"):
            identity = ctx.state(direction, spi(case, direction))
            crypto = ["mode", "tunnel", "reqid", REQIDS[direction], *transform.algorithms(case, direction)]
            await ctx.add_state(ctx.wan, identity, *crypto, "replay-window", "32")
            # An inbound SA checks replays only with a window. 32 is what
            # strongSwan installs.
            window = ["replay-window", "32"] if direction == "in" else []
            await ctx.add_state(ctx.target, identity, *crypto, *window,
                                "offload", "packet", "dev", TARGET_WAN_IF, "dir", direction)
        for direction in ("out", "in"):
            shown = (await command(ctx.target, ctx.session, "ip", "xfrm", "state", "get",
                                   *ctx.state(direction, spi(case, direction))))["stdout"]
            assert transform.cipher in shown, shown
            assert re.search(rf"crypto offload parameters: dev {TARGET_WAN_IF} dir {direction} mode packet",
                             shown), shown
        mib = peer_mib()
        toenc = await sec_counter(ctx.session, ctx.target, TARGET_WAN_IF, "tx toenc")
        todec = await sec_counter(ctx.session, ctx.target, TARGET_WAN_IF, "tx todec")
        capture = EspCapture(ctx.wan_if, ctx.outer, spi(case, "out"), transform.iv_size)
        try:
            sent, answered = await dut_ping(ctx, PEER_INNER, COUNT, interval="0.1")
            await asyncio.sleep(0.2)
        finally:
            frames = capture.stop()
        record["ping"] = {"sent": sent, "answered": answered}
        record["ivs"] = [[seq, iv.hex()] for seq, iv in frames]
        record["peer"] = {
            "decrypted": await ctx.figures(ctx.wan, ctx.state("out", spi(case, "out"))),
            "encrypted": await ctx.figures(ctx.wan, ctx.state("in", spi(case, "in"))),
            "errors": peer_errors(mib, peer_mib()),
        }
        record["dut"] = {
            "in": await ctx.accounted(ctx.state("in", spi(case, "in")), COUNT),
            # Recorded, not asserted: what the accounting pass published for
            # the frames SEC encrypted.
            "out": await ctx.figures(ctx.target, ctx.state("out", spi(case, "out"))),
            "toenc": await sec_counter(ctx.session, ctx.target, TARGET_WAN_IF, "tx toenc") - toenc,
            "todec": await sec_counter(ctx.session, ctx.target, TARGET_WAN_IF, "tx todec") - todec,
        }
        ctx.record(f"ipsec-interop-{case}", record)
        decrypted = record["peer"]["decrypted"]
        assert decrypted["packets"] == COUNT and decrypted["failures"] == [0, 0, 0], (
            "the peer did not decrypt and authenticate every echo SEC encrypted", record)
        assert not record["peer"]["errors"], ("the peer's receive path refused frames", record)
        assert (sent, answered) == (COUNT, COUNT), record
        assert record["dut"]["in"]["packets"] == COUNT, (
            "the DUT's inbound SA did not account for exactly the replies", record)
        assert (record["dut"]["toenc"], record["dut"]["todec"]) == (COUNT, 0), (
            "SEC must encrypt every echo the CPU gave it and receive the replies through the classifier", record)
        assert [seq for seq, _ in frames] == list(range(1, COUNT + 1)), (
            "the capture did not see each echo SEC encrypted exactly once", record)
        if transform.counter_iv:
            starts = {(int.from_bytes(iv, "big") - seq) % 2**64 for seq, iv in frames}
            assert len(starts) == 1, (
                "a counter mode's IVs must count up one per sequence number: random ones collide", record)
            start = starts.pop()
            assert start not in IV_STARTS.values(), ("two SAs started their IVs alike", IV_STARTS, record)
            IV_STARTS[case] = start
        elif transform.iv_size:
            ivs = [iv for _, iv in frames]
            assert len(set(ivs)) == len(ivs), ("an IV repeated", record)
    finally:
        failures = await ctx.remove_states()
        leftovers = await ctx.leftovers()
        states = {host: found["states"] for host, found in leftovers.items() if found["states"]}
        if states:
            failures.append(states)
        assert not failures, ("the case's SAs were not removed", failures)


@pytest.mark.ask2
@pytest.mark.portable
@pytest.mark.backend("ask2")
async def test_packet_offloaded_cbc_expires_during_traffic(interop, splat_window):
    """Hard expiry removes both active CBC SAs while ESP traffic is flowing."""
    ctx = interop
    case = "cbc128-sha256"
    transform = TRANSFORMS[case]
    spis = {direction: spi(case, direction) for direction in ("out", "in")}
    caam_root = "/sys/kernel/debug/1700000.crypto/ctl"

    async def caam_counter(name):
        result = await console_command(ctx.console, "cat", f"{caam_root}/{name}")
        return int(result["stdout"].strip())

    before_sec = {name: await caam_counter(name)
                  for name in ("ob_rq_encrypted", "ib_rq_decrypted", "qi_congested", "fault_status")}
    before_mib = xfrm_mib(await read(ctx.target, ctx.session, "/proc/net/xfrm_stat"))
    added = {}

    async def state(direction):
        return (await command(ctx.target, ctx.session, "ip", "-d", "-s", "xfrm", "state", "list", "nokeys",
                              *ctx.state(direction, spis[direction])))["stdout"].strip()

    try:
        for direction in ("out", "in"):
            identity = ctx.state(direction, spis[direction])
            crypto = ["mode", "tunnel", "reqid", REQIDS[direction],
                      *transform.algorithms(case, direction)]
            peer_window = ["replay-window", "32"] if direction == "out" else []
            dut_window = ["replay-window", "32"] if direction == "in" else []
            await ctx.add_state(ctx.wan, identity, *crypto, *peer_window)
            await ctx.add_state(ctx.target, identity, *crypto, *dut_window,
                                "limit", "time-hard", str(EXPIRY_SECONDS),
                                "offload", "packet", "dev", TARGET_WAN_IF, "dir", direction)
            added[direction] = time.monotonic()

        for direction in ("out", "in"):
            shown = await state(direction)
            assert transform.cipher in shown, shown
            assert f"hard {EXPIRY_SECONDS}(sec)" in shown, shown
            assert re.search(rf"crypto offload parameters: dev {TARGET_WAN_IF} dir {direction} mode packet",
                             shown), shown

        capture = EspCapture(ctx.wan_if, ctx.outer, spis["out"], transform.iv_size, check_plaintext=True)
        try:
            result = await console_command(
                ctx.console, "ping", "-n", "-q", "-I", DUT_INNER, "-s", "1200",
                "-i", "0.02", "-c", str(EXPIRY_PROBES), "-W", "1", PEER_INNER,
                check=False, timeout=70,
            )
        finally:
            frames = capture.stop()

        counts = re.search(r"(\d+) packets transmitted, (\d+) (?:packets )?received", result["stdout"])
        assert counts, result
        sent, received = map(int, counts.groups())
        peer_in = await ctx.figures(ctx.wan, ctx.state("out", spis["out"]))
        assert 100 <= len(frames) < sent and peer_in["packets"] == len(frames), (
            "traffic did not exercise the offloaded SA before hard expiry", sent, peer_in, len(frames))
        assert peer_in["failures"] == [0, 0, 0], peer_in
        assert sent == EXPIRY_PROBES, result
        assert 0 < received < sent, ("traffic did not continue across SA expiry", result)
        # The peer's tunnel-mode SA hands each decrypted probe back to this
        # interface, where the packet socket sees it once more. One probe sent
        # in clear, before or after expiry, makes the counts differ.
        assert capture.plaintext == len(frames), (
            "protected probes appeared on the wire without ESP", capture.plaintext, len(frames))
        assert capture.last_seen is not None
        last_esp_age = capture.last_seen - added["out"]
        # XFRM add_time has one-second granularity, and the runner time is
        # sampled after the netlink command acknowledges.
        assert EXPIRY_SECONDS - 2 <= last_esp_age <= EXPIRY_SECONDS + 2, last_esp_age

        for direction in ("out", "in"):
            identity = ctx.state(direction, spis[direction])
            remaining = await state(direction)
            assert not remaining, ("SA still installed after its hard timer", direction, remaining)
            ctx.states[:] = [(agent, held) for agent, held in ctx.states
                             if not (agent is ctx.target and held == identity)]

        after_mib = xfrm_mib(await read(ctx.target, ctx.session, "/proc/net/xfrm_stat"))
        after_sec = {name: await caam_counter(name)
                     for name in ("ob_rq_encrypted", "ib_rq_decrypted", "qi_congested", "fault_status")}
        assert after_sec["ob_rq_encrypted"] > before_sec["ob_rq_encrypted"], (before_sec, after_sec)
        assert after_sec["ib_rq_decrypted"] > before_sec["ib_rq_decrypted"], (before_sec, after_sec)
        assert after_sec["qi_congested"] == 0 and after_sec["fault_status"] == before_sec["fault_status"], (
            before_sec, after_sec)

        warnings = await console_command(
            ctx.console, "journalctl", "-q", "-k", "-b", "--no-pager", "-g",
            "ESP SA on FQ.*did not stop|flows of a deleted SA remain", check=False)
        assert warnings["rc"] in (0, 1) and not warnings["stdout"].strip(), warnings
        ctx.record("ipsec-cbc-expiry-under-traffic", {
            "hard_lifetime_s": EXPIRY_SECONDS, "ping": {"sent": sent, "received": received},
            "captured_esp": len(frames), "peer_inbound": peer_in,
            "last_esp_age_s": round(last_esp_age, 3), "plaintext": capture.plaintext,
            "sec_counters_before": before_sec, "sec_counters_after": after_sec,
            "xfrm_in_expired_delta": int(after_mib["XfrmInStateExpired"]) - int(before_mib["XfrmInStateExpired"]),
            "xfrm_out_expired_delta": int(after_mib["XfrmOutStateExpired"]) - int(before_mib["XfrmOutStateExpired"]),
        })
    finally:
        failures = await ctx.remove_states()
        leftovers = await ctx.leftovers()
        states = {host: found["states"] for host, found in leftovers.items() if found["states"]}
        if states:
            failures.append(states)
        assert not failures, ("the expiry test's SAs were not removed", failures)


REPLAY_WINDOW = 32
# netem settings for the peer's ESP, what each must make the DUT refuse. At one
# probe every 2 ms, 30 ms is about 15 sequence numbers and 400 ms about 200.
DISORDER = {
    "duplicate": (["duplicate", "100%"], True),
    "within-window": (["delay", "30ms", "reorder", "50%"], False),
    "behind-window": (["delay", "400ms", "reorder", "50%"], True),
}


def replay_verdicts(sequence):
    """How many of these sequence numbers, in arrival order, RFC 4303's window
    accepts and refuses."""
    top, seen, accepted = 0, set(), 0
    for seq in sequence:
        if seq in seen or seq <= top - REPLAY_WINDOW:
            continue
        seen.add(seq)
        top, accepted = max(top, seq), accepted + 1
    return accepted, len(sequence) - accepted


@pytest.mark.host
def test_replay_verdicts():
    assert replay_verdicts([1, 2, 2, 3]) == (3, 1)
    assert replay_verdicts([33, 1, 2]) == (2, 1)
    assert replay_verdicts([2, 1, 3]) == (3, 0)


@pytest.mark.ask2
@pytest.mark.portable
@pytest.mark.backend("ask2")
@pytest.mark.parametrize("disorder", DISORDER)
async def test_packet_offloaded_cbc_replay_window(interop, disorder, splat_window):
    """The inbound CBC SA refuses exactly the replayed and late frames.

    netem disorders the peer's frames after encryption, so they are authentic.
    The software window refuses a frame whose original has finished; SEC's
    refuses the ones still in flight, which XFRM counts as protocol errors."""
    ctx, case, count = interop, "cbc128-sha256", 600
    transform, (netem, refuses) = TRANSFORMS[case], DISORDER[disorder]
    identity = ctx.state("in", spi(case, "in"))
    try:
        await ctx.add_offloaded_pair(case, REPLAY_WINDOW)
        before = await ctx.dut_mib()
        capture = EspCapture(ctx.wan_if, WAN_IP, spi(case, "in"), transform.iv_size, outgoing=True)
        try:
            subprocess.run(["tc", "qdisc", "add", "dev", ctx.wan_if, "root", "netem", "limit", "10000", *netem],
                           check=True)
            try:
                result = await console_command(
                    ctx.console, "ping", "-n", "-q", "-I", DUT_INNER, "-s", "1200", "-i", "0.002",
                    "-c", str(count), "-W", "2", PEER_INNER, check=False, timeout=30)
                # Deleting netem drops what it still holds.
                await asyncio.sleep(1)
            finally:
                subprocess.run(["tc", "qdisc", "del", "dev", ctx.wan_if, "root"], check=True)
        finally:
            capture.stop()
        after = await ctx.dut_mib()
        wire = [seq for seq, _ in capture.frames]
        accepted, refused = replay_verdicts(wire)
        figures = await ctx.accounted(identity, accepted)
        errors = peer_errors(before, after)
        counts = re.search(r"(\d+) packets transmitted, (\d+) (?:packets )?received(?:, \+(\d+) duplicates)?",
                           result["stdout"])
        assert counts, result
        sent, received, duplicates = (int(value or 0) for value in counts.groups())
        # The SA must still work after what it refused.
        recovered = await dut_ping(ctx, PEER_INNER, COUNT, interval="0.1")
        record = {"disorder": disorder, "netem": netem, "wire": len(wire), "accepted": accepted,
                  "refused": refused, "ping": [sent, received, duplicates], "dut_sa": figures,
                  "dut_errors": errors, "recovered": recovered}
        ctx.record(f"ipsec-replay-{disorder}", record)
        print(json.dumps(record))
        assert sent == count and set(wire) == set(range(1, count + 1)), record
        assert wire != sorted(set(wire)) and bool(refused) == refuses, ("netem did not disorder as asked", record)
        assert figures["packets"] == accepted, ("a replay got through, or a valid frame did not", record)
        # ping leaves before the last delayed frames: up to a window of them is valid.
        tail = REPLAY_WINDOW if disorder == "behind-window" else 0
        assert accepted - tail <= received <= accepted and not duplicates, record
        assert set(errors) <= {"XfrmInStateSeqError", "XfrmInStateProtoError"}, record
        assert sum(errors.values()) == refused, record
        assert tuple(recovered) == (COUNT, COUNT), record
    finally:
        failures = await ctx.remove_states()
        assert not failures, ("the replay test's SAs were not removed", failures)


LOAD_SECONDS = int(os.environ.get("ASK_IPSEC_LOAD_SECONDS", "600"))
LOAD_PORT = "5290"


@pytest.mark.ask2
@pytest.mark.portable
@pytest.mark.slow
@pytest.mark.backend("ask2")
@pytest.mark.timeout(LOAD_SECONDS + 240)
async def test_packet_offloaded_cbc_sustained_load(interop, splat_window):
    """TCP both ways through one offloaded SA pair, without a stall, a refused
    frame or a SEC fault. The rate is recorded, not asserted: the KASAN image
    this file runs on says nothing about speed."""
    ctx, case = interop, "cbc128-sha256"
    fault = "/sys/kernel/debug/1700000.crypto/ctl/fault_status"

    async def gauges():
        meminfo = await read(ctx.target, ctx.session, "/proc/meminfo")
        return {"SUnreclaim_kB": int(re.search(r"SUnreclaim:\s+(\d+)", meminfo)[1]),
                "fault_status": (await console_command(ctx.console, "cat", fault))["stdout"].strip()}

    server = fifo = None
    try:
        # The peer's default fq paces each TCP stream after ESP has numbered its
        # frames: they leave thousands of numbers late and are rightly refused.
        fifo = subprocess.run(["tc", "qdisc", "add", "dev", ctx.wan_if, "root", "pfifo", "limit", "10000"],
                              check=True)
        await ctx.add_offloaded_pair(case, REPLAY_WINDOW)
        gauges_before, dut_before, peer_before = await gauges(), await ctx.dut_mib(), peer_mib()
        server = subprocess.Popen(["iperf3", "-s", "-1", "-B", PEER_INNER, "-p", LOAD_PORT],
                                  stdout=subprocess.DEVNULL)
        await asyncio.sleep(1)
        load = asyncio.create_task(console_command(
            ctx.console, "iperf3", "-c", PEER_INNER, "-B", DUT_INNER, "-p", LOAD_PORT, "--bidir", "-P", "4",
            "-i", "10", "-t", str(LOAD_SECONDS), "-J", check=False, timeout=LOAD_SECONDS + 60))
        # An agent leaves after five idle minutes, so ask both for something.
        while not (await asyncio.wait({load}, timeout=60))[0]:
            for agent, direction in ((ctx.target, "in"), (ctx.wan, "out")):
                await ctx.figures(agent, ctx.state(direction, spi(case, direction)))
        result = await load
        assert result["rc"] == 0, result["stdout"][-2000:]
        report = json.loads(result["stdout"])
        rates = {name: [round(i[name]["bits_per_second"] / 1e6, 1) for i in report["intervals"]]
                 for name in ("sum", "sum_bidir_reverse")}
        dut_errors = {name: value - dut_before[name] for name, value in (await ctx.dut_mib()).items()
                      if value != dut_before[name]}
        record = {"seconds": LOAD_SECONDS,
                  "mbit_out_min_max": [min(rates["sum"]), max(rates["sum"])],
                  "mbit_in_min_max": [min(rates["sum_bidir_reverse"]), max(rates["sum_bidir_reverse"])],
                  "intervals": len(report["intervals"]), "dut_errors": dut_errors,
                  "peer_errors": peer_errors(peer_before, peer_mib()),
                  "dut_in": await ctx.figures(ctx.target, ctx.state("in", spi(case, "in"))),
                  "peer_in": await ctx.figures(ctx.wan, ctx.state("out", spi(case, "out"))),
                  "gauges": [gauges_before, await gauges()],
                  "recovered": await dut_ping(ctx, PEER_INNER, COUNT, interval="0.1")}
        ctx.record("ipsec-sustained-load", {**record, "rates": rates})
        print(json.dumps(record))
        assert record["intervals"] >= LOAD_SECONDS // 10, record
        assert min(rates["sum"] + rates["sum_bidir_reverse"]) > 1, ("an interval stalled", rates)
        assert not dut_errors and not record["peer_errors"], record
        assert record["dut_in"]["failures"] == record["peer_in"]["failures"] == [0, 0, 0], record
        assert record["gauges"][0]["fault_status"] == record["gauges"][1]["fault_status"], record
        assert tuple(record["recovered"]) == (COUNT, COUNT), record
    finally:
        if fifo:
            subprocess.run(["tc", "qdisc", "del", "dev", ctx.wan_if, "root"], check=True)
        if server:
            server.kill()
            server.wait()
        failures = await ctx.remove_states()
        assert not failures, ("the load test's SAs were not removed", failures)


@pytest.mark.parametrize("case", REFUSED)
async def test_ipsec_unqualified_transform_is_refused(interop, case, splat_window):
    ctx = interop
    try:
        for direction in ("out", "in"):
            identity = ctx.state(direction, spi(case, direction))
            window = ["replay-window", "32"] if direction == "in" else []
            options = ["mode", "tunnel", "reqid", REQIDS[direction],
                       *TRANSFORMS[case].algorithms(case, direction), *window]
            result = await command(ctx.target, ctx.session, "ip", "xfrm", "state", "add",
                                   *identity, *options, "offload", "packet", "dev", TARGET_WAN_IF,
                                   "dir", direction, check=False, quiet=True)
            if result["rc"] == 0:
                ctx.states.append((ctx.target, identity))
            assert result["rc"] != 0, (case, direction, "unqualified SA entered hardware")
            assert "ask: the SEC cannot run this kind of SA" in result["stdout"] + result["stderr"], (
                case, direction, "driver suite refusal not observed", result["rc"])
    finally:
        failures = await ctx.remove_states()
        assert not failures, ("the case's SAs were not removed", failures)
