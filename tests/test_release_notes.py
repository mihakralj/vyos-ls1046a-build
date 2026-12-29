# SPDX-License-Identifier: GPL-2.0-or-later
"""The reviewed notes lead the release page and give Discord its summary."""
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import ci_release_notes as notes  # noqa: E402

pytestmark = pytest.mark.host
GOOD = "## Highlights\n\n- One\n- Two\n\n## What's New in This Build\n\n**Added**\n\n- Three\n"


@pytest.mark.parametrize("path", sorted((ROOT / "release-candidates").glob("*.md")), ids=lambda path: path.name)
def test_committed_notes_are_complete(path):
    notes.read_notes(path)


@pytest.mark.parametrize(("text", "message"), [
    (None, "release notes are missing"),
    ("", "Highlights"),
    (GOOD.replace("- One\n- Two\n", ""), "Highlights"),
    (GOOD.replace("- Three\n", ""), "What's New"),
    (GOOD.replace("One", "x" * 1100), "Discord allows 1024"),
])
def test_incomplete_notes_are_refused(tmp_path, text, message):
    path = tmp_path / "notes.md"
    if text is not None:
        path.write_text(text)
    with pytest.raises(RuntimeError, match=message):
        notes.read_notes(path)


def test_discord_summary_is_the_highlights_of_the_release_page():
    page = (GOOD + "\n## Images and Checksums\n\n- ISO\n").replace("\n", "\r\n")
    done = subprocess.run([sys.executable, ROOT / "bin/ci_release_notes.py"], input=page.encode(),
                          capture_output=True, check=True)
    assert done.stdout.decode() == "- One\n- Two\n"
    card = (ROOT / ".github/workflows/discord-pair.yml").read_text()
    assert "--jq .body | python3 bin/ci_release_notes.py" in card


def test_notes_are_not_taken_for_pair_records():
    # Notes sit next to the JSON records; every step must list only the records.
    jobs = yaml.safe_load((ROOT / ".github/workflows/release-candidate-shadow.yml").read_text())["jobs"]
    listings = [line for job in jobs.values() for step in job.get("steps", [])
                for line in step.get("run", "").splitlines() if "--diff-filter=A" in line]
    assert len(listings) == 3
    assert all(line.endswith("-- 'release-candidates/*.json'") for line in listings)
