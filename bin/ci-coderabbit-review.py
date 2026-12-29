#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Review one release with CodeRabbit: the patched kernel, the patched vyos-1x and this repository.

Each review sees two commits in a scratch repository: the sources as the baseline
had them, and as they are now. Only files that this repository changes are
compared, so a move of the upstream version is not reviewed.

The login's included reviews are used. API keys and usage credits are not: both
can be billed. Everything is checked before the first review starts.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ORIGIN = "https://github.com/hw-offload/vyos-ls1046a-build.git"
TREES = ("linux", "vyos-1x")
MAX_FILES = 300
REVIEW_TIMEOUT = 3600
# These reach the patched trees, where CodeRabbit sees the code and its surroundings.
IN_TREES = ("data/vyos-1x-files/", "kernel/common/files/", "kernel/fdo/oot-modules/fdo/")
IN_TREES_PATCHES = ("data/vyos-1x-", "kernel/")


class ReviewError(Exception):
    pass


def git(repo, *args, data=None):
    done = subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True, text=True, check=False)
    if done.returncode:
        raise ReviewError(f"git {args[0]} failed in {repo}: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


def commit_of(repo, ref):
    try:
        return git(repo, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}")
    except ReviewError:
        raise ReviewError(f"{Path(repo).name}: '{ref}' is missing, so there is nothing to compare with") from None


def changes(repo, old, new):
    """Map each path that differs to its (mode, blob) in `new`."""
    fields = git(repo, "diff-tree", "-r", "-z", "--no-renames", old, new).split("\0")
    return {path: tuple(meta.split()[1:4:2]) for meta, path in zip(fields[::2], fields[1::2], strict=False)}


def tree_plan(repo):
    old, new = commit_of(repo, "verify-baseline"), commit_of(repo, "verify-assembled")
    ours = changes(repo, commit_of(repo, "verify-base"), new).keys()
    ours |= changes(repo, commit_of(repo, "verify-baseline-base"), old).keys()
    return new, {path: entry for path, entry in changes(repo, new, old).items() if path in ours}


def in_trees(path):
    return path.startswith(IN_TREES) or (path.endswith(".patch") and path.startswith(IN_TREES_PATCHES))


def repo_plan(repo, baseline_ref):
    new = commit_of(repo, "HEAD")
    old = git(repo, "merge-base", commit_of(repo, baseline_ref), new)
    if old == new:
        old = commit_of(repo, "HEAD^1")
    return new, {path: entry for path, entry in changes(repo, new, old).items() if not in_trees(path)}


def build_review_repo(source, new, before, dest):
    """Check out `new` on top of a commit that differs from it only in the `before` entries."""
    dest.mkdir(parents=True)
    git(dest, "init", "-q")
    objects = Path(source, git(source, "rev-parse", "--git-path", "objects")).resolve()
    (dest / ".git/objects/info/alternates").write_text(f"{objects}\n")
    git(dest, "config", "user.name", "verify")
    git(dest, "config", "user.email", "verify@local")
    git(dest, "remote", "add", "origin", ORIGIN)
    git(dest, "read-tree", new)
    git(dest, "update-index", "-z", "--index-info",
        data="".join(f"{int(mode, 8):o} {blob}\t{path}\0" for path, (mode, blob) in before.items()))
    base = git(dest, "commit-tree", git(dest, "write-tree"), "-m", "previous release")
    head = git(dest, "commit-tree", f"{new}^{{tree}}", "-p", base, "-m", "this release")
    git(dest, "checkout", "-q", "-f", "-B", "review", head)
    return base


def included_reviews(cli, cwd, env):
    """Return (remaining, limit), or None when the CLI does not say."""
    try:
        done = subprocess.run([cli, "usage", "--agent"], cwd=cwd, env=env, capture_output=True, text=True,
                              timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in done.stdout.splitlines():
        try:
            included = json.loads(line)["includedReviews"]
            return int(included["remaining"]), int(included["limit"])
        except (ValueError, KeyError, TypeError):
            continue
    return None


def review(cli, cwd, base, output, env):
    with output.open("w") as out, output.with_suffix(".err").open("w") as err:
        try:
            code = subprocess.run([cli, "review", "--agent", "--committed", "--base-commit", base], cwd=cwd, env=env,
                                  stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=REVIEW_TIMEOUT,
                                  check=False).returncode
            problem = f"CodeRabbit CLI exited with status {code}" if code else ""
        except (OSError, subprocess.TimeoutExpired) as error:
            problem = f"CodeRabbit CLI did not finish: {type(error).__name__}"
        if problem:
            out.write("\n" + json.dumps({"type": "error", "status": "error", "message": problem}) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cli", required=True)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--assembled", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline-ref", required=True)
    args = parser.parse_args(argv)
    env = {k: v for k, v in os.environ.items() if k not in ("CODERABBIT_KEY", "CODERABBIT_API_KEY")}
    env["GIT_LFS_SKIP_SMUDGE"] = os.environ["GIT_LFS_SKIP_SMUDGE"] = "1"
    scratch = None
    try:
        plans = {tree: (args.assembled / tree, *tree_plan(args.assembled / tree)) for tree in TREES}
        plans["repo"] = (args.repo, *repo_plan(args.repo, args.baseline_ref))
        for target, (_, _, before) in plans.items():
            print(f"  {target}: {len(before)} changed files", flush=True)
            if len(before) > MAX_FILES:
                raise ReviewError(f"{target}: {len(before)} files changed, the limit is {MAX_FILES}")
        plans = {target: plan for target, plan in plans.items() if plan[2]}
        if not plans:
            raise ReviewError(f"nothing changed since {args.baseline_ref}")
        left = included_reviews(args.cli, args.repo, env)
        if left is None:
            print("  included reviews left: unknown")
        elif left[0] < len(plans):
            raise ReviewError(f"{len(plans)} reviews needed, {left[0]} of {left[1]} included reviews left; "
                              "the allowance refills within an hour")
        scratch = Path(tempfile.mkdtemp(prefix=".coderabbit-", dir=args.assembled))
        ready = {target: build_review_repo(source, new, before, scratch / target)
                 for target, (source, new, before) in plans.items()}
        args.output.mkdir(parents=True, exist_ok=True)
        for target, base in ready.items():
            print(f"  reviewing {target}...", flush=True)
            review(args.cli, scratch / target, base, args.output / f"{target}.ndjson", env)
    except ReviewError as error:
        print(f"ERROR: CodeRabbit review not started: {error}", file=sys.stderr)
        return 1
    finally:
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
