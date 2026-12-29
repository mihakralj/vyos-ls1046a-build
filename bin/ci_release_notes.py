#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the reviewed release notes and take the Discord summary from them.

release-candidates/<release_id>.md is written and reviewed before a release. It
becomes the top of the release page; its Highlights are the Discord summary.
"""
from pathlib import Path
import re
import sys

SECTIONS = ("Highlights", "What's New in This Build")
# Discord rejects a longer embed field.
MAX_HIGHLIGHTS = 1024


def section(text, title):
    found = re.search(rf"^## {re.escape(title)}[ \t]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return found[1].strip() if found else ""


def highlights(text):
    return section(text.replace("\r\n", "\n"), "Highlights")


def read_notes(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"release notes are missing: {path}")
    text = path.read_text(encoding="utf-8").strip()
    for title in SECTIONS:
        if not re.search(r"^- \S", section(text, title), re.M):
            raise RuntimeError(f"{path}: section '## {title}' needs at least one bullet")
    length = len(highlights(text))
    if length > MAX_HIGHLIGHTS:
        raise RuntimeError(f"{path}: Highlights have {length} characters, Discord allows {MAX_HIGHLIGHTS}")
    return text


if __name__ == "__main__":
    print(highlights(sys.stdin.read()))
