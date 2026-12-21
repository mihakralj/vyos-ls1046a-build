"""Download one exact GitHub Actions artifact by immutable artifact ID."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


MAX_ARTIFACT_FILES = 10000
MAX_ARTIFACT_BYTES = 2_500_000_000


class _ArtifactRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        parsed = urlsplit(new_url)
        host = parsed.hostname or ""
        if parsed.scheme != "https" or not (
            host == "github.com"
            or host.endswith(".actions.githubusercontent.com")
            or host.endswith(".blob.core.windows.net")
        ):
            raise URLError("GitHub artifact download redirected to an untrusted host")
        return Request(new_url, headers={"Accept": "application/zip"}, method="GET")


def _token() -> str:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        return token
    result = subprocess.run(
        ["gh", "auth", "token"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode or not result.stdout.strip():
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"GitHub CLI authentication token unavailable: {detail or result.returncode}")
    return result.stdout.strip()


def _extract_safely(archive_path: Path, destination: Path) -> None:
    root = destination.resolve()
    try:
        with zipfile.ZipFile(archive_path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ARTIFACT_FILES:
                raise RuntimeError("artifact contains too many files")
            if sum(entry.file_size for entry in entries) > MAX_ARTIFACT_BYTES:
                raise RuntimeError("artifact expands beyond the 2.5 GB safety limit")
            for entry in entries:
                member = PurePosixPath(entry.filename)
                if member.is_absolute() or not member.parts or ".." in member.parts:
                    raise RuntimeError(f"artifact contains an unsafe path: {entry.filename!r}")
                if entry.is_dir():
                    (destination / Path(*member.parts)).mkdir(parents=True, exist_ok=True)
                    continue
                mode = entry.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise RuntimeError(f"artifact contains a symbolic link: {entry.filename!r}")
                target = destination / Path(*member.parts)
                if not target.resolve().is_relative_to(root):
                    raise RuntimeError(f"artifact path escapes destination: {entry.filename!r}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
    except zipfile.BadZipFile as exc:
        raise RuntimeError(f"GitHub returned an invalid artifact ZIP: {exc}") from exc


def download_artifact(repo: str, artifact_id: str, destination: Path) -> None:
    if destination.exists():
        raise RuntimeError(f"artifact destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir()
    api_url = (
        f"https://api.github.com/repos/{repo}/actions/artifacts/{artifact_id}/zip"
    )
    request = Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {_token()}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "vyos-frontier-release-check",
        },
    )
    archive_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="github-artifact-",
            suffix=".zip",
            dir=destination.parent,
            delete=False,
        ) as archive:
            archive_path = Path(archive.name)
            try:
                with build_opener(_ArtifactRedirectHandler()).open(request, timeout=60) as response:
                    shutil.copyfileobj(response, archive)
            except HTTPError as exc:
                raise RuntimeError(
                    f"GitHub artifact {artifact_id} download failed with HTTP {exc.code}"
                ) from exc
            except URLError as exc:
                raise RuntimeError(f"GitHub artifact {artifact_id} download failed: {exc.reason}") from exc
        _extract_safely(archive_path, destination)
    except OSError as exc:
        raise RuntimeError(f"cannot download or extract artifact {artifact_id}: {exc}") from exc
    finally:
        if archive_path is not None:
            archive_path.unlink(missing_ok=True)
