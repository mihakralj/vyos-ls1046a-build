"""V13 / P0-3: routed 802.1Q PCP preservation or software fallback on ASK2."""

import ipaddress
import json
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Event

import pytest
from ask2_offload import _assert_armed, _bench
from ask_orch.artifacts import record
from scapy.all import IP, UDP, AsyncSniffer, Dot1Q, Ether, conf

LAN, WAN = "198.18.71.2", "198.18.72.2"
LAN_GW, WAN_GW = "198.18.71.1", "198.18.72.1"
LAN_VID, WAN_VID = 3911, 3912
SPORT, DPORT = 49311, 49312
TABLE = "ask_vlan_pcp"
IP_FORWARD_UPDATE_PRIORITY = "/proc/sys/net/ipv4/ip_forward_update_priority"
QOS_MAP = [f"{p}:{p}" for p in range(8)]


# Runs with ordinary VLAN TX rather than Scapy on the LAN host. The DUT's
# scratch VIF maps ingress PCP to skb priority and maps it back on egress.
SENDER = """
import socket, sys, threading
from scapy.all import AsyncSniffer, Dot1Q, IP, UDP
src, dst, sport, dport, pcp, payload, nic = sys.argv[1:]
payload = bytes.fromhex(payload)
ready = threading.Event()
sniffer = AsyncSniffer(iface=nic, promisc=False, started_callback=ready.set,
                       lfilter=lambda p: IP in p and UDP in p and
                       p[IP].src == src and p[IP].dst == dst and
                       p[UDP].sport == int(sport) and p[UDP].dport == int(dport))
sniffer.start()
assert ready.wait(5), "LAN source capture did not start"
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    sock.settimeout(3)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_PRIORITY, int(pcp))
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, 64)
    sock.bind((src, int(sport)))
    sock.connect((dst, int(dport)))
    sock.send(payload)
    assert sock.recv(2048) == payload
frames = sniffer.stop()
assert len(frames) == 1, ("expected one source frame", len(frames))
assert Dot1Q in frames[0] and frames[0][Dot1Q].prio == int(pcp), (
    "source VLAN PCP does not match SO_PRIORITY", frames[0].summary())
"""

LOCAL_SENDER = """
import socket, sys
src, dst, sport, dport, priority, payload = sys.argv[1:]
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_PRIORITY, int(priority))
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, 64)
    sock.bind((src, int(sport)))
    sock.sendto(bytes.fromhex(payload), (dst, int(dport)))
"""


def _wire_tags(frames, expected, sport, source=LAN, ttl=63):
    seen = {}
    for frame in frames:
        ip, udp = frame.getlayer(IP), frame.getlayer(UDP)
        if ip is None or udp is None or (ip.src, ip.dst, udp.sport, udp.dport) != (
                source, WAN, sport, DPORT):
            continue
        payload = bytes(udp.payload)
        assert payload in expected and payload not in seen, ("unexpected or duplicate", payload.hex())
        assert ip.ttl == ttl, ("unexpected TTL", ip.ttl)
        tag = frame[Ether].payload
        assert type(tag) is Dot1Q and tag.type == 0x0800, ("expected exactly one 802.1Q tag", frame.summary())
        seen[payload] = (tag.vlan, tag.prio)
    assert seen == {p: (WAN_VID, pcp) for p, pcp in expected.items()}, seen
    return {p.hex(): {"vid": vid, "pcp": pcp} for p, (vid, pcp) in seen.items()}


def _qos_map(output, direction):
    match = re.search(rf"\b{direction}-qos-map\s*\{{([^}}]*)\}}", output)
    assert match, (direction, output)
    mapping = {int(source): int(priority)
               for source, priority in re.findall(r"(\d+):(\d+)", match.group(1))}
    mapping.setdefault(0, 0)
    return mapping


def _assert_qos_map(endpoint, interface, direction):
    output = _run(endpoint, "ip", "-d", "link", "show", "dev", interface)
    expected = {priority: priority for priority in range(8)}
    actual = _qos_map(output, direction)
    assert actual == expected, (interface, direction, actual, output)
    record(f"pcp-{interface}-qos-map", output)


def _run(endpoint, *argv, data=b""):
    result = endpoint.execute(argv, data=data, timeout=15)
    assert result.rc == 0, (endpoint.role, argv, result.stdout)
    return result.stdout


def _set_forward_update_priority(dut, value):
    _run(dut, "tee", IP_FORWARD_UPDATE_PRIORITY, data=f"{value}\n".encode())
    actual = _run(dut, "cat", IP_FORWARD_UPDATE_PRIORITY).strip()
    assert actual == value, (IP_FORWARD_UPDATE_PRIORITY, value, actual)


def _restore_forward_update_priority(dut, value):
    _set_forward_update_priority(dut, value)
    record("pcp-ip-forward-update-priority-restored", value)


def _vlan(cleanup, endpoint, parent, vid, address, *qos):
    name = f"askpcp{vid}"
    _run(endpoint, "ip", "link", "add", "link", parent, "name", name,
         "type", "vlan", "id", str(vid), *qos)
    cleanup.callback(_run, endpoint, "ip", "link", "del", "dev", name)
    _run(endpoint, "ip", "addr", "add", f"{address}/24", "dev", name)
    _run(endpoint, "ip", "link", "set", "dev", name, "up")
    return name


def _snapshot(dut, sport):
    flows = json.loads(_run(dut, "ynl", "--family", "fdo", "--dump", "dump-flows", "--output-json"))
    src, dst = (ipaddress.ip_address(a).packed.hex() for a in (LAN, WAN))
    return [f for f in flows if (f["src-ip"], f["dst-ip"], f["l4-proto"], f["sport"], f["dport"])
            == (src, dst, socket.IPPROTO_UDP, sport, DPORT) and f.get("offloaded")]


def _hardware_delta(before, after):
    previous = {f["id"]: f["packets"] for f in before}
    return sum(f["packets"] - previous.get(f["id"], 0) for f in after)


def _path_deltas(before_counters, after_counters, before_flows, after_flows, sport):
    return {
        "ingress": after_counters[f"i{sport}"] - before_counters[f"i{sport}"],
        "forward": after_counters[f"s{sport}"] - before_counters[f"s{sport}"],
        "hardware": _hardware_delta(before_flows, after_flows),
    }


def _decode_counters(output):
    nft = json.loads(output)
    return {item["counter"]["name"]: item["counter"]["packets"]
            for item in nft["nftables"] if "counter" in item}


def _priority_delta_matches(priority_delta, pcp, packets):
    return priority_delta == {
        priority: packets if priority == pcp else 0 for priority in range(8)
    }


def _counters(dut):
    return _decode_counters(_run(dut, "nft", "-j", "list", "table", "inet", TABLE))


def _send(lan, receiver, nic, sport, pcp, payload):
    # A reply makes the tuple eligible for UDP flowtable admission. Both peers
    # wait for the exact probe, and no background traffic survives a failure.
    with ThreadPoolExecutor(max_workers=1) as pool:
        sending = pool.submit(_run, lan, "python3", "-", LAN, WAN, str(sport),
                              str(DPORT), str(pcp), payload.hex(), nic,
                              data=SENDER.encode())
        data, address = receiver.recvfrom(2048)
        assert (data, address) == (payload, (LAN, sport)), (data, address)
        receiver.sendto(data, address)
        sending.result()


def _send_local_priority(dut, receiver, nic, sport, pcp, payload):
    ready = Event()
    sniffer = AsyncSniffer(iface=nic, promisc=False, started_callback=ready.set,
                           lfilter=lambda p: IP in p and UDP in p and
                           p[IP].src == WAN_GW and p[IP].dst == WAN and
                           p[UDP].sport == sport and p[UDP].dport == DPORT)
    sniffer.start()
    try:
        assert ready.wait(5), "WAN egress calibration capture did not start"
        _run(dut, "python3", "-", WAN_GW, WAN, str(sport), str(DPORT), str(pcp),
             payload.hex(), data=LOCAL_SENDER.encode())
        data, address = receiver.recvfrom(2048)
        assert (data, address) == (payload, (WAN_GW, sport)), (data, address)
    finally:
        frames = sniffer.stop() if sniffer.running else []
        record("pcp-egress-calibration-capture", [bytes(frame).hex() for frame in frames])
    wire = _wire_tags(frames, {payload: pcp}, sport, source=WAN_GW, ttl=64)
    record("pcp-egress-calibration-wire", wire)


def _measure(lan, dut, receiver, nic, sport, pcps, label, settle=0,
             defer_failures=False):
    expected = {f"P0-3:{label}:{i}".encode().ljust(64, b"."): pcp
                for i, pcp in enumerate(pcps)}
    before_counters = _counters(dut)
    before_flows = _snapshot(dut, sport)
    ready = Event()
    # Native Linux PF_PACKET capture reconstructs VLAN tags from AUXDATA
    # when the receive NIC strips them. Capture the parent, not the VIF.
    assert not conf.use_pcap, "P0-3 requires Scapy native VLAN AUXDATA capture"
    sniffer = AsyncSniffer(iface=nic, promisc=False, started_callback=ready.set,
                           lfilter=lambda p: IP in p and UDP in p and p[IP].dst == WAN)
    sniffer.start()
    try:
        assert ready.wait(5), "WAN capture did not start"
        for i, (payload, pcp) in enumerate(expected.items()):
            if i == 3 and settle:
                # The last samples must test past the async admission delay.
                time.sleep(settle)
            _send(lan, receiver, nic, sport, pcp, payload)
    finally:
        frames = sniffer.stop() if sniffer.running else []
        record(f"pcp-{label}-capture", [bytes(frame).hex() for frame in frames])
    after_counters = _counters(dut)
    path = _path_deltas(before_counters, after_counters, before_flows, [], sport)
    forward_hook = path["forward"]
    priority_delta = {
        priority: after_counters[f"prio{priority}"] - before_counters[f"prio{priority}"]
        for priority in range(8)
    }
    deadline = time.monotonic() + 8
    while True:
        after = _snapshot(dut, sport)
        path = _path_deltas(before_counters, after_counters, before_flows, after, sport)
        if path["ingress"] + path["hardware"] >= len(expected) or time.monotonic() >= deadline:
            break
        time.sleep(0.25)
    record(f"pcp-{label}-path", {
        "before": {"forward_hook": before_counters[f"s{sport}"],
                   "ingress_hook": before_counters[f"i{sport}"],
                   "skb_priority": {priority: before_counters[f"prio{priority}"]
                                    for priority in range(8)},
                   "flows": before_flows},
        "after_flows": after,
        "ingress_hook": path["ingress"],
        "forward_hook": forward_hook,
        "skb_priority": priority_delta,
        "hardware": path["hardware"],
    })
    path_error = None
    if (path["ingress"] < 0 or forward_hook < 0 or path["hardware"] < 0 or
            path["ingress"] + path["hardware"] != len(expected)):
        path_error = ("incomplete path attribution (nft ingress vs ASK2 hits)",
                      label, path["ingress"], forward_hook, path["hardware"])
        if not defer_failures:
            raise AssertionError(path_error)
    try:
        wire = _wire_tags(frames, expected, sport)
    except AssertionError as error:
        record(f"pcp-{label}-wire-error", str(error))
        if not defer_failures:
            raise
        wire_error = str(error)
    else:
        record(f"pcp-{label}-wire", wire)
        wire_error = None
    return forward_hook, path["hardware"], path_error, wire_error, priority_delta


def _clear_tuple(dut, ct, sport):
    # conntrack(8) exits 1 if the flow has already aged out.
    dut.execute((ct[0], "-D", *ct[1:]))
    assert "src=" not in _run(dut, ct[0], "-L", *ct[1:]), ("conntrack not retired", sport)
    deadline = time.monotonic() + 8
    while _snapshot(dut, sport):
        assert time.monotonic() < deadline, ("ASK2 rule not retired", sport)
        time.sleep(0.25)


@pytest.mark.portable
@pytest.mark.ask2
def test_routed_vlan_pcp_fallback(lab_report):
    bench = _bench()
    _assert_armed(bench)
    dut, lan, wan = (bench.endpoint(role) for role in ("dut", "lan", "wan"))
    lan_port, wan_port, nic = (bench.dut[k] for k in ("lan_if", "wan_if", "nic"))
    sports = range(SPORT, SPORT + 8)
    no_flowtable_sports = range(SPORT + 16, SPORT + 24)
    with ExitStack() as cleanup:
        original_priority_policy = _run(
            dut, "cat", IP_FORWARD_UPDATE_PRIORITY).strip()
        assert original_priority_policy in {"0", "1"}, original_priority_policy
        cleanup.callback(
            _restore_forward_update_priority, dut, original_priority_policy)
        # Isolate VLAN PCP map behavior from IPv4's default TOS-to-priority
        # update; the prior value is recorded and restored on every exit.
        _set_forward_update_priority(dut, "0")
        record("pcp-ip-forward-update-priority", {
            "original": original_priority_policy, "test": "0"})
        dut_lan = _vlan(cleanup, dut, lan_port, LAN_VID, LAN_GW, "ingress-qos-map", *QOS_MAP)
        dut_wan = _vlan(cleanup, dut, wan_port, WAN_VID, WAN_GW, "egress-qos-map", *QOS_MAP)
        _assert_qos_map(dut, dut_lan, "ingress")
        _assert_qos_map(dut, dut_wan, "egress")
        for peer, vid, address, gateway, remote in (
                (lan, LAN_VID, LAN, LAN_GW, WAN), (wan, WAN_VID, WAN, WAN_GW, LAN)):
            vif = _vlan(cleanup, peer, nic, vid, address, "egress-qos-map", *QOS_MAP)
            _run(peer, "ip", "route", "add", f"{remote}/32", "via", gateway, "dev", vif)

        # Create rather than take ownership of any pre-existing table.
        _run(dut, "nft", "create", "table", "inet", TABLE)
        cleanup.callback(_run, dut, "nft", "delete", "table", "inet", TABLE)
        all_sports = (*sports, *no_flowtable_sports)
        for sport in all_sports:
            ct = ("conntrack", "-f", "ipv4", "-p", "udp", "--orig-src", LAN, "--orig-dst", WAN,
                  "--sport", str(sport), "--dport", str(DPORT))
            assert "src=" not in _run(dut, ct[0], "-L", *ct[1:]), ("not a fresh tuple", sport)
            assert not _snapshot(dut, sport), ("stale ASK2 rule", sport)
            cleanup.callback(_clear_tuple, dut, ct, sport)
        match = f'iifname "{dut_lan}" ip saddr {LAN} ip daddr {WAN} udp dport {DPORT}'
        rules = [
            (f'add chain inet {TABLE} ingress {{ type filter hook ingress '
             f'device "{lan_port}" priority -10; policy accept; }}'),
            f"add chain inet {TABLE} forward {{ type filter hook forward priority -5; policy accept; }}",
        ]
        for sport in all_sports:
            rules.extend([
                f"add counter inet {TABLE} i{sport}",
                (f"add rule inet {TABLE} ingress ip saddr {LAN} ip daddr {WAN} "
                 f"udp sport {sport} udp dport {DPORT} counter name i{sport}"),
                f"add counter inet {TABLE} s{sport}",
                f"add rule inet {TABLE} forward {match} udp sport {sport} counter name s{sport}",
            ])
        # Sample skb->priority at FORWARD to locate ingress priority loss.
        for priority in range(8):
            rules.extend([
                f"add counter inet {TABLE} prio{priority}",
                (f"add rule inet {TABLE} forward {match} meta priority {priority} "
                 f"counter name prio{priority}"),
            ])
        _run(dut, "nft", "-f", "-", data=("\n".join(rules) + "\n").encode())

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
            receiver.settimeout(6)
            receiver.bind((WAN, DPORT))
            mismatches = []
            # Confirm a non-zero skb priority maps to the expected egress PCP
            # through the same DUT VIF, peer NIC, and capture oracle.
            _send_local_priority(dut, receiver, nic, SPORT + 32, 3,
                                 b"P0-3:egress-calibration".ljust(64, b"."))
            # With no test flowtable installed, confirm normal forwarding
            # preserves the ingress priority before testing the ASK fast path.
            for pcp, sport in enumerate(no_flowtable_sports):
                forward_hook, hw, path_error, wire_error, priority_delta = _measure(
                    lan, dut, receiver, nic, sport, [pcp], f"no-flowtable-pcp-{pcp}",
                    defer_failures=True)
                if path_error or (forward_hook, hw) != (1, 0):
                    mismatches.append((f"no-flowtable-pcp-{pcp}", "path",
                                       path_error, forward_hook, hw))
                if not _priority_delta_matches(priority_delta, pcp, 1):
                    mismatches.append((f"no-flowtable-pcp-{pcp}", "forward-priority",
                                       priority_delta))
                if wire_error:
                    mismatches.append((f"no-flowtable-pcp-{pcp}", "wire", wire_error))

            flow_rules = [
                (f"add flowtable inet {TABLE} fast {{ hook ingress priority 0; "
                 f"devices = {{ {lan_port}, {wan_port} }}; flags offload; counter; }}"),
            ]
            for sport in sports:
                flow_rules.append(
                    f"add rule inet {TABLE} forward {match} udp sport {sport} "
                    "ct state established flow add @fast")
            _run(dut, "nft", "-f", "-", data=("\n".join(flow_rules) + "\n").encode())
            # Do not let a disabled (or non-working) HW path pass all probes
            # as software. Only a warm PCP-0 tuple can certify the mixed case.
            settle = max(2, int(_run(dut, "cat", "/sys/module/ask/parameters/offload_delay_ms")) / 1000 + 1)
            assert settle < 20, ("offload delay exceeds the test's bounded measurement window", settle)
            deadline = time.monotonic() + 30
            attempt = 0
            while not _snapshot(dut, SPORT):
                assert time.monotonic() < deadline, "PCP-0 hardware admission did not converge"
                _send(lan, receiver, nic, SPORT, 0, f"P0-3:warm:{attempt}".encode())
                attempt += 1
            # Start the control on a settled hardware counter so late warmup
            # hits cannot be misattributed to measured probes.
            time.sleep(3)
            forward_hook, hw, path_error, wire_error, _ = _measure(
                lan, dut, receiver, nic, SPORT, [0, 0], "control")
            assert path_error is None, path_error
            assert wire_error is None, ("PCP-0 control wire mismatch", wire_error)
            assert (forward_hook, hw) == (0, 2), (
                "PCP-0 control did not use ASK2", forward_hook, hw)
            # Probe the exact PCP-0 tuple; a key that ignores priority can
            # misforward a later PCP!=0 packet even if fresh tuples fall back.
            _, _, path_error, wire_error, _ = _measure(
                lan, dut, receiver, nic, SPORT, range(1, 8), "established",
                defer_failures=True)
            if path_error:
                mismatches.append(("established", "path", path_error))
            if wire_error:
                mismatches.append(("established", "wire", wire_error))
            for pcp in range(1, 8):
                _, _, path_error, wire_error, _ = _measure(
                    lan, dut, receiver, nic, SPORT + pcp, [pcp] * 5,
                    f"fresh-{pcp}", settle, defer_failures=True)
                if path_error:
                    mismatches.append((f"fresh-{pcp}", "path", path_error))
                if wire_error:
                    mismatches.append((f"fresh-{pcp}", "wire", wire_error))
            assert not mismatches, ("PCP wire mismatch", mismatches)


@pytest.mark.host
def test_pcp_forward_priority_oracle_rejects_the_wrong_bucket():
    correct = {priority: int(priority == 3) for priority in range(8)}
    wrong = {priority: int(priority == 0) for priority in range(8)}

    assert _priority_delta_matches(correct, 3, 1)
    assert not _priority_delta_matches(wrong, 3, 1)


@pytest.mark.host
def test_pcp_path_accounting_includes_software_flowtable_ingress():
    sport = SPORT + 1
    before = {f"i{sport}": 10, f"s{sport}": 4}
    after = {f"i{sport}": 15, f"s{sport}": 5}
    path = _path_deltas(before, after, [], [], sport)

    assert path == {"ingress": 5, "forward": 1, "hardware": 0}
    assert path["ingress"] + path["hardware"] == 5


@pytest.mark.host
def test_pcp_wire_oracle_detects_rewrite_and_loss():
    sport, payload = SPORT, b"probe"

    def frame(pcp, vid=WAN_VID):
        tagged = (Ether() / Dot1Q(vlan=vid, prio=pcp)
                  / IP(src=LAN, dst=WAN, ttl=63) / UDP(sport=sport, dport=DPORT) / payload)
        return Ether(bytes(tagged))

    assert _wire_tags([frame(7)], {payload: 7}, sport)[payload.hex()]["pcp"] == 7
    for capture in ([frame(0)], [frame(7, LAN_VID)], [], [frame(7), frame(7)]):
        with pytest.raises(AssertionError):
            _wire_tags(capture, {payload: 7}, sport)


@pytest.mark.host
def test_pcp_hardware_accounting_does_not_count_an_existing_record():
    before = [{"id": 1, "packets": 90}]
    assert _hardware_delta(before, before) == 0
    assert _hardware_delta(before, [{"id": 1, "packets": 92}, {"id": 2, "packets": 3}]) == 5


@pytest.mark.host
def test_pcp_qos_map_readback_requires_complete_identity_mapping():
    expected = {priority: priority for priority in range(8)}
    output = "vlan id 3911 ingress-qos-map { " + " ".join(
        f"{priority}:{priority}" for priority in range(1, 8)) + " }"
    assert _qos_map(output, "ingress") == expected
    with pytest.raises(AssertionError):
        _qos_map("vlan id 3911", "ingress")
    with pytest.raises(AssertionError):
        assert _qos_map("ingress-qos-map { 0:1 1:2 }", "ingress") == expected


@pytest.mark.host
def test_pcp_nft_counter_snapshot_decoder():
    output = json.dumps({
        "nftables": [
            {"counter": {"name": "s49311", "packets": 2}},
            {"counter": {"name": "prio0", "packets": 1}},
        ],
    })
    assert _decode_counters(output) == {"s49311": 2, "prio0": 1}
