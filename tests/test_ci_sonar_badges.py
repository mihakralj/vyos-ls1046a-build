import importlib.util
import io
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
PATH = Path(__file__).resolve().parents[1] / "bin/ci-sonar-badges.py"
SPEC = importlib.util.spec_from_file_location("ci_sonar_badges", PATH)
BADGES = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BADGES)

API_BODY = {"component": {"measures": [
    {"metric": "alert_status", "value": "ERROR"},
    {"metric": "coverage", "value": "7.9"},
    {"metric": "duplicated_lines_density", "value": "0.6"},
    {"metric": "ncloc", "value": "85189"},
    {"metric": "reliability_rating", "value": "1.0"},
    {"metric": "security_rating", "value": "3.0"},
    {"metric": "sqale_rating", "value": "2.0"},
    {"metric": "reliability_issues", "value": '{"total":0,"HIGH":0}'},
    {"metric": "security_issues", "value": '{"total":4,"HIGH":1}'},
    {"metric": "sqale_index", "value": "545"},
    {"metric": "security_hotspots", "value": "2"},
    {"metric": "new_coverage"},
]}}


class Opener:
    def __init__(self, body=None, error=None):
        self.body, self.error = body, error

    def open(self, request, timeout):
        assert "mihakralj_vyos-ls1046a-build" in request.full_url
        if self.error:
            raise self.error
        return io.BytesIO(json.dumps(self.body).encode())


def test_badges_render_every_sonar_metric():
    measures = BADGES.fetch_measures(Opener(API_BODY))
    assert "new_coverage" not in measures
    assert BADGES.release_badges(measures) == (
        "Gate 🔴 Failed · Reliability 🟢 A · Security 🟠 C · Maintainability 🟡 B"
    )
    assert BADGES.scan_badges(measures) == (
        "Gate 🔴 Failed · Reliability 🟢 A (`0` issues) · Security 🟠 C (`4` issues)"
        " · Maintainability 🟡 B (`1d` debt)\n"
        "Coverage `7.9%` · Duplication `0.6%` · `85.2k` LOC · `2` hotspots"
    )


@pytest.mark.parametrize(("minutes", "text"), [("0", "0m"), ("59", "59m"), ("60", "1h"), ("135", "2h 15m")])
def test_debt_uses_sonar_eight_hour_days(minutes, text):
    assert BADGES.debt({"sqale_index": minutes}) == text


def test_issue_count_falls_back_to_legacy_metric():
    assert BADGES.issues({"bugs": "3"}, "reliability_issues", "bugs") == "3"
    assert BADGES.issues({}, "reliability_issues", "bugs") == "N/A"


def test_unavailable_sonar_prints_nothing(monkeypatch, capsys):
    monkeypatch.setattr(BADGES, "fetch_measures", lambda: (_ for _ in ()).throw(OSError("down")))
    assert BADGES.main(["ci-sonar-badges.py", "release"]) == 0
    assert capsys.readouterr().out == ""
    assert BADGES.release_badges({}) == ""


def test_grid_aligns_two_rows_of_three_columns():
    sizes = [(100, 20), (150, 20), (120, 20), (130, 20), (90, 20), (110, 20)]
    size, offsets = BADGES.grid_layout(sizes, 3)
    assert size == (130 + 150 + 120 + 2 * 8, 2 * 20 + 6)
    assert offsets == [(0, 0), (138, 0), (296, 0), (0, 26), (138, 26), (296, 26)]


def test_grid_failure_writes_nothing(monkeypatch, tmp_path, capsys):
    out = tmp_path / "badges.png"
    monkeypatch.setattr(BADGES, "write_grid", lambda card, path: (_ for _ in ()).throw(OSError("down")))
    assert BADGES.main(["ci-sonar-badges.py", "grid", "release", str(out)]) == 0
    assert not out.exists()
    assert "Sonar badge grid unavailable" in capsys.readouterr().err


def test_scan_grid_and_lines_share_one_snapshot(monkeypatch, tmp_path):
    snapshot = tmp_path / "measures.json"
    image = tmp_path / "badges.png"
    measures = BADGES.fetch_measures(Opener(API_BODY))
    fetched = iter([measures])
    monkeypatch.setattr(BADGES, "fetch_measures", lambda: next(fetched))
    rendered = []
    monkeypatch.setattr(BADGES, "write_scan_grid",
                        lambda metrics, path: rendered.append((BADGES.scan_grid_labels(metrics), path)))

    assert BADGES.main(["ci-sonar-badges.py", "scan-snapshot", str(snapshot), str(image)]) == 0
    observed = json.loads(snapshot.read_text())
    assert "Security 🟠 C (`4` issues)" in BADGES.scan_badges(observed)
    labels, path = rendered[0]
    assert ("Security issues", "4") in labels
    assert path == image
