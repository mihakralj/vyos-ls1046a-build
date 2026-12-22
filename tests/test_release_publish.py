"""Exercise the paired publisher without GitHub writes."""

import base64
import hashlib
import importlib.util
import json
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
    state = {"legacy": "disabled_manually", "refs": [], "releases": [], "bad_asset": False, "fail_mirror": False}

    def command(*args, payload=None):
        if args[:2] == ("gh", "api"):
            endpoint = args[2].removeprefix(f"repos/{REPO}/")
            if endpoint == "releases?per_page=100":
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
