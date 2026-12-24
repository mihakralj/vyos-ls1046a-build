"""Exercise the paired publisher without GitHub writes."""

import base64
import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("publisher", ROOT / "bin/ci-publish-release-pair.py")
assert SPEC is not None and SPEC.loader is not None
publisher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publisher)
REPO = "example/repo"
STAMP = "2026.12.21-0457"
TAG = f"{STAMP}-frontier"
COMMIT = "a" * 40


@pytest.fixture
def release_service(tmp_path, monkeypatch):
    assets = {}
    feeds = {}
    for name, (branch, channel) in publisher.FEEDS.items():
        old = json.dumps([{"version": f"2026.12.20-0100-{channel}"}]).encode()
        feeds[name] = {"content": base64.b64encode(old).decode(), "sha": branch}
        assets[name] = json.dumps([{"version": f"{STAMP}-{channel}"}])
        assets[f"vyos-{STAMP}-{channel}-arm64.iso"] = channel
    (tmp_path / "assets").mkdir()
    for name, contents in assets.items():
        (tmp_path / ("assets" if name.endswith(".iso") else "") / name).write_text(contents)
    (tmp_path / "promotion-plan.json").write_text(json.dumps({
        "release_id": STAMP, "release_tag": TAG, "repository": REPO, "publish": False,
        "assets": list(assets),
    }))
    changes = []
    release = {"id": 123, "tag_name": TAG, "draft": True, "assets": []}
    state = {"legacy": "disabled_manually", "refs": [], "releases": [], "bad_asset": False, "fail_mirror": False,
             "list_lag": 0}

    def command(*args, payload=None):
        if args[:2] == ("gh", "api"):
            endpoint = args[2].removeprefix(f"repos/{REPO}/")
            if endpoint == "releases?per_page=100":
                if state["releases"] and state["list_lag"]:
                    state["list_lag"] -= 1
                    return json.dumps([[]])
                return json.dumps([state["releases"]])
            if endpoint == "actions/workflows/self-hosted-build.yml":
                return json.dumps({"state": state["legacy"]})
            if endpoint.startswith("actions/workflows/self-hosted-build.yml/runs?"):
                return '{"total_count": 0}'
            if endpoint.startswith("git/matching-refs/tags/"):
                return json.dumps(state["refs"])
            if endpoint == "git/refs":
                assert payload == {"ref": f"refs/tags/{TAG}", "sha": COMMIT}
                changes.append("tag")
                state["refs"].append(payload)
                return "{}"
            if endpoint == f"commits/{TAG}":
                return json.dumps({"sha": COMMIT})
            if endpoint in {"releases/123", "releases/latest"}:
                if endpoint.endswith("latest"):
                    assert not release["draft"]
                return json.dumps(release)
            if endpoint.startswith("contents/"):
                name = endpoint.removeprefix("contents/").split("?")[0]
                if payload is not None:
                    if name == "version-trixie.json" and state["fail_mirror"]:
                        raise RuntimeError("mirror unavailable")
                    assert payload["sha"] == feeds[name]["sha"]
                    changes.append(name)
                    feeds[name]["content"] = payload["content"]
                return json.dumps(feeds[name])
        if args[:2] == ("gh", "release"):
            changes.append(args[2])
            if args[2] == "create":
                assert "--draft" in args
                state["releases"].append(release)
            elif args[2] == "upload":
                assert release["draft"] and "--clobber" not in args
                for path in map(Path, args[6:]):
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                    release["assets"].append({
                        "name": path.name, "state": "uploaded",
                        "digest": "sha256:" + ("0" * 64 if state["bad_asset"] else digest),
                    })
            elif args[2] == "edit":
                assert args[-2:] == ("--draft=false", "--latest")
                assert len(release["assets"]) == len(assets)
                release["draft"] = False
            return ""
        if args[0] == "curl":
            assert not release["draft"]
            return assets[args[-1].split("/")[-1]]
        raise AssertionError(args)

    monkeypatch.setattr(publisher, "command", command)
    return tmp_path, state, changes


def test_publisher_verifies_draft_before_publishing_and_retries_without_writes(release_service):
    bundle, _, changes = release_service
    assert publisher.publish(REPO, COMMIT, bundle) is True
    assert changes == ["tag", "create", "upload", "edit", "version.json", "version-trixie.json"]
    changes.clear()
    assert publisher.publish(REPO, COMMIT, bundle) is False
    assert changes == []


def test_publisher_waits_for_new_draft_to_appear_in_release_list(release_service, monkeypatch):
    bundle, state, changes = release_service
    monkeypatch.setattr(publisher, "DRAFT_LOOKUP_DELAY", 0)
    state["list_lag"] = 2
    assert publisher.publish(REPO, COMMIT, bundle) is True
    assert changes == ["tag", "create", "upload", "edit", "version.json", "version-trixie.json"]


def test_publisher_leaves_bad_upload_in_draft(release_service):
    bundle, state, changes = release_service
    state["bad_asset"] = True
    with pytest.raises(RuntimeError, match="asset digest"):
        publisher.publish(REPO, COMMIT, bundle)
    assert changes == ["tag", "create", "upload"]
    assert state["releases"][0]["draft"]


def test_publisher_retry_resumes_only_missing_mirror(release_service):
    bundle, state, changes = release_service
    state["fail_mirror"] = True
    with pytest.raises(RuntimeError, match="mirror unavailable"):
        publisher.publish(REPO, COMMIT, bundle)
    assert changes == ["tag", "create", "upload", "edit", "version.json"]
    changes.clear()
    state["fail_mirror"] = False
    assert publisher.publish(REPO, COMMIT, bundle) is False
    assert changes == ["version-trixie.json"]


@pytest.mark.parametrize("blocker", ["legacy", "stale"])
def test_publisher_blocks_unsafe_cutover_before_writes(release_service, blocker):
    bundle, state, changes = release_service
    if blocker == "legacy":
        state["legacy"] = "active"
    else:
        state["releases"].append({"tag_name": "2026.12.21-0458-trixie", "draft": False})
    with pytest.raises(RuntimeError, match="disable the legacy|stamp is stale"):
        publisher.publish(REPO, COMMIT, bundle)
    assert not changes


def test_legacy_publisher_does_not_delete_releases_and_their_source_assets():
    workflow = (ROOT / ".github/workflows/auto-build.yml").read_text(encoding="utf-8")
    assert "delete-older-releases@" not in workflow


def test_publisher_cli_requires_main_push_and_records_success(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    calls = []
    monkeypatch.setattr(publisher, "publish", lambda *args: calls.append(args) or True)
    monkeypatch.setattr(
        sys,
        "argv",
        ["ci-publish-release-pair.py", str(bundle)],
    )
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_SHA", COMMIT)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert publisher.main() == 0
    assert calls == [(REPO, COMMIT, bundle)]
    assert output.read_text(encoding="utf-8") == "published=true\n"


@pytest.mark.parametrize(
    ("event", "ref"),
    [
        ("workflow_dispatch", "refs/heads/main"),
        ("push", "refs/heads/rolling"),
    ],
)
def test_publisher_cli_refuses_non_main_push_before_publishing(
    tmp_path, monkeypatch, event, ref
):
    monkeypatch.setattr(sys, "argv", ["ci-publish-release-pair.py", str(tmp_path)])
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_SHA", COMMIT)
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_REF", ref)

    with pytest.raises(SystemExit):
        publisher.main()


def test_publisher_cli_reports_publish_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["ci-publish-release-pair.py", str(tmp_path)])
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_SHA", COMMIT)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setattr(
        publisher,
        "publish",
        lambda *_: (_ for _ in ()).throw(RuntimeError("release API unavailable")),
    )

    assert publisher.main() == 1
    assert "release API unavailable" in capsys.readouterr().err


def test_publisher_command_reports_github_failure(monkeypatch):
    monkeypatch.setattr(
        publisher.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=["gh"], returncode=1, stdout="", stderr="API unavailable",
        ),
    )
    with pytest.raises(RuntimeError, match="API unavailable"):
        publisher.command("gh", "api")


def test_asset_verification_rejects_duplicate_unexpected_and_unverified_assets():
    expected = {"iso": "sha256:" + "a" * 64}
    assert publisher.verify_assets(
        {"assets": [{"name": "iso", "state": "uploaded", "digest": expected["iso"]}]},
        expected,
    ) == {"iso"}
    for assets, message in (
        (
            [
                {"name": "iso", "state": "uploaded", "digest": expected["iso"]},
                {"name": "iso", "state": "uploaded", "digest": expected["iso"]},
            ],
            "unexpected or duplicate",
        ),
        (
            [{"name": "other", "state": "uploaded", "digest": "sha256:" + "b" * 64}],
            "unexpected or duplicate",
        ),
        ([{"name": "iso", "state": "new", "digest": expected["iso"]}], "digest or state mismatch"),
    ):
        with pytest.raises(RuntimeError, match=message):
            publisher.verify_assets({"assets": assets}, expected)


def test_feed_mirroring_is_idempotent_and_refuses_unrecognized_versions(tmp_path):
    new_feed = tmp_path / "version.json"
    new_feed.write_text(json.dumps([{"version": f"{STAMP}-rolling"}]), encoding="utf-8")
    current = {
        "content": base64.b64encode(new_feed.read_bytes()).decode(),
        "sha": "previous-sha",
    }
    assert publisher.mirror_payload(
        lambda _: current, "version.json", "main", "rolling", new_feed
    ) is None

    for version in ("not-a-frontier-version", "2026.12.22-0000-rolling"):
        older = tmp_path / "older.json"
        older.write_text(json.dumps([{"version": version}]), encoding="utf-8")
        previous = {
            "content": base64.b64encode(older.read_bytes()).decode(),
            "sha": "previous-sha",
        }
        with pytest.raises(RuntimeError, match="refusing to overwrite"):
            publisher.mirror_payload(
                lambda _, previous=previous: previous,
                "version.json",
                "main",
                "rolling",
                new_feed,
            )


def test_publisher_rejects_bundle_identity_and_missing_feed_before_api_calls(release_service):
    bundle, _, changes = release_service
    plan_path = bundle / "promotion-plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["repository"] = "other/repo"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    with pytest.raises(RuntimeError, match="does not identify this repository"):
        publisher.publish(REPO, COMMIT, bundle)
    assert changes == []

    plan["repository"] = REPO
    plan["assets"].remove("version-trixie.json")
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    with pytest.raises(RuntimeError, match="missing a channel feed"):
        publisher.publish(REPO, COMMIT, bundle)
    assert changes == []

    plan["assets"] = ["version.json", "version-trixie.json", "version.json"]
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    with pytest.raises(RuntimeError, match="invalid or duplicate asset name"):
        publisher.publish(REPO, COMMIT, bundle)
    assert changes == []
