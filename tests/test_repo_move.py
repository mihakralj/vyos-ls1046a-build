# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: 2026 Miha Kralj
"""Builds must keep working when the repository or its checkout moves."""

import importlib.util
from pathlib import Path
import re
import subprocess

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
FEED_PATCH = ROOT / "data/vyos-1x-077-update-check-only-newer.patch"


def test_no_workflow_requires_one_repository_name():
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        assert not re.search(r"github\.repository(_owner)?\s*[!=]=\s*'", path.read_text()), path.name


def test_sonar_project_can_be_changed_without_a_commit(monkeypatch):
    monkeypatch.setenv("SONAR_PROJECT_KEY", "new_project")
    spec = importlib.util.spec_from_file_location("badges", ROOT / "bin/ci-sonar-badges.py")
    badges = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(badges)
    assert badges.PROJECT == "new_project"
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        for line in path.read_text().splitlines():
            if "mihakralj_vyos-ls1046a-build" in line and not line.lstrip().startswith("#"):
                assert "vars.SONAR_PROJECT_KEY ||" in line, f"{path.name}: {line.strip()}"


def test_tools_do_not_need_a_fixed_checkout_path():
    found = subprocess.run(
        ["git", "grep", "-l", "/mnt/builds/vyos-ls1046a", "--", "bin", "decomp", "data", "kernel", ".github"],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    ).stdout.split()
    assert found == []


@pytest.mark.parametrize("owner", ["mihakralj", "hw-offload"])
@pytest.mark.parametrize(
    ("base", "rolling", "trixie"),
    [("https://raw.githubusercontent.com/{}/vyos-ls1046a-build/refs/heads/",
      "main/version.json", "trixie/version-trixie.json"),
     ("https://github.com/{}/vyos-ls1046a-build/releases/latest/download/",
      "version.json", "version-trixie.json")],
)
def test_update_feed_follows_the_running_channel_for_both_owners(owner, base, rolling, trixie):
    added = [line[1:] for line in FEED_PATCH.read_text().splitlines() if line.startswith("+")]
    start = next(i for i, line in enumerate(added) if line.startswith("_LS1046A_"))
    stop = next(i for i, line in enumerate(added) if line == "    return url")
    scope = {}
    exec("\n".join(added[start:stop + 1]), scope)
    feed = scope["channel_feed"]
    old, new = base.format(owner) + rolling, base.format(owner) + trixie
    assert feed(old, "trixie") == new
    assert feed(new, "rolling") == old
    assert feed(old, "rolling") == old
    assert feed(old, None) == old
    assert feed("https://example.net/feed.json", "trixie") == "https://example.net/feed.json"
