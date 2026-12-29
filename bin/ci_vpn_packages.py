# SPDX-License-Identifier: GPL-2.0-or-later
"""Build or fetch the reviewed VPN packages, stage them and verify their installed state.

A package pin is either a vendor DEB (url, sha256, size) or a reproducible
source build (source). A source build compiles the pinned commit plus the
local patch series with a pinned Go toolchain; its `files` hashes are the
expected build outputs, so toolchain, module or patch drift fails the build.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NotRequired, TypedDict

REPO_ROOT = Path(__file__).resolve().parents[1]
PIN_PATH = REPO_ROOT / "data/vpn-packages.json"
UNIT_DIR = "etc/systemd/system"
VENDOR_UNIT_DIRS = ("usr/lib/systemd/system", "lib/systemd/system")
UNIT_DIRS = (UNIT_DIR, *VENDOR_UNIT_DIRS, "usr/local/lib/systemd/system", "run/systemd/system")
# Read by the patched vyos-build strip hook (data/vyos-build-018-*.patch).
STRIP_KEEP_LIST = "usr/share/vyos-frontier/strip-keep-packages"
MAINTAINER = "VyOS LS1046A Community Build <maintainers@vyos.net>"


class Artifact(TypedDict):
    url: str
    sha256: str
    size: int


class Notice(Artifact):
    path: str


class Toolchain(Artifact):
    version: str


class Source(TypedDict):
    repository: str
    commit: str
    patches: str
    go: Toolchain
    tags: list[str]
    stamps: dict[str, str]
    binaries: dict[str, str]
    install: dict[str, str]
    conffiles: list[str]
    control: dict[str, str]


class Package(TypedDict):
    version: str
    files: dict[str, str]
    units: list[str]
    url: NotRequired[str]
    sha256: NotRequired[str]
    size: NotRequired[int]
    notice: NotRequired[Notice]
    source: NotRequired[Source]


class Pins(TypedDict):
    architecture: str
    packages: dict[str, Package]


def load_pins() -> Pins:
    pins: Pins = json.loads(PIN_PATH.read_text(encoding="utf-8"))
    if pins.get("architecture") != "arm64" or set(pins.get("packages", {})) != {"tailscale", "headscale"}:
        raise ValueError(f"{PIN_PATH}: expected ARM64 pins for Tailscale and Headscale")
    for name, pin in pins["packages"].items():
        vendor = {"url", "sha256", "size"} <= pin.keys()
        if vendor == ("source" in pin):
            raise ValueError(f"{PIN_PATH}: {name} needs exactly one of a vendor DEB or a source build")
    return pins


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_artifact(path: Path, pin: Artifact) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path}: expected a regular pinned artifact")
    if path.stat().st_size != pin["size"] or sha256(path) != pin["sha256"]:
        raise ValueError(f"{path}: size or SHA-256 does not match the reviewed pin")


def deb_fields(path: Path) -> list[str]:
    return subprocess.check_output(
        ["dpkg-deb", "--show", r"--showformat=${Package}\t${Version}\t${Architecture}", "--", str(path)],
        text=True,
    ).split("\t")


def verify_fields(path: Path, actual: list[str], expected: list[str]) -> None:
    if actual != expected:
        raise ValueError(f"{path}: expected package metadata {expected}, got {actual}")


def payload_digests(path: Path) -> dict[str, str]:
    """Return the SHA-256 of every regular file a DEB installs; reject anything else."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["dpkg-deb", "-x", "--", str(path), tmp], check=True)
        root = Path(tmp)
        digests: dict[str, str] = {}
        for item in sorted(root.rglob("*")):
            rel = item.relative_to(root).as_posix()
            if item.is_symlink() or not (item.is_dir() or item.is_file()):
                raise ValueError(f"{path}: unexpected non-regular payload entry {rel}")
            if item.is_file():
                digests[rel] = sha256(item)
        return digests


def verify_source_deb(path: Path, pin: Package) -> None:
    source = pin["source"]
    digests = payload_digests(path)
    expected = set(source["binaries"]) | set(source["install"])
    if set(digests) != expected:
        raise ValueError(f"{path}: payload {sorted(digests)} differs from the source layout {sorted(expected)}")
    actual = {rel: digests[rel] for rel in pin["files"]}
    if actual != pin["files"]:
        raise ValueError(f"{path}: build output differs from the reviewed pin; "
                         f"rebuilt files: {json.dumps(actual, indent=2)}")


def vpn_debs(pkg_dir: Path, pins: Pins) -> dict[str, list[tuple[Path, list[str]]]]:
    if not pkg_dir.is_dir():
        raise ValueError(f"package directory does not exist: {pkg_dir}")
    found: dict[str, list[tuple[Path, list[str]]]] = {name: [] for name in pins["packages"]}
    for path in sorted(pkg_dir.glob("*.deb")):
        fields = deb_fields(path)
        basename_pkg = path.name.partition("_")[0]
        for name in {fields[0], basename_pkg} & found.keys():
            found[name].append((path, fields))
    return found


def verify_staged(pkg_dir: Path, pins: Pins) -> None:
    found = vpn_debs(pkg_dir, pins)
    for name, pin in pins["packages"].items():
        if len(found[name]) != 1:
            raise ValueError(f"{name}: expected one staged .deb, found {len(found[name])} in {pkg_dir}")
        path, fields = found[name][0]
        expected = [name, pin["version"], pins["architecture"]]
        verify_fields(path, fields, expected)
        if path.name != "_".join(expected) + ".deb":
            raise ValueError(f"{path}: noncanonical Debian package filename")
        if "source" in pin:
            verify_source_deb(path, pin)
        else:
            verify_artifact(path, pin)  # type: ignore[arg-type]


def fetch(cache: Path, basename: str, pin: Artifact, fields: list[str] | None = None) -> Path:
    entry = cache / pin["sha256"]
    entry.mkdir(parents=True, exist_ok=True)
    path = entry / basename
    with tempfile.TemporaryDirectory(dir=entry) as tmp:
        artifact = path
        if not (path.exists() or path.is_symlink()):
            artifact = Path(tmp) / basename
            subprocess.run(
                ["curl", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2",
                 "--fail", "--silent", "--show-error", "--location", "--retry", "3",
                 "--connect-timeout", "15", "--max-time", "300",
                 "--output", str(artifact), "--", pin["url"]],
                check=True,
            )
        verify_artifact(artifact, pin)
        if fields is not None:
            verify_fields(artifact, deb_fields(artifact), fields)
        if artifact != path:
            artifact.replace(path)
    return path


def series(source: Source) -> list[Path]:
    directory = REPO_ROOT / source["patches"]
    names = [line.strip() for line in (directory / "series").read_text(encoding="utf-8").splitlines()]
    return [directory / name for name in names if name and not name.startswith("#")]


def source_key(name: str, pin: Package, arch: str) -> str:
    """Hash every build input; the expected outputs (`files`) are not inputs."""
    digest = hashlib.sha256()
    inputs = {key: value for key, value in pin.items() if key != "files"}
    digest.update(json.dumps([name, arch, inputs], sort_keys=True).encode())
    for patch in series(pin["source"]):
        digest.update(patch.name.encode() + b"\0" + patch.read_bytes() + b"\0")
    digest.update(Path(__file__).read_bytes())
    return digest.hexdigest()


def go_toolchain(cache: Path, pin: Toolchain) -> Path:
    goroot = cache / f"go-{pin['sha256']}" / "go"
    if not (goroot / "bin/go").is_file():
        tarball = fetch(cache, Path(pin["url"]).name, pin)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            subprocess.run(["tar", "-xzf", str(tarball), "-C", tmp], check=True)
            shutil.rmtree(goroot.parent, ignore_errors=True)
            goroot.parent.mkdir(parents=True)
            Path(tmp, "go").rename(goroot)
    return goroot


def go_env(cache: Path, goroot: Path, home: Path, arch: str) -> dict[str, str]:
    return {
        "PATH": f"{goroot}/bin:/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(home),
        "GOENV": "off", "GOTOOLCHAIN": "local", "GOWORK": "off", "GOFLAGS": "-mod=readonly -modcacherw",
        "GOPATH": str(cache / "gopath"), "GOMODCACHE": str(cache / "gomod"), "GOCACHE": str(cache / "gocache"),
        "GOPROXY": "https://proxy.golang.org", "GOSUMDB": "sum.golang.org",
        "CGO_ENABLED": "0", "GOOS": "linux", "GOARCH": arch, "GOARM64": "v8.0",
    }


def build_source(cache: Path, name: str, pin: Package, arch: str) -> Path:
    """Build (or reuse) the source DEB and check its payload against the pin."""
    cache = cache.resolve()
    source = pin["source"]
    filename = f"{name}_{pin['version']}_{arch}.deb"
    entry = cache / f"source-{source_key(name, pin, arch)}"
    cached = entry / filename
    if cached.is_file() and not cached.is_symlink():
        verify_fields(cached, deb_fields(cached), [name, pin["version"], arch])
        verify_source_deb(cached, pin)
        print(f"### {name}: reusing verified source build {cached}")
        return cached

    goroot = go_toolchain(cache, source["go"])
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        work = Path(tmp)
        src, root, home = work / "src", work / "root", work / "home"
        home.mkdir()
        git = ["git", "-c", "init.defaultBranch=main", "-c", "advice.detachedHead=false", "-C", str(src)]
        src.mkdir()
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "fetch", "-q", "--depth", "1", source["repository"], source["commit"]], check=True)
        subprocess.run([*git, "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)
        head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
        if head != source["commit"]:
            raise ValueError(f"{name}: fetched {head}, expected {source['commit']}")
        for patch in series(source):
            subprocess.run([*git, "apply", "--whitespace=nowarn", str(patch)], check=True)
            print(f"### {name}: applied {patch.name}")

        env = go_env(cache, goroot, home, arch)
        version = subprocess.check_output(["go", "env", "GOVERSION"], env=env, cwd=src, text=True).strip()
        if version != source["go"]["version"]:
            raise ValueError(f"{name}: toolchain reports {version}, expected {source['go']['version']}")
        ldflags = " ".join(["-s", "-w", *(f"-X {key}={value}" for key, value in source["stamps"].items())])
        for dest, package in source["binaries"].items():
            subprocess.run(["go", "build", "-trimpath", "-buildvcs=false", "-tags", ",".join(source["tags"]),
                            "-ldflags", ldflags, "-o", str(root / dest), package],
                           env=env, cwd=src, check=True)
        for dest, rel in source["install"].items():
            (root / dest).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / rel, root / dest)

        epoch = subprocess.check_output([*git, "log", "-1", "--format=%ct"], text=True).strip()
        control = root / "DEBIAN"
        control.mkdir()
        size_kib = sum(-(-p.stat().st_size // 1024) for p in root.rglob("*") if p.is_file())
        fields = {"Package": name, "Version": pin["version"], "Architecture": arch,
                  "Maintainer": MAINTAINER, "Installed-Size": str(size_kib), **source["control"]}
        (control / "control").write_text("".join(f"{k}: {v}\n" for k, v in fields.items()), encoding="utf-8")
        if source["conffiles"]:
            (control / "conffiles").write_text("".join(f"/{c}\n" for c in source["conffiles"]), encoding="utf-8")
        for path in [root, *root.rglob("*")]:
            mode = 0o755 if path.is_dir() or path.relative_to(root).as_posix() in source["binaries"] else 0o644
            path.chmod(mode)
            os.utime(path, (int(epoch), int(epoch)))
        built = work / filename
        subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "--build", str(root), str(built)],
                       env={**os.environ, "SOURCE_DATE_EPOCH": epoch}, check=True, stdout=subprocess.DEVNULL)
        verify_fields(built, deb_fields(built), [name, pin["version"], arch])
        verify_source_deb(built, pin)
        entry.mkdir(parents=True, exist_ok=True)
        built.replace(cached)
    print(f"### {name}: built and verified {cached}")
    return cached


def stage(pkg_dir: Path, includes: Path, cache: Path, pins: Pins) -> None:
    for name, candidates in vpn_debs(pkg_dir, pins).items():
        if candidates:
            raise ValueError(f"{name}: competing staged VPN package(s): "
                             + ", ".join(str(path) for path, _ in candidates))

    for name, pin in pins["packages"].items():
        fields = [name, pin["version"], pins["architecture"]]
        filename = "_".join(fields) + ".deb"
        if "source" in pin:
            shutil.copyfile(build_source(cache, name, pin, pins["architecture"]), pkg_dir / filename)
        else:
            shutil.copyfile(fetch(cache, filename, pin, fields), pkg_dir / filename)  # type: ignore[arg-type]
        if notice := pin.get("notice"):
            dest = includes / notice["path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(fetch(cache, f"{name}-copyright", notice), dest)
        print(f"### Staged verified VPN package: {filename}")
    keep = includes / STRIP_KEEP_LIST
    keep.parent.mkdir(parents=True, exist_ok=True)
    keep.write_text("".join(f"{name}\n" for name in pins["packages"]), encoding="utf-8")


def payload_hashes(pin: Package) -> dict[str, str]:
    hashes = pin["files"].copy()
    if notice := pin.get("notice"):
        hashes[notice["path"]] = notice["sha256"]
    return hashes


def iso_targets(pins: Pins) -> set[str]:
    return {
        path for pin in pins["packages"].values()
        for path in (*payload_hashes(pin), *(f"{UNIT_DIR}/{unit}" for unit in pin["units"]))
    }


def verify_installed(
    status: str, paths: set[str], root: Path, pins: Pins
) -> tuple[dict[str, object], list[str]]:
    stanzas: dict[str, list[dict[str, str]]] = {name: [] for name in pins["packages"]}
    for stanza in status.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in stanza.splitlines()
                      if line and not line[0].isspace() and ": " in line)
        name = fields.get("Package")
        if name is not None and name in stanzas:
            stanzas[name].append(fields)

    inventory: dict[str, object] = {}
    errors: list[str] = []
    for name, pin in pins["packages"].items():
        records = stanzas[name]
        record = records[0] if len(records) == 1 else {}
        if len(records) != 1:
            errors.append(f"{name}: expected one dpkg stanza, found {len(records)}")
        else:
            for field, expected in (("Version", pin["version"]), ("Architecture", pins["architecture"]),
                                    ("Status", "install ok installed")):
                if record.get(field) != expected:
                    errors.append(f"{name}: expected {field} {expected}, got {record.get(field)!r}")

        file_hashes: dict[str, str | None] = {}
        for rel, expected_digest in payload_hashes(pin).items():
            path = root / rel
            digest = sha256(path) if path.is_file() and not path.is_symlink() else None
            file_hashes[rel] = digest
            if digest != expected_digest:
                errors.append(f"{name}: {rel} missing or differs from pinned payload")

        masked_units = []
        for unit in pin["units"]:
            if not any(f"{directory}/{unit}" in paths for directory in VENDOR_UNIT_DIRS):
                errors.append(f"{name}: missing vendor unit {unit}")
            mask = root / UNIT_DIR / unit
            if mask.is_symlink() and str(mask.readlink()) == "/dev/null":
                masked_units.append(unit)
            else:
                errors.append(f"{name}: {unit} is not masked to /dev/null")
        for rel in sorted(paths):
            directory, _, unit = rel.rpartition("/")
            if (
                unit in pin["units"]
                and directory.endswith((".wants", ".requires", ".upholds"))
                and any(directory.startswith(f"{unit_dir}/") for unit_dir in UNIT_DIRS)
            ):
                errors.append(f"{name}: unexpected boot dependency {rel}")

        inventory[name] = {
            "version": record.get("Version"),
            "architecture": record.get("Architecture"),
            "pinned_deb_sha256": pin.get("sha256"),
            "source_commit": pin["source"]["commit"] if "source" in pin else None,
            "installed_file_sha256": file_hashes,
            "masked_units": masked_units,
        }
    return inventory, errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    stage_parser = sub.add_parser("stage")
    stage_parser.add_argument("packages", type=Path)
    stage_parser.add_argument("includes", type=Path)
    stage_parser.add_argument("cache", type=Path)
    sub.add_parser("build", help="build and verify every source-pinned package into the cache").add_argument(
        "cache", type=Path)
    sub.add_parser("check").add_argument("packages", type=Path)
    sub.add_parser("apt-specs").add_argument("packages", type=Path)
    args = parser.parse_args()
    try:
        pins = load_pins()
        if args.command == "stage":
            stage(args.packages, args.includes, args.cache, pins)
        elif args.command == "build":
            args.cache.mkdir(parents=True, exist_ok=True)
            for name, pin in pins["packages"].items():
                if "source" in pin:
                    build_source(args.cache, name, pin, pins["architecture"])
        elif args.command == "check":
            verify_staged(args.packages, pins)
            print("### VPN package integrity gate PASSED")
        else:
            verify_staged(args.packages, pins)
            print(" ".join(f"{name}={pin['version']}" for name, pin in pins["packages"].items()))
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"::error::FATAL: VPN packages: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
