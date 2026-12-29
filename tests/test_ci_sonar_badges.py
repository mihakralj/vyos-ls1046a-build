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
        "**Gate** ❌ `Failed` · **Reliability** ✅ `A` · **Security** ❓ `C` · **Maintainability** ❓ `B`"
    )
    assert BADGES.scan_badges(measures) == (
        BADGES.release_badges(measures) + "\n"
        "**Coverage** `7.9%` · **Duplication** `0.6%` · **LOC** `85.2k`\n"
        "**Reliability issues** `0` · **Security issues** `4` · **Tech debt** `1d` · **Hotspots** `2`"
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


def test_scan_snapshot_writes_only_measures(monkeypatch, tmp_path):
    snapshot = tmp_path / "measures.json"
    measures = BADGES.fetch_measures(Opener(API_BODY))
    monkeypatch.setattr(BADGES, "fetch_measures", lambda: measures)

    assert BADGES.main(["ci-sonar-badges.py", "scan-snapshot", str(snapshot)]) == 0
    assert json.loads(snapshot.read_text(encoding="utf-8")) == measures
    assert list(tmp_path.iterdir()) == [snapshot]
