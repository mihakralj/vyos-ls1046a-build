"""bin/perf-ingest.py: result files reach the ledger once, with valid fields only."""
import csv
import importlib.util
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
CELL = "ts,cell,gbps,dut_busy,dut_softirq,gen_cpu,retrans,hw_pkts,data_pkts_est,hw_ratio,verdict\n"
LONG = "manifest_row,metric,value,unit,verdict,proof_kind,mode\n"


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("perf_ingest", ROOT / "bin/perf-ingest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path / "repo"
    (root / "perf").mkdir(parents=True)
    for name, path in (("RUNS", module.RUNS), ("CAMP", module.CAMP)):
        copy = root / "perf" / Path(path).name
        copy.write_text(Path(path).read_text().splitlines()[0] + "\n")
        monkeypatch.setattr(module, name, str(copy))
    monkeypatch.setattr(module, "ROOT", str(root))
    monkeypatch.chdir(root)

    def ingest(text, *extra, option="--csv", name="result.csv"):
        (root / name).write_text(text)
        monkeypatch.setattr(sys, "argv", [
            "perf-ingest.py", option, name, "--dut-os", "fdo", "--dut-host", "dut", "--image", "test",
            "--campaign", "c1", *extra])
        return module.main()

    def rows(path):
        with open(path, newline="") as stream:
            return list(csv.DictReader(stream))
    module.ingest, module.rows, module.root = ingest, rows, root
    return module


def test_cells_map_to_catalogue_rows_and_are_ingested_once(ledger, capsys):
    text = (CELL + "2026-01-01T00:00:00Z,unicast-v4,9.4,1,2,3,0,10,10,1.0,PASS\n"
            "2026-01-01T00:01:00Z,unicast-v4,9.3,1,2,3,0,10,10,1.0,PASS\n"
            "2026-01-01T00:02:00Z,unicast-v6,9.2,1,2,3,0,0,0,0,SKIP\n"
            "2026-01-01T00:03:00Z,no-such-cell,1,1,1,1,0,0,0,0,PASS\n")
    assert ledger.ingest(text) == 0
    rows = ledger.rows(ledger.RUNS)
    assert [(row["run_id"], row["test_id"], row["value"]) for row in rows] == [
        ("c1-R01-1", "R01", "9.4"), ("c1-R01-2", "R01", "9.3")]
    assert "no catalogue row for cell 'no-such-cell'" in capsys.readouterr().err
    campaign, = ledger.rows(ledger.CAMP)
    assert (campaign["campaign_id"], campaign["started_utc"]) == ("c1", "2026-01-01T00:00:00Z")
    assert ledger.check()
    with pytest.raises(SystemExit, match="already ingested"):
        ledger.ingest(text)
    assert ledger.ingest(text.replace("9.4", "9.5")) == 0
    assert len(ledger.rows(ledger.CAMP)) == 1, "a second file must not repeat the campaign"
    with pytest.raises(SystemExit, match="nothing to ingest"):
        ledger.ingest(CELL)


def test_long_rows_need_a_manifest_row_and_hardware_proof(ledger):
    options = ("--channel", "rolling", "--mode", "S1")
    good = LONG + "M001,gbps,9.4,Gbit/s,PASS,ehash,\nM001,gbps,9.3,Gbit/s,PASS,ehash,\n"
    assert ledger.ingest(good, *options, option="--long") == 0
    rows = ledger.rows(ledger.RUNS)
    assert [row["run_id"] for row in rows] == ["c1-M001-gbps-1", "c1-M001-gbps-2"]
    assert {(row["mode"], row["channel"], row["test_id"]) for row in rows} == {("S1", "rolling", "M001")}
    assert ledger.check()
    for line, message in (("X999,gbps,1,,PASS,ehash,", "manifest_row"), ("M001,gbps,1,,GREAT,ehash,", "verdict"),
                          ("M001,gbps,1,,PASS,magic,", "proof_kind"), ("M001,gbps,1,,PASS,,", "no HW proof_kind")):
        with pytest.raises(SystemExit, match=message):
            ledger.ingest(LONG + line + "\n", *options, option="--long")
    assert len(ledger.rows(ledger.RUNS)) == 2, "a refused file must not change the ledger"


def test_command_line_refuses_incomplete_or_outside_input(ledger, capsys, monkeypatch, tmp_path):
    with pytest.raises(SystemExit):
        ledger.ingest(LONG, option="--long")
    assert "--long requires --channel and --mode" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        ledger.ingest(CELL, "--manifest-row", "X999")
    assert "not in the manifest" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        ledger.ingest(CELL, "--campaign", "")
    assert "--campaign is required" in capsys.readouterr().err
    outside = tmp_path / "outside.csv"
    outside.write_text(CELL)
    (ledger.root / "notes.txt").write_text(CELL)
    for path in (str(outside), "../outside.csv", "missing.csv", "notes.txt"):
        monkeypatch.setattr(sys, "argv", ["perf-ingest.py", "--csv", path])
        with pytest.raises(SystemExit):
            ledger.main()
        assert "result file:" in capsys.readouterr().err
    monkeypatch.setattr(sys, "argv", ["perf-ingest.py"])
    with pytest.raises(SystemExit):
        ledger.main()
    assert "exactly one of --csv or --long" in capsys.readouterr().err


def test_check_reports_every_invalid_field(ledger, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["perf-ingest.py", "--check"])
    assert ledger.main() == 0
    with open(ledger.RUNS, "a", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=ledger.header(ledger.RUNS), lineterminator="\n")
        writer.writerow({"verdict": "GREAT", "channel": "beta", "mode": "S9", "proof_kind": "magic",
                         "manifest_row": "X999"})
        writer.writerow({"verdict": "PASS", "mode": "S1", "manifest_row": "M001"})
        stream.write("short,row\n")
    assert ledger.main() == 1
    errors = capsys.readouterr().err
    for text in ("verdict='GREAT'", "channel='beta'", "mode='S9'", "proof_kind='magic'",
                 "'X999' not in manifest", "S1 PASS without HW proof_kind", "2 fields, expected"):
        assert text in errors
    monkeypatch.setattr(ledger, "MANIFEST", "/nonexistent")
    assert ledger.manifest_rows() == set()
