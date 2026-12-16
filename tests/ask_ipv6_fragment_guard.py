"""P0-2: verify ASK2 keeps concurrent IPv6 fragment-ID users apart."""

import ipaddress
import json
import socket
import threading
import time
from contextlib import ExitStack

import pytest
from _topology import (
    DUT_IPV6_LAN,
    DUT_IPV6_WAN,
    LAN_IPV6,
    LAN_NIC,
    WAN_IPV6,
)
from ask2_offload import _assert_armed, _bench
from ask_orch.artifacts import record

TABLE = "ask_ipv6_fragid"
FIRST_SPORT, SECOND_SPORT, DPORT = 48894, 48895, 48896
MTU = 1280
COUNT = 8


def _run(endpoint, *argv, data=b"", check=True):
    result = endpoint.execute(argv, data=data, timeout=20)
    if check:
        assert result.rc == 0, (endpoint.role, argv, result.stdout)
    return result.stdout


def _ensure_address(cleanup, endpoint, interface, address):
    links = json.loads(_run(endpoint, "ip", "-j", "-6", "addr", "show", "dev", interface))
    if any(item.get("local") == address for link in links for item in link["addr_info"]):
        return
    _run(endpoint, "ip", "-6", "addr", "add", f"{address}/64", "dev", interface, "nodad")
    cleanup.callback(_run, endpoint, "ip", "-6", "addr", "del",
                     f"{address}/64", "dev", interface)


def _add_route(cleanup, endpoint, prefix, *args):
    existing = _run(endpoint, "ip", "-6", "route", "show", "exact", prefix)
    assert not existing.strip(), ("unexpected pre-existing route", endpoint.role, prefix, existing)
    _run(endpoint, "ip", "-6", "route", "add", prefix, *args)
    cleanup.callback(_run, endpoint, "ip", "-6", "route", "del", prefix)


def _ensure_route(cleanup, endpoint, prefix, *args):
    existing = _run(endpoint, "ip", "-6", "route", "show", "exact", prefix)
    if existing.strip():
        assert " ".join(args) in existing, (
            "pre-existing route uses a different path", endpoint.role, prefix, existing)
        return
    _run(endpoint, "ip", "-6", "route", "add", prefix, *args)
    cleanup.callback(_run, endpoint, "ip", "-6", "route", "del", prefix)


def _add_neighbor(cleanup, endpoint, interface, address, mac):
    existing = json.loads(_run(
        endpoint, "ip", "-j", "-6", "neigh", "show", "to", address, "dev", interface))
    if existing:
        assert all(item.get("lladdr") == mac for item in existing), (
            "pre-existing neighbor has a different MAC", endpoint.role, address, existing)
        return
    _run(endpoint, "ip", "-6", "neigh", "replace", address, "lladdr", mac,
         "nud", "permanent", "dev", interface)
    cleanup.callback(_run, endpoint, "ip", "-6", "neigh", "del", address, "dev", interface)


def _mac(endpoint, interface):
    links = json.loads(_run(endpoint, "ip", "-j", "link", "show", "dev", interface))
    assert len(links) == 1, (interface, links)
    return links[0]["address"]


def _flows(dut):
    return json.loads(_run(
        dut, "ynl", "--family", "ask", "--dump", "dump-flows", "--output-json"))


def _forward_flow(dut, sport):
    src, dst = (ipaddress.ip_address(address).packed.hex()
                for address in (LAN_IPV6, WAN_IPV6))
    return next((flow for flow in _flows(dut)
                 if flow.get("offloaded")
                 and flow.get("src-ip") == src and flow.get("dst-ip") == dst
                 and int(flow.get("l4-proto", -1)) == socket.IPPROTO_UDP
                 and int(flow.get("sport", -1)) == sport
                 and int(flow.get("dport", -1)) == DPORT), None)


def _admission_fallbacks(dut):
    info = json.loads(_run(dut, "ynl", "--family", "ask", "--do", "get-info", "--output-json"))
    return int(info["info"]["fallback"]["admission-gate"])


def _send_warmup(lan, sport):
    script = f"""
import socket
s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
s.settimeout(3)
s.bind(({LAN_IPV6!r}, {sport}))
for n in range(8):
    payload = (b'warm-%d' % n).ljust(64, b'.')
    s.sendto(payload, ({WAN_IPV6!r}, {DPORT}))
    data, _ = s.recvfrom(2048)
    assert data == payload, (n, data)
s.close()
"""
    _run(lan, "python3", "-", data=script.encode())


def _large_probe(lan, dut_lan_mac):
    script = f"""
from scapy.all import Ether, IPv6, UDP, Raw, ICMPv6PacketTooBig, srp1
packet = (Ether(dst={dut_lan_mac!r}) /
          IPv6(src={LAN_IPV6!r}, dst={WAN_IPV6!r}) /
          UDP(sport={SECOND_SPORT}, dport={DPORT}) / Raw(b'probe'.ljust(1400, b'!')))
answer = srp1(packet, iface={LAN_NIC!r}, timeout=4, verbose=False)
assert answer is not None and ICMPv6PacketTooBig in answer, answer
assert answer[ICMPv6PacketTooBig].mtu == {MTU}, answer.summary()
"""
    _run(lan, "python3", "-", data=script.encode())


def _assert_flow_packet_growth(before, after, required):
    packets = int(after["packets"]) - int(before["packets"])
    assert packets >= required, (
        "FMan ehash counters did not account for the hardware-fragmented datagrams",
        packets, before, after)
    return packets


@pytest.mark.host
def test_first_flow_counter_oracle_ignores_unrelated_hits():
    required = 2
    first_before = {"packets": 7}
    first_after = {"packets": 7}
    other_before = {"packets": 3}
    other_after = {"packets": 3 + required}
    assert int(other_after["packets"]) - int(other_before["packets"]) >= required

    with pytest.raises(AssertionError):
        _assert_flow_packet_growth(first_before, first_after, required)


def _send_payloads(lan, dut_lan_mac):
    script = f"""
from scapy.all import Ether, IPv6, UDP, Raw, fragment6, sendp
eth = Ether(dst={dut_lan_mac!r})
def packet(sport, payload):
    return IPv6(src={LAN_IPV6!r}, dst={WAN_IPV6!r})/UDP(sport=sport, dport={DPORT})/Raw(payload)
frames = []
for n in range({COUNT}):
    hardware = packet({FIRST_SPORT}, (b'hardware-%02d' % n).ljust(1400, b'H'))
    software = packet({SECOND_SPORT}, (b'software-%02d' % n).ljust(1400, b'S'))
    frames.extend([eth/hardware, *(eth/frag for frag in fragment6(software, {MTU}))])
sendp(frames, iface={LAN_NIC!r}, inter=0.01, verbose=False)
"""
    _run(lan, "python3", "-", data=script.encode())


@pytest.mark.portable
@pytest.mark.ask2
def test_fragment_id_pair_guard(lab_report):
    """Keep the second IPv6 UDP flow on the software PMTU/fragment path."""
    bench = _bench()
    _assert_armed(bench)
    dut, lan, wan = (bench.endpoint(role) for role in ("dut", "lan", "wan"))
    lan_port, wan_port, nic = (bench.dut[key] for key in ("lan_if", "wan_if", "nic"))
    assert _run(dut, "cat", "/sys/module/ask/parameters/ipv6_hw_frag").strip() == "Y"

    received = {}
    errors = []
    stop = threading.Event()

    def serve():
        try:
            with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as receiver:
                receiver.settimeout(0.2)
                receiver.bind((WAN_IPV6, DPORT))
                ready.set()
                while not stop.is_set():
                    try:
                        payload, peer = receiver.recvfrom(2048)
                    except TimeoutError:
                        continue
                    if len(payload) == 1400:
                        received[payload] = received.get(payload, 0) + 1
                    receiver.sendto(payload, peer)
        except OSError as error:
            errors.append(repr(error))
            ready.set()

    server = None
    try:
        with ExitStack() as cleanup:
            forwarding = _run(dut, "sysctl", "-n", "net.ipv6.conf.all.forwarding").strip()
            _run(dut, "sysctl", "-w", "net.ipv6.conf.all.forwarding=1")
            cleanup.callback(_run, dut, "sysctl", "-w",
                             f"net.ipv6.conf.all.forwarding={forwarding}")

            for endpoint, interface, address in (
                (dut, lan_port, DUT_IPV6_LAN),
                (dut, wan_port, DUT_IPV6_WAN),
                (lan, nic, LAN_IPV6),
                (wan, nic, WAN_IPV6),
            ):
                _ensure_address(cleanup, endpoint, interface, address)
                network = str(ipaddress.ip_network(f"{address}/64", strict=False))
                _ensure_route(cleanup, endpoint, network, "dev", interface)

            dut_lan_mac, dut_wan_mac = _mac(dut, lan_port), _mac(dut, wan_port)
            lan_mac, wan_mac = _mac(lan, nic), _mac(wan, nic)
            for endpoint, interface, address, mac in (
                (dut, lan_port, LAN_IPV6, lan_mac),
                (dut, wan_port, WAN_IPV6, wan_mac),
                (lan, nic, DUT_IPV6_LAN, dut_lan_mac),
                (wan, nic, DUT_IPV6_WAN, dut_wan_mac),
            ):
                _add_neighbor(cleanup, endpoint, interface, address, mac)

            _add_route(cleanup, lan, f"{WAN_IPV6}/128", "via", DUT_IPV6_LAN, "dev", nic, "onlink")
            _add_route(cleanup, wan, f"{LAN_IPV6}/128", "via", DUT_IPV6_WAN, "dev", nic, "onlink")
            _add_route(cleanup, dut, f"{WAN_IPV6}/128", "dev", wan_port,
                       "mtu", "lock", str(MTU))

            existing = dut.execute(["nft", "list", "table", "inet", TABLE], timeout=10)
            assert existing.rc != 0, ("test nft table already exists", existing.stdout)
            _run(dut, "nft", "add", "table", "inet", TABLE)
            cleanup.callback(_run, dut, "nft", "delete", "table", "inet", TABLE)
            rules = f"""
add flowtable inet {TABLE} fast {{ hook ingress priority 0; devices = {{ {lan_port}, {wan_port} }}; flags offload; }}
add chain inet {TABLE} forward {{ type filter hook forward priority 0; policy accept; }}
add rule inet {TABLE} forward ip6 saddr {LAN_IPV6} udp sport {{ {FIRST_SPORT}, {SECOND_SPORT} }} udp dport {DPORT} ct state established flow add @fast
"""
            _run(dut, "nft", "-f", "-", data=rules.encode())

            ct_args = ("-f", "ipv6", "-p", "udp", "--orig-src", LAN_IPV6,
                       "--orig-dst", WAN_IPV6, "--dport", str(DPORT))
            for sport in (FIRST_SPORT, SECOND_SPORT):
                old = _run(dut, "conntrack", "-L", *ct_args, "--sport", str(sport), check=False)
                assert "src=" not in old, ("stale conntrack tuple", sport, old)
                cleanup.callback(_run, dut, "conntrack", "-D", *ct_args,
                                 "--sport", str(sport), check=False)

            ready = threading.Event()
            server = threading.Thread(target=serve, name="ask-ipv6-fragid", daemon=True)
            server.start()
            assert ready.wait(5), "WAN UDP receiver did not start"
            assert not errors, errors
            _send_warmup(lan, FIRST_SPORT)
            deadline = time.monotonic() + 30
            first = _forward_flow(dut, FIRST_SPORT)
            while first is None and time.monotonic() < deadline:
                _send_warmup(lan, FIRST_SPORT)
                time.sleep(0.25)
                first = _forward_flow(dut, FIRST_SPORT)
            assert first is not None, "first IPv6 UDP flow did not enter ASK2"
            fallback_before = _admission_fallbacks(dut)

            deadline = time.monotonic() + 10
            fallback_after = fallback_before
            while fallback_after <= fallback_before and time.monotonic() < deadline:
                _send_warmup(lan, SECOND_SPORT)
                _send_warmup(lan, FIRST_SPORT)
                fallback_after = _admission_fallbacks(dut)
                time.sleep(0.25)
            assert fallback_after > fallback_before, "second flow did not count an admission fallback"
            first_before = _forward_flow(dut, FIRST_SPORT)
            assert first_before is not None, "first hardware flow was evicted"
            assert _forward_flow(dut, SECOND_SPORT) is None, "second same-pair flow entered ASK2"

            _large_probe(lan, dut_lan_mac)
            _send_payloads(lan, dut_lan_mac)
            expected = {
                (f"hardware-{n:02d}".encode()).ljust(1400, b"H"): 1 for n in range(COUNT)
            }
            expected.update({
                (f"software-{n:02d}".encode()).ljust(1400, b"S"): 1 for n in range(COUNT)
            })
            deadline = time.monotonic() + 10
            while received != expected and time.monotonic() < deadline:
                assert not errors, errors
                time.sleep(0.1)
            assert received == expected, {"received": received, "expected": expected}

            first_after = _forward_flow(dut, FIRST_SPORT)
            assert first_after is not None, "first hardware flow disappeared"
            first_flow_packets = _assert_flow_packet_growth(
                first_before, first_after, COUNT)
            assert _forward_flow(dut, SECOND_SPORT) is None, "second flow was admitted after fragmentation"
            record("ipv6-fragment-id-pair", {
                "first_flow_before": first_before,
                "first_flow_after": first_after,
                "first_flow_packets_delta": first_flow_packets,
                "admission_fallbacks": [fallback_before, fallback_after],
                "intact_datagrams": sum(received.values()),
            })
    finally:
        stop.set()
        if server:
            server.join(timeout=3)
            assert not server.is_alive(), "WAN UDP receiver did not stop"
        assert not errors, errors
