#!/usr/bin/env python3
"""Render SonarQube project badges as text for Discord embeds.

Values from the public measures API use bold labels and inline code so
Discord can wrap them without sizing the embed to an image. Scan cards use
one snapshot for the metrics and verdict. API failures warn without blocking
the notification.

Usage: ci-sonar-badges.py release|scan
       ci-sonar-badges.py scan-snapshot OUT.json
"""

import json
import os
from pathlib import Path
import sys
import urllib.parse
import urllib.request

PROJECT = os.environ.get("SONAR_PROJECT_KEY") or "mihakralj_vyos-ls1046a-build"
BASE = "https://sonarqube.us"
METRICS = (
    "alert_status", "coverage", "duplicated_lines_density", "ncloc",
    "reliability_rating", "security_rating", "sqale_rating",
    "reliability_issues", "security_issues", "sqale_index",
    "bugs", "vulnerabilities", "security_hotspots", "violations",
)
# Shape-coded icons stay readable without colour vision.
GATES = {"OK": "✅ `Passed`", "WARN": "❓ `Warning`", "ERROR": "❌ `Failed`"}
RATINGS = {1: "✅ `A`", 2: "❓ `B`", 3: "❓ `C`", 4: "❌ `D`", 5: "❌ `E`"}


def fetch_measures(opener=None, timeout=15):
    query = urllib.parse.urlencode({"component": PROJECT, "metricKeys": ",".join(METRICS)})
    request = urllib.request.Request(
        f"{BASE}/api/measures/component?{query}",
        headers={"User-Agent": "vyos-ls1046a-ci-notify"},
    )
    with (opener or urllib.request.build_opener()).open(request, timeout=timeout) as response:
        data = json.load(response)
    return {
        m["metric"]: str(m["value"])
        for m in (data.get("component") or {}).get("measures") or []
        if m.get("metric") and m.get("value") is not None
    }


def gate(measures):
    return GATES.get(measures.get("alert_status", ""), "⚪ `N/A`")


def rating(measures, key):
    try:
        return RATINGS.get(round(float(measures[key])), "⚪ `N/A`")
    except (KeyError, ValueError):
        return "⚪ `N/A`"


def issues(measures, key, legacy):
    """Issue total from the MQR JSON measure, else the legacy count."""
    try:
        return str(json.loads(measures[key])["total"])
    except (KeyError, ValueError, TypeError):
        return measures.get(legacy, "N/A")


def debt(measures):
    """Format sqale_index minutes the way Sonar does (8-hour days)."""
    try:
        minutes = int(float(measures["sqale_index"]))
    except (KeyError, ValueError):
        return "N/A"
    if minutes >= 480:
        return f"{minutes // 480}d"
    if minutes >= 60:
        return f"{minutes // 60}h" + (f" {minutes % 60}m" if minutes % 60 else "")
    return f"{minutes}m"


def percent(measures, key):
    return f"{measures[key]}%" if key in measures else "N/A"


def loc(measures):
    try:
        lines = int(measures["ncloc"])
    except (KeyError, ValueError):
        return "N/A"
    return f"{lines / 1000:.1f}k" if lines >= 1000 else str(lines)


def release_badges(measures):
    if not measures:
        return ""
    return (
        f"**Gate** {gate(measures)} · **Reliability** {rating(measures, 'reliability_rating')}"
        f" · **Security** {rating(measures, 'security_rating')}"
        f" · **Maintainability** {rating(measures, 'sqale_rating')}"
    )


def scan_badges(measures):
    if not measures:
        return ""
    return (
        f"{release_badges(measures)}\n"
        f"**Coverage** `{percent(measures, 'coverage')}`"
        f" · **Duplication** `{percent(measures, 'duplicated_lines_density')}`"
        f" · **LOC** `{loc(measures)}`\n"
        f"**Reliability issues** `{issues(measures, 'reliability_issues', 'bugs')}`"
        f" · **Security issues** `{issues(measures, 'security_issues', 'vulnerabilities')}`"
        f" · **Tech debt** `{debt(measures)}`"
        f" · **Hotspots** `{measures.get('security_hotspots', 'N/A')}`"
    )


def main(argv):
    if len(argv) == 3 and argv[1] == "scan-snapshot":
        try:
            measures = fetch_measures()
            if not measures:
                raise ValueError("the measures response was empty")
            Path(argv[2]).write_text(json.dumps(measures), encoding="utf-8")
        except (OSError, ValueError) as error:
            print(f"::warning::Sonar snapshot unavailable: {error}", file=sys.stderr)
            return 0
        return 0
    render = {"release": release_badges, "scan": scan_badges}.get(argv[1] if len(argv) == 2 else "")
    if render is None:
        print(__doc__.split("Usage: ", 1)[1].strip(), file=sys.stderr)
        return 2
    try:
        measures = fetch_measures()
    except (OSError, ValueError) as error:
        print(f"::warning::Sonar badges unavailable: {error}", file=sys.stderr)
        return 0
    print(render(measures))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
