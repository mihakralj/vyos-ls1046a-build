"""Host regression tests for the hardened FDO bridge runner (bin/testrig-fdo-bridge.sh)."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
GEN_IF = "enp1s0f0np0"


def _load_matrix_table():
    spec = importlib.util.spec_from_file_location("fdo_matrix_table", ROOT / "bin/fdo-matrix-table.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FAKE_SSH_PY = r'''
import json, os, re, shlex, sys
from pathlib import Path

args = sys.argv[1:]
# Strip ssh flags (-n, -o ..., -i ...)
i = 0
while i < len(args):
    if args[i] == "-n":
        i += 1
    elif args[i] in ("-o", "-i"):
        i += 2
    else:
        break
host = args[i]
cmd = " ".join(args[i + 1 :])

state_path = Path(os.environ["FAKE_STATE"])
calls_path = Path(os.environ["CALLS"])
state = json.loads(state_path.read_text())

with calls_path.open("a") as fh:
    fh.write(f"{host}: {cmd}\n")

def save():
    state_path.write_text(json.dumps(state))

if host == "test@dut":
    if "ip addr flush" in cmd or "ip link del eth3.10" in cmd or "ip link del eth4.20" in cmd:
        sys.stderr.write("FORBIDDEN destructive DUT command\n")
        sys.exit(99)
    if "cat /proc/sys/kernel/random/boot_id" in cmd:
        print(state["boot"])
        sys.exit(0)
    if "test -e /sys/module/fdo/parameters/bridge_offload" in cmd:
        sys.exit(0 if state.get("has_bridge_offload", True) else 1)
    if "cat /sys/module/fdo/parameters/bridge_offload" in cmd:
        print("Y" if state.get("bridge_offload", 1) else "N")
        sys.exit(0)
    if "tee /sys/module/fdo/parameters/bridge_offload" in cmd:
        m = re.search(r"echo ([01])", cmd)
        if m:
            state["bridge_offload"] = int(m.group(1))
            save()
        sys.exit(0)
    if "cat /sys/kernel/debug/fman_pcd/0/fe_arm" in cmd:
        faulted = state.get("faulted", "(none)")
        staging = state.get("staging", "no")
        armed = state.get("armed", "0x09 0x0d 0x10 0x11")
        print("fe_pool engaged:  YES")
        print(f"Armed ports: {armed}")
        print(f"Faulted ports: {faulted}")
        print(f"FE fault/staging: {staging}")
        sys.exit(0)
    if "grep -c 'keysz=16 '" in cmd:
        print(state.get("bridge_records", 0))
        sys.exit(0)
    if "awk '/keysz=16 /" in cmd:
        print(state.get("bridge_hits", 0))
        sys.exit(0)
    if "grep '^cpu ' /proc/stat" in cmd:
        tick = state.get("cpu_tick", 0)
        state["cpu_tick"] = tick + 1
        save()
        # ~2% busy between consecutive calls
        print(f"cpu  {tick * 2} 0 0 {1000 + tick * 98} 0 0 0 0 0 0")
        sys.exit(0)
    if "journalctl -k -b" in cmd:
        print(state.get("kernel_errors", 0))
        sys.exit(0)
    if "pcd-snapshot capture" in cmd:
        state["pcd_captured"] = True
        save()
        sys.exit(0)
    if "pcd-snapshot diff" in cmd:
        if state.get("fail_pcd_diff"):
            print("MISMATCH in MURAM", file=sys.stderr)
            sys.exit(1)
        print("pcd-snapshot diff: OK (identical)")
        sys.exit(0)
    if "test -x /usr/local/bin/pcd-snapshot" in cmd:
        sys.exit(0)
    if "cat /sys/class/net/eth3/mtu /sys/class/net/eth4/mtu" in cmd:
        print(state["mtu"]["eth3"])
        print(state["mtu"]["eth4"])
        sys.exit(0)
    if '/sys/class/net/$i/master' in cmd:
        m3 = state["masters"].get("eth3")
        m4 = state["masters"].get("eth4")
        print(m3 or "-")
        print(m4 or "-")
        sys.exit(0)
    if "/sys/class/net/eth3/master" in cmd or "/sys/class/net/eth4/master" in cmd:
        if "readlink" in cmd:
            m = re.search(r"/sys/class/net/(eth[34])/master", cmd)
            master = state["masters"].get(m.group(1)) if m else None
            if master:
                print(master)
                sys.exit(0)
            sys.exit(1)
        m3 = state["masters"].get("eth3")
        m4 = state["masters"].get("eth4")
        print(f"{m3 or '-'} {m4 or '-'}")
        sys.exit(0)
    if "ip link add " in cmd and " type bridge" in cmd:
        m = re.search(r"ip link add (\S+) type bridge", cmd)
        br = m.group(1)
        state["bridges"].append(br)
        if "eth3 master" in cmd:
            state["masters"]["eth3"] = br
        if "eth4 master" in cmd:
            state["masters"]["eth4"] = br
        save()
        sys.exit(0)
    if "nomaster" in cmd:
        if state.get("fail_nomaster"):
            sys.exit(1)
        if "for p in eth3 eth4" in cmd or "eth3 nomaster" in cmd:
            state["masters"]["eth3"] = None
        if "for p in eth3 eth4" in cmd or "eth4 nomaster" in cmd:
            state["masters"]["eth4"] = None
        m = re.search(r'ip link del "([^"]+)"', cmd) or re.search(r"ip link del (\S+)", cmd)
        if m and m.group(1) in state["bridges"]:
            state["bridges"].remove(m.group(1))
        state["bridge_records"] = 0
        save()
        sys.exit(0)
    if "ip link show dev " in cmd:
        m = re.search(r"ip link show dev (\S+)", cmd)
        sys.exit(0 if m and m.group(1) in state["bridges"] else 1)
    sys.exit(0)

if host in ("test@gen1", "test@gen2"):
    g = "g1" if host == "test@gen1" else "g2"
    gen_if = os.environ.get("GEN_IF_NS") if os.environ.get("RIG_NS") else os.environ["GEN_IF"]
    if " bash -c " in cmd:
        cmd = shlex.split(cmd)[-1]
    if f"cat /sys/class/net/{gen_if}/mtu" in cmd:
        print(state["gen_mtu"][g])
        sys.exit(0)
    if "ip -o addr show dev" in cmd:
        for addr in state["gen_addrs"][g]:
            print(addr)
        sys.exit(0)
    if "ip addr add " in cmd or "ip -6 addr add " in cmd:
        for tok in re.findall(r"addr add (\S+)", cmd):
            if tok not in state["gen_addrs"][g]:
                state["gen_addrs"][g].append(tok)
        save()
        sys.exit(0)
    if "ip addr del " in cmd or "ip -6 addr del " in cmd:
        for tok in re.findall(r"addr del (\S+)", cmd):
            if tok in state["gen_addrs"][g]:
                state["gen_addrs"][g].remove(tok)
        save()
        sys.exit(0)
    if "ss -H -ltn" in cmd:
        if state.get("port_busy"):
            print("LISTEN 0 128 0.0.0.0:5277 0.0.0.0:*")
        sys.exit(0)
    if "python3 - remove /tmp/wgrig-srv-" in cmd:
        state["iperf_srv"] = False
        save()
        sys.exit(0)
    if "python3 - identity /tmp/wgrig-srv-" in cmd:
        print("1234:5678:5277")
        sys.exit(0)
    if "python3 - start /tmp/wgrig-srv-" in cmd:
        state["iperf_srv"] = True
        save()
        sys.exit(0)
    if "ping " in cmd:
        sys.exit(0)
    if "iperf3 -c " in cmd:
        mtu = state["gen_mtu"][g]
        bidir = "--bidir" in cmd
        reverse = bool(re.search(r"(?:^| )-R(?: |$)", cmd))
        m_dur = re.search(r"(?:^| )-t (\d+)", cmd)
        dur = int(m_dur.group(1)) if m_dur else 5
        m_st = re.search(r"(?:^| )-P (\d+)", cmd)
        streams = int(m_st.group(1)) if m_st else 4
        bps = (9.89e9 if mtu == 9000 else 9.35e9)
        overrun = float(state.get("terminal_overrun_sec", 0.0))
        intervals = []
        for s in range(0, dur):
            is_last = (s == dur - 1)
            sec = 1.0 + (overrun if is_last else 0.0)
            rate = (0.0 if (is_last and overrun > 0) else bps)
            iv = {"sum": {
                "start": float(s),
                "end": float(s) + sec,
                "seconds": sec,
                "bits_per_second": rate,
                "bytes": int(round(rate * sec / 8.0)),
                "omitted": False,
                "sender": not reverse,
            }}
            if bidir:
                rev_rate = (0.0 if (is_last and overrun > 0) else bps * 0.94)
                iv["sum_bidir_reverse"] = {
                    "start": float(s),
                    "end": float(s) + sec,
                    "seconds": sec,
                    "bits_per_second": rev_rate,
                    "bytes": int(round(rev_rate * sec / 8.0)),
                    "omitted": False,
                    "sender": False,
                }
            intervals.append(iv)
        state["bridge_hits"] = state.get("bridge_hits", 0) + 100000
        save()
        m_cc = re.search(r"(?:^| )-C (\S+)", cmd)
        cc = m_cc.group(1) if m_cc else "bbr"
        total_sec = float(dur) + overrun
        end = {
            "sum_sent": {"seconds": total_sec, "bits_per_second": bps},
            "sum_received": {"seconds": total_sec, "bits_per_second": bps},
            "sender_tcp_congestion": state.get("fake_sender_cc", cc),
            "receiver_tcp_congestion": state.get("fake_receiver_cc", cc),
        }
        if bidir:
            end["sum_sent_bidir_reverse"] = {"seconds": total_sec, "bits_per_second": bps * 0.94}
            end["sum_received_bidir_reverse"] = {"seconds": total_sec, "bits_per_second": bps * 0.94}
        start = {
            "tcp_mss_default": 8948 if mtu == 9000 else 1448,
            "test_start": {
                "protocol": "TCP",
                "num_streams": streams,
                "duration": dur,
                "reverse": 1 if reverse else 0,
                "bidir": 1 if bidir else 0,
            },
        }
        print(json.dumps({"start": start, "intervals": intervals, "end": end}))
        sys.exit(0)
    sys.exit(0)

sys.stderr.write(f"unexpected host {host}\n")
sys.exit(1)
'''


def _baseline():
    return {
        "boot": "020b5ec3-7705-49a0-859a-db4d0fac67af",
        "has_bridge_offload": True,
        "bridge_offload": 1,
        "armed": "0x09 0x0d 0x10 0x11",
        "faulted": "(none)",
        "staging": "no",
        "mtu": {"eth3": 1500, "eth4": 1500},
        "masters": {"eth3": None, "eth4": None},
        "bridges": [],
        "bridge_records": 0,
        "bridge_hits": 0,
        "kernel_errors": 0,
        "gen_mtu": {"g1": 1500, "g2": 1500},
        "gen_addrs": {"g1": [], "g2": []},
        "iperf_srv": False,
    }


@pytest.fixture
def rig(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shutil.copy(ROOT / "bin/testrig-env.sh", bindir / "testrig-env.sh")
    for helper in ("testrig-wg-resource.sh", "testrig-wg-server.py", "testrig-wgfp-stop.py", "testrig_iperf.py"):
        shutil.copy(ROOT / "bin" / helper, bindir / helper)
    source = (ROOT / "bin/testrig-fdo-bridge.sh").read_text().replace(
        "/tmp/testrig-dut2-battery.lock", str(tmp_path / "dut2-battery.lock"),
    )
    runner = bindir / "testrig-fdo-bridge.sh"
    runner.write_text(source)
    runner.chmod(0o755)

    # Fake testrig-fdo-9k.sh to verify jumbo fencing order & state transitions
    fake9k = bindir / "testrig-fdo-9k.sh"
    fake9k.write_text(
        f'#!{sys.executable}\n'
        'import json, os, sys\n'
        'from pathlib import Path\n'
        'mode = sys.argv[1]\n'
        'st_p = Path(os.environ["FAKE_STATE"])\n'
        'st = json.loads(st_p.read_text())\n'
        'with Path(os.environ["CALLS"]).open("a") as fh:\n'
        '    fh.write(f"9k:{mode} masters={st[\'masters\']} bridges={st[\'bridges\']}\\n")\n'
        'if mode in ("up", "down"):\n'
        '    assert st["masters"]["eth3"] is None and st["masters"]["eth4"] is None, "bridge still active during 9k transition!"\n'
        '    m = 9000 if mode == "up" else 1500\n'
        '    st["mtu"] = {"eth3": m, "eth4": m}\n'
        '    st["gen_mtu"] = {"g1": m, "g2": m}\n'
        '    st_p.write_text(json.dumps(st))\n'
    )
    fake9k.chmod(0o755)

    # Fake testrig-fdo-mode.sh: S0/S1 toggle the armed ports, the sampler reports the wanted mode
    fakemode = bindir / "testrig-fdo-mode.sh"
    fakemode.write_text(
        f'#!{sys.executable}\n'
        'import json, os, sys\n'
        'from pathlib import Path\n'
        'st_p = Path(os.environ["FAKE_STATE"])\n'
        'st = json.loads(st_p.read_text())\n'
        'with Path(os.environ["CALLS"]).open("a") as fh:\n'
        '    fh.write("mode:" + " ".join(sys.argv[1:]) + ("" if sys.argv[1] == "sample-start" else f" mtu={st[\'mtu\'][\'eth3\']}") + "\\n")\n'
        'cmd = sys.argv[1]\n'
        'if cmd in ("s0", "s1"):\n'
        '    if cmd == "s1" and st.get("fail_s1"):\n'
        '        sys.exit(1)\n'
        '    st["armed"] = "0x09 0x0d" if cmd == "s0" else "0x09 0x0d 0x10 0x11"\n'
        '    st_p.write_text(json.dumps(st))\n'
        'elif cmd == "sample-stop":\n'
        '    print(f"FEARM_VERDICT=VALID samples=9 bad=0 want={sys.argv[3]}")\n'
    )
    fakemode.chmod(0o755)

    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    fake_ssh_script = fakebin / "fake_ssh.py"
    fake_ssh_script.write_text(FAKE_SSH_PY)
    ssh = fakebin / "ssh"
    ssh.write_text(f'#!/bin/sh\nexec {sys.executable} {fake_ssh_script} "$@"\n')
    ssh.chmod(0o755)
    sleep = fakebin / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n")
    sleep.chmod(0o755)
    pgrep = fakebin / "pgrep"
    pgrep.write_text("#!/bin/sh\nexit 1\n")
    pgrep.chmod(0o755)

    state = tmp_path / "state.json"
    state.write_text(json.dumps(_baseline()))
    calls = tmp_path / "calls"
    rig_out = tmp_path / "rig-out"
    rig_out.mkdir()
    outdir = tmp_path / "results"

    env = os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "XDG_STATE_HOME": str(tmp_path / "xdg"),
        "TESTRIG_ENV": str(tmp_path / "no-rig-config"),
        "RIG_OUT": str(rig_out),
        "FDO_DUT": "test@dut",
        "GEN1": "test@gen1",
        "GEN2": "test@gen2",
        "GEN_IF": GEN_IF,
        "RIG_KEY": "",
        "RIG_PARITY": "0",
        "OUTDIR": str(outdir),
        "REPS": "1",
        "DUR": "5",
        "STEADY_FROM": "1",
        "BIDIR_DUR": "5",
        "BIDIR_STEADY_FROM": "1",
        "FAKE_STATE": str(state),
        "CALLS": str(calls),
    }

    def run(*args, **extra):
        return subprocess.run(
            ["bash", str(runner), *args],
            env=env | extra,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def current():
        return json.loads(state.read_text())

    def log():
        return calls.read_text().splitlines() if calls.exists() else []

    def lease():
        return tmp_path / "xdg" / "testrig-fdo-bridge" / "lease"

    return run, log, current, state, lease, outdir


@pytest.mark.parametrize("args", [(), ("bogus",), ("run", "extra")])
def test_missing_or_invalid_mode_refuses_before_remote_access_or_output(rig, args):
    run, log, _, _, lease, outdir = rig
    res = run(*args)
    assert res.returncode == 2
    assert "usage:" in res.stderr.lower()
    assert not log()
    assert not outdir.exists()
    assert not lease().exists()


@pytest.mark.parametrize("extra", [
    {"MTUS": "1500 4000"},
    {"BRIDGE_OFFLOAD": "2"},
    {"DUR": "3", "STEADY_FROM": "3"},
    {"OUTDIR": ""},
])
def test_invalid_parameters_refuse_before_ssh(rig, extra):
    run, log, _, _, lease, _ = rig
    res = run("run", **extra)
    assert res.returncode == 2
    assert not log()
    assert not lease().exists()


@pytest.mark.parametrize("mode", ["preflight", "status"])
def test_inspection_modes_are_read_only(rig, mode):
    run, _, current, _, lease, outdir = rig
    before = current()
    res = run(mode, MTUS="1500")
    assert res.returncode == 0, res.stderr
    assert current() == before
    assert not lease().exists()
    assert not outdir.exists()


def test_preflight_refuses_existing_lease_and_preserves_it(rig):
    run, _, _, _, lease, _ = rig
    lease().parent.mkdir(parents=True)
    lease().write_text("TOKEN=deadbeef\n")
    res = run("preflight", MTUS="1500")
    assert res.returncode != 0
    assert "lease" in res.stderr.lower()
    assert lease().read_text() == "TOKEN=deadbeef\n"


def test_preflight_refuses_premastered_port(rig):
    run, _, current, state, _, _ = rig
    st = current()
    st["masters"]["eth3"] = "br0"
    state.write_text(json.dumps(st))
    res = run("preflight", MTUS="1500")
    assert res.returncode != 0
    assert "master" in res.stderr.lower()


@pytest.mark.parametrize("namespace", ["", "n106"])
def test_run_1500_only_emits_matrix_csv_and_restores_without_destructive_dut_ops(rig, namespace):
    run, log, current, _, lease, outdir = rig
    res = run("run", MTUS="" if namespace else "1500", RIG_NS=namespace, GEN_IF_NS="enp1s0f1np1")
    assert res.returncode == 0, res.stdout + res.stderr
    assert not lease().exists()
    st = current()
    assert st["masters"] == {"eth3": None, "eth4": None}
    assert st["bridges"] == []
    assert st["gen_addrs"] == {"g1": [], "g2": []}
    assert st["iperf_srv"] is False
    assert st["pcd_captured"] is True
    assert any("pcd-snapshot diff" in line for line in log())
    assert not any("9k:" in line for line in log())
    if namespace:
        calls = [line for line in log() if line.startswith(("test@gen1:", "test@gen2:"))]
        assert calls and all("sudo ip netns exec n106 " in line for line in calls)
        assert any("enp1s0f1np1" in line for line in calls)

    csv_file = outdir / "bridge-1500.csv"
    assert csv_file.exists()
    table = _load_matrix_table().collect(outdir)
    for fam in ("4", "6"):
        for d in ("up", "down", "bidir"):
            val, count, verdict, _ = table[("bridge", fam, d)]
            assert count == 1 and val is not None and val > 9.0
            assert verdict == "HW"


def test_namespaced_jumbo_refuses_before_ssh(rig):
    run, log, _, _, lease, _ = rig
    res = run("run", RIG_NS="n106", GEN_IF_NS="enp1s0f1np1", MTUS="1500 9000")
    assert res.returncode == 2
    assert "9000 is not supported with RIG_NS" in res.stderr
    assert not log()
    assert not lease().exists()


def test_run_1500_and_9000_fences_jumbo_via_fdo_9k_and_emits_both_rows(rig):
    run, log, current, _, lease, outdir = rig
    res = run("run", MTUS="1500 9000")
    assert res.returncode == 0, res.stdout + res.stderr
    assert not lease().exists()
    st = current()
    assert st["mtu"] == {"eth3": 1500, "eth4": 1500}
    assert st["gen_mtu"] == {"g1": 1500, "g2": 1500}
    assert st["masters"] == {"eth3": None, "eth4": None}
    assert st["bridges"] == []

    lines = log()
    assert any(l.startswith("9k:preflight") for l in lines)
    assert any(l.startswith("9k:up") for l in lines)
    assert any(l.startswith("9k:down") for l in lines)

    table = _load_matrix_table().collect(outdir)
    for row in ("bridge", "bridge-9k"):
        for fam in ("4", "6"):
            for d in ("up", "down", "bidir"):
                val, count, verdict, _ = table[(row, fam, d)]
                assert count == 1 and val is not None and val > 9.0
                assert verdict == "HW"


def test_cleanup_retains_lease_when_pcd_snapshot_diff_fails(rig):
    run, _, current, state, lease, _ = rig
    st = current()
    st["fail_pcd_diff"] = True
    state.write_text(json.dumps(st))
    res = run("run", MTUS="1500")
    assert res.returncode != 0
    assert lease().exists(), "lease must be retained when teardown verification fails"


def test_s0_disarms_inside_each_phase_and_rearms_before_jumbo_transitions(rig):
    run, log, current, _, lease, outdir = rig
    res = run("run", MTUS="1500 9000", FDO_MODE="s0", BRIDGE_OFFLOAD="0", FB_FEARM_TAG="t1")
    assert res.returncode == 0, res.stdout + res.stderr
    assert not lease().exists()
    assert current()["armed"] == "0x09 0x0d 0x10 0x11"
    seq = [l.split(" masters=")[0] for l in log() if l.startswith(("mode:", "9k:up", "9k:down"))]
    assert seq == [
        "mode:s0 mtu=1500", "mode:sample-start t1-1500", "mode:sample-stop t1-1500 s0 mtu=1500",
        "mode:s1 mtu=1500", "9k:up",
        "mode:s0 mtu=9000", "mode:sample-start t1-9000", "mode:sample-stop t1-9000 s0 mtu=9000",
        "mode:s1 mtu=9000", "9k:down",
    ], seq
    verdicts = (outdir / "fearm.txt").read_text().splitlines()
    assert verdicts == ["FEARM_VERDICT=VALID samples=9 bad=0 want=s0"] * 2
    assert (outdir / "bridge-1500.csv").read_text().splitlines()[0].endswith(",hw_hits")


def test_s0_failure_restores_s1_in_cleanup(rig):
    run, log, current, state, lease, _ = rig
    st = current()
    st["fail_pcd_diff"] = True
    state.write_text(json.dumps(st))
    res = run("run", MTUS="1500", FDO_MODE="s0")
    assert res.returncode != 0
    assert current()["armed"] == "0x09 0x0d 0x10 0x11"
    assert [l for l in log() if l.startswith("mode:")][-1].startswith("mode:s1")
    assert lease().exists()


def test_s0_retains_lease_when_s1_restore_fails(rig):
    run, _, current, state, lease, _ = rig
    st = current()
    st["fail_s1"] = True
    state.write_text(json.dumps(st))
    res = run("run", MTUS="1500", FDO_MODE="s0")
    assert res.returncode != 0
    assert lease().exists(), "a disarmed DUT must never release the lease"


def test_single_stream_selects_and_enforces_cubic(rig):
    run, log, _, _, lease, _ = rig
    res = run("run", MTUS="1500", STREAMS="1")
    assert res.returncode == 0, res.stdout + res.stderr
    assert not lease().exists()
    clients = [line for line in log() if "iperf3 -c " in line]
    assert clients and all(" -C cubic" in line for line in clients)


def test_single_stream_rejects_receiver_congestion_mismatch(rig):
    run, _, current, state, _, _ = rig
    st = current()
    st["fake_receiver_cc"] = "bbr"
    state.write_text(json.dumps(st))
    res = run("run", MTUS="1500", STREAMS="1")
    assert res.returncode != 0
    assert "receiver congestion control 'bbr', expected 'cubic'" in res.stderr


def test_terminal_stalled_interval_is_excluded_from_steady_score(rig):
    run, _, current, state, _, outdir = rig
    st = current()
    st["terminal_overrun_sec"] = 2.0
    state.write_text(json.dumps(st))
    res = run("run", MTUS="1500")
    assert res.returncode == 0, res.stdout + res.stderr
    table = _load_matrix_table().collect(outdir)
    val, count, verdict, _ = table[("bridge", "4", "up")]
    assert count == 1 and val == pytest.approx(9.35, abs=0.01) and verdict == "HW"
