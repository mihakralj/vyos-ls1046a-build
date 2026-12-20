#!/usr/bin/env python3
"""Render SonarQube project badges as text for Discord embeds.

Sonar's badge endpoint serves SVG, which Discord embeds do not render, and an
embed carries a single image. The same values come from the public measures
API and render as one text line per card. Any API failure prints nothing so a
notification is never blocked by Sonar.

Cards also carry Sonar's own badges, converted to PNG at native size and laid
out as a grid in the embed's single image slot: numeric measures on the scan
card (3x2), grades on the release card (2x2). Grid mode needs cairosvg and
Pillow and writes nothing on failure.

Usage: ci-sonar-badges.py release|scan | ci-sonar-badges.py grid release|scan OUT.png
"""

import json
import sys
import urllib.parse
import urllib.request

PROJECT = "mihakralj_vyos-ls1046a-build"
BASE = "https://sonarqube.us"
DASHBOARD = f"{BASE}/dashboard?id={PROJECT}"
METRICS = (
    "alert_status", "coverage", "duplicated_lines_density", "ncloc",
    "reliability_rating", "security_rating", "sqale_rating",
    "reliability_issues", "security_issues", "sqale_index",
    "bugs", "vulnerabilities", "security_hotspots",
)
GATES = {"OK": "🟢 Passed", "WARN": "🟡 Warning", "ERROR": "🔴 Failed"}
# Badge API metric names; the issue badges only accept software_quality_* keys.
GRIDS = {
    "scan": ((
        "coverage", "duplicated_lines_density", "ncloc",
        "software_quality_reliability_issues", "software_quality_security_issues", "sqale_index",
    ), 3),
    "release": (("alert_status", "reliability_rating", "security_rating", "sqale_rating"), 2),
}
GRID_GAP = (8, 6)
RATINGS = {1: "🟢 A", 2: "🟡 B", 3: "🟠 C", 4: "🔴 D", 5: "🔴 E"}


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
    return GATES.get(measures.get("alert_status", ""), "⚪ N/A")


def rating(measures, key):
    try:
        return RATINGS.get(round(float(measures[key])), "⚪ N/A")
    except (KeyError, ValueError):
        return "⚪ N/A"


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
        f"Gate {gate(measures)} · Reliability {rating(measures, 'reliability_rating')}"
        f" · Security {rating(measures, 'security_rating')}"
        f" · Maintainability {rating(measures, 'sqale_rating')}"
    )


def scan_badges(measures):
    if not measures:
        return ""
    return (
        f"Gate {gate(measures)}"
        f" · Reliability {rating(measures, 'reliability_rating')}"
        f" (`{issues(measures, 'reliability_issues', 'bugs')}` issues)"
        f" · Security {rating(measures, 'security_rating')}"
        f" (`{issues(measures, 'security_issues', 'vulnerabilities')}` issues)"
        f" · Maintainability {rating(measures, 'sqale_rating')} (`{debt(measures)}` debt)\n"
        f"Coverage `{percent(measures, 'coverage')}`"
        f" · Duplication `{percent(measures, 'duplicated_lines_density')}`"
        f" · `{loc(measures)}` LOC"
        f" · `{measures.get('security_hotspots', 'N/A')}` hotspots"
    )


def grid_layout(sizes, columns, gap=GRID_GAP):
    """Canvas size and top-left offsets for badges in left-aligned columns."""
    rows = [sizes[i:i + columns] for i in range(0, len(sizes), columns)]
    widths = [max(row[c][0] for row in rows if c < len(row)) for c in range(columns)]
    height = max(h for _, h in sizes)
    offsets = [
        (sum(widths[:index % columns]) + gap[0] * (index % columns), (index // columns) * (height + gap[1]))
        for index in range(len(sizes))
    ]
    return (sum(widths) + gap[0] * (columns - 1), len(rows) * height + gap[1] * (len(rows) - 1)), offsets


def write_grid(card, path, opener=None, timeout=15):
    import io

    import cairosvg
    from PIL import Image

    metrics, columns = GRIDS[card]
    opener = opener or urllib.request.build_opener()
    badges = []
    for metric in metrics:
        query = urllib.parse.urlencode({"project": PROJECT, "metric": metric})
        request = urllib.request.Request(
            f"{BASE}/api/project_badges/measure?{query}",
            headers={"User-Agent": "vyos-ls1046a-ci-notify"},
        )
        with opener.open(request, timeout=timeout) as response:
            png = cairosvg.svg2png(bytestring=response.read())
        badges.append(Image.open(io.BytesIO(png)).convert("RGBA"))
    size, offsets = grid_layout([badge.size for badge in badges], columns)
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    for badge, offset in zip(badges, offsets):
        canvas.paste(badge, offset, badge)
    canvas.save(path, "PNG")


def main(argv):
    if len(argv) == 4 and argv[1] == "grid" and argv[2] in GRIDS:
        try:
            write_grid(argv[2], argv[3])
        except Exception as error:  # best effort: the card posts without the image
            print(f"::warning::Sonar badge grid unavailable: {error}", file=sys.stderr)
        return 0
    render = {"release": release_badges, "scan": scan_badges}.get(argv[1] if len(argv) == 2 else "")
    if render is None:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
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
