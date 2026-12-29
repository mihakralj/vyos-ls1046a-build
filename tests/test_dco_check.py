# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: 2026 Miha Kralj
"""Host-only checks for pull-request DCO validation."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "ci_check_dco", ROOT / "bin/ci-check-dco.py"
)
assert SPEC is not None and SPEC.loader is not None
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)


def commit(message, *, author=("Author", "author@example.org"),
           committer=("Integrator", "integrator@example.org"), sha="a" * 40):
    return {
        "sha": sha,
        "commit": {
            "author": {"name": author[0], "email": author[1]},
            "committer": {"name": committer[0], "email": committer[1]},
            "message": message,
        },
    }


class DcoCheckTest(unittest.TestCase):
    def test_author_and_integrator_signoffs(self):
        for signer in ("Author <author@example.org>", "Integrator <integrator@example.org>"):
            with self.subTest(signer=signer):
                item = commit(f"Change\n\nSigned-off-by: {signer}\n")
                self.assertEqual(CHECKER.check_commits([item], 1, item["sha"]), [])

    def test_signoff_name_may_contain_angle_characters(self):
        signer = "Author > alias"
        item = commit(
            f"Change\n\nSigned-off-by: {signer} <author@example.org>\n",
            author=(signer, "author@example.org"),
        )
        self.assertEqual(CHECKER.check_commits([item], 1, item["sha"]), [])

    def test_missing_wrong_and_non_trailer_signoffs_fail(self):
        for message in (
            "Change\n",
            "Change\n\nSigned-off-by: Other <other@example.org>\n",
            "Change\n\nSigned-off-by: Author <author@example.org>\n\nMore text\n",
        ):
            with self.subTest(message=message):
                item = commit(message)
                self.assertTrue(CHECKER.check_commits([item], 1, item["sha"]))

    def test_bots_do_not_receive_automatic_exemption(self):
        item = commit("Automated change\n", author=("build[bot]", "bot@example.org"))
        item["author"] = {"type": "Bot", "login": "build[bot]"}
        self.assertTrue(CHECKER.check_commits([item], 1, item["sha"]))

    def test_dependabot_signoff_needs_a_commit_github_vouches_for(self):
        def item():
            value = commit(
                # Dependabot puts a "---" block before the trailer.
                "Bump\n\n---\nupdated-dependencies:\n- dependency-name: x\n...\n\n"
                "Signed-off-by: dependabot[bot] <support@github.com>\n",
                author=("dependabot[bot]", "49699333+dependabot[bot]@users.noreply.github.com"),
                committer=("GitHub", "noreply@github.com"),
            )
            value["author"] = {"id": 49699333, "login": "dependabot[bot]", "type": "Bot"}
            value["committer"] = {"id": 19864447, "login": "web-flow", "type": "User"}
            value["commit"]["verification"] = {"verified": True, "reason": "valid"}
            return value

        self.assertEqual(CHECKER.check_commits([item()], 1, "a" * 40), [])
        for change in (
            lambda c: c["commit"]["verification"].update(verified=False),
            lambda c: c["commit"].pop("verification"),
            lambda c: c["author"].update(id=1),
            lambda c: c.update(author=None),
            lambda c: c["committer"].update(id=1),
            lambda c: c.update(committer=None),
            lambda c: c["commit"].update(message="Bump\n"),
            lambda c: c["commit"].update(message="Bump\n\nSigned-off-by: Other <support@github.com>\n"),
        ):
            forged = item()
            change(forged)
            self.assertTrue(CHECKER.check_commits([forged], 1, "a" * 40))

    def test_incomplete_or_stale_commit_list_fails(self):
        item = commit("Change\n\nSigned-off-by: Author <author@example.org>\n")
        for count, head in ((2, item["sha"]), (1, "b" * 40), (251, item["sha"])):
            with self.subTest(count=count, head=head), self.assertRaises(ValueError):
                CHECKER.check_commits([item], count, head)

    def test_malformed_commit_fails(self):
        with self.assertRaises(ValueError):
            CHECKER.check_commits([{"sha": "a" * 40}], 1, "a" * 40)

    def test_invalid_commit_identity_and_sha_fail_closed(self):
        for value in (None, {}, {"name": " ", "email": "author@example.org"}):
            with self.subTest(identity=value), self.assertRaises(ValueError):
                CHECKER.identity(value)
        item = commit("Change\n")
        for commits, count, head in (
            ([item], True, item["sha"]),
            ([item], 1, "invalid"),
            ([{"sha": "invalid", "commit": {}}], 1, "invalid"),
            ([{"sha": "a" * 40, "commit": {"message": "Change"}}], 1, "a" * 40),
        ):
            with self.subTest(commits=commits, count=count, head=head), self.assertRaises(ValueError):
                CHECKER.check_commits(commits, count, head)

    def test_cli_fails_closed_on_truncated_api_response(self):
        item = commit("Change\n\nSigned-off-by: Author <author@example.org>\n")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gh = root / "gh"
            gh.write_text("#!/bin/sh\nprintf '%s\\n' \"$FAKE_RESPONSE\"\n", encoding="utf-8")
            gh.chmod(0o755)
            event = root / "event.json"
            event.write_text(json.dumps({
                "number": 123,
                "pull_request": {"commits": 1, "head": {"sha": item["sha"]}},
            }), encoding="utf-8")
            env = {
                **os.environ,
                "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                "GITHUB_REPOSITORY": "example/project",
                "GITHUB_EVENT_PATH": str(event),
            }
            for pages, expected in (([[item]], 0), ([[]], 1)):
                with self.subTest(pages=pages):
                    result = subprocess.run(
                        [sys.executable, str(SPEC.origin)], capture_output=True, text=True,
                        env={**env, "FAKE_RESPONSE": json.dumps(pages)}, check=False,
                    )
                    self.assertEqual(result.returncode, expected, result.stderr)

    def test_cli_reports_invalid_repository_and_pull_request_number(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            event = root / "event.json"
            for repository, number, message in (
                ("invalid", 123, "invalid GitHub repository"),
                ("example/project", 0, "invalid pull request number"),
            ):
                event.write_text(json.dumps({
                    "number": number,
                    "pull_request": {"commits": 1, "head": {"sha": "a" * 40}},
                }), encoding="utf-8")
                result = subprocess.run(
                    [sys.executable, str(SPEC.origin)],
                    capture_output=True,
                    text=True,
                    env={
                        **os.environ,
                        "GITHUB_REPOSITORY": repository,
                        "GITHUB_EVENT_PATH": str(event),
                    },
                    check=False,
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)

    def test_workflow_uses_unprivileged_pull_request_and_base_sha_checkout(self):
        wf = yaml.safe_load((ROOT / ".github/workflows/dco.yml").read_text(encoding="utf-8"))
        triggers = wf.get("on") or wf.get(True)
        self.assertIn("pull_request", triggers)
        self.assertNotIn("pull_request_target", triggers)
        self.assertEqual(wf["permissions"], {"contents": "read", "pull-requests": "read"})
        checkout = wf["jobs"]["signoff"]["steps"][0]
        self.assertTrue(checkout["uses"].startswith("actions/checkout@"))
        self.assertEqual(checkout["with"]["ref"], "${{ github.event.pull_request.base.sha }}")
        self.assertIs(checkout["with"]["persist-credentials"], False)


if __name__ == "__main__":
    unittest.main()
