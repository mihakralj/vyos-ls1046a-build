#!/usr/bin/env python3
"""Render SonarQube project badges as text for Discord embeds.

Sonar's badge endpoint serves SVG, which Discord embeds do not render, and an
embed carries a single image. The same values come from the public measures
API and render as one text line per card. Any API failure prints nothing so a
notification is never blocked by Sonar.

Release cards use Sonar's own grades converted to PNG. Scan cards render
numeric badges from the same measures response as the text, so an analysis
published while the notification is being prepared cannot split the results.

Usage: ci-sonar-badges.py release|scan
       ci-sonar-badges.py grid release|scan OUT.png
       ci-sonar-badges.py scan-snapshot OUT.json OUT.png
"""

import json
import os
from pathlib import Path
import sys
import urllib.parse
import urllib.request

PROJECT = os.environ.get("SONAR_PROJECT_KEY") or "mihakralj_vyos-ls1046a-build"
BASE = "https://sonarqube.us"
DASHBOARD = f"{BASE}/dashboard?id={PROJECT}"
METRICS = (
    "alert_status", "coverage", "duplicated_lines_density", "ncloc",
    "reliability_rating", "security_rating", "sqale_rating",
    "reliability_issues", "security_issues", "sqale_index",
    "bugs", "vulnerabilities", "security_hotspots", "violations",
)
GATES = {"OK": "🟢 Passed", "WARN": "🟡 Warning", "ERROR": "🔴 Failed"}
RELEASE_METRICS = ("alert_status", "reliability_rating", "security_rating", "sqale_rating")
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


def save_grid(badges, columns, path):
    from PIL import Image

    size, offsets = grid_layout([badge.size for badge in badges], columns)
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    for badge, offset in zip(badges, offsets):
        canvas.paste(badge, offset, badge)
    canvas.save(path, "PNG")


def scan_grid_labels(measures):
    return (
        ("Coverage", percent(measures, "coverage")),
        ("Duplication", percent(measures, "duplicated_lines_density")),
        ("LOC", loc(measures)),
        ("Reliability issues", issues(measures, "reliability_issues", "bugs")),
        ("Security issues", issues(measures, "security_issues", "vulnerabilities")),
        ("Tech debt", debt(measures)),
    )


def write_scan_grid(measures, path):
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.load_default()
    badges = []
    for label, value in scan_grid_labels(measures):
        label_width = round(font.getlength(label)) + 12
        width = label_width + round(font.getlength(value)) + 12
        badge = Image.new("RGBA", (width, 20), "#555555")
        draw = ImageDraw.Draw(badge)
        draw.rectangle((label_width, 0, width - 1, 19), fill="#085d95")
        draw.text((6, 10), label, font=font, anchor="lm", fill="white")
        draw.text((label_width + 6, 10), value, font=font, anchor="lm", fill="white")
        badges.append(badge)
    save_grid(badges, 3, path)


def write_grid(card, path, opener=None, timeout=15):
    if card == "scan":
        write_scan_grid(fetch_measures(opener, timeout), path)
        return
    import io

    import cairosvg
    from PIL import Image

    opener = opener or urllib.request.build_opener()
    badges = []
    for metric in RELEASE_METRICS:
        query = urllib.parse.urlencode({"project": PROJECT, "metric": metric})
        request = urllib.request.Request(
            f"{BASE}/api/project_badges/measure?{query}",
            headers={"User-Agent": "vyos-ls1046a-ci-notify"},
        )
        with opener.open(request, timeout=timeout) as response:
            png = cairosvg.svg2png(bytestring=response.read())
        badges.append(Image.open(io.BytesIO(png)).convert("RGBA"))
    save_grid(badges, 2, path)


def main(argv):
    if len(argv) == 4 and argv[1] == "scan-snapshot":
        try:
            measures = fetch_measures()
            if not measures:
                raise ValueError("the measures response was empty")
            Path(argv[2]).write_text(json.dumps(measures), encoding="utf-8")
        except (OSError, ValueError) as error:
            print(f"::warning::Sonar snapshot unavailable: {error}", file=sys.stderr)
            return 0
        try:
            write_scan_grid(measures, Path(argv[3]))
        except (ImportError, OSError, ValueError) as error:
            print(f"::warning::Sonar badge grid unavailable: {error}", file=sys.stderr)
        return 0
    if len(argv) == 4 and argv[1] == "grid" and argv[2] in ("release", "scan"):
        try:
            write_grid(argv[2], argv[3])
        except Exception as error:  # best effort: the card posts without the image
            print(f"::warning::Sonar badge grid unavailable: {error}", file=sys.stderr)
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
