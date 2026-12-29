#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Review one release with CodeRabbit: everything this repository changed since the baseline.

CodeRabbit reads the files around a change from GitHub, so both commits must
exist there. The patched kernel and vyos-1x trees exist only on the build
machine and cannot be reviewed; their patches and sources are part of this review.

Only a free, included review is used. The login may continue into billed usage
by itself, so nothing starts unless CodeRabbit reports an included review left.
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
MAX_FILES = 300
REVIEW_TIMEOUT = 3600


class ReviewError(Exception):
    pass


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
    if done.returncode:
        raise ReviewError(f"git {args[0]} failed in {repo}: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


def commit_of(repo, ref):
    try:
        return git(repo, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}")
    except ReviewError:
        raise ReviewError(f"'{ref}' is missing, so there is nothing to compare with") from None


def release_commits(repo, baseline_ref):
    new = commit_of(repo, "HEAD")
    old = git(repo, "merge-base", commit_of(repo, baseline_ref), new)
    return (commit_of(repo, "HEAD^1") if old == new else old), new


def check_out(source, new, dest):
    """Check out `new` apart from the working tree, with the real history and GitHub as origin."""
    git(source, "clone", "-q", "--shared", "--no-checkout", ".", str(dest))
    git(dest, "remote", "set-url", "origin", ORIGIN)
    git(dest, "checkout", "-q", "-f", "-B", "review", new)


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
    parser.add_argument("--scratch", type=Path, required=True, help="directory for the temporary checkout")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline-ref", required=True)
    args = parser.parse_args(argv)
    env = {k: v for k, v in os.environ.items() if k not in ("CODERABBIT_KEY", "CODERABBIT_API_KEY")}
    env["GIT_LFS_SKIP_SMUDGE"] = os.environ["GIT_LFS_SKIP_SMUDGE"] = "1"
    scratch = None
    try:
        old, new = release_commits(args.repo, args.baseline_ref)
        count = len(git(args.repo, "diff", "--name-only", "--no-renames", old, new).splitlines())
        print(f"  {count} files changed since {old[:12]}", flush=True)
        if not count:
            raise ReviewError(f"nothing changed since {args.baseline_ref}")
        if count > MAX_FILES:
            raise ReviewError(f"{count} files changed, the limit is {MAX_FILES}")
        left = included_reviews(args.cli, args.repo, env)
        if left is None:
            raise ReviewError("CodeRabbit does not say how many included reviews are left, "
                              "and a review beyond them can be billed")
        if left[0] < 1:
            raise ReviewError(f"0 of {left[1]} included reviews left; the allowance refills within an hour")
        scratch = Path(tempfile.mkdtemp(prefix=".coderabbit-", dir=args.scratch))
        check_out(args.repo, new, scratch / "repo")
        args.output.mkdir(parents=True, exist_ok=True)
        review(args.cli, scratch / "repo", old, args.output / "repo.ndjson", env)
    except ReviewError as error:
        print(f"ERROR: CodeRabbit review not started: {error}", file=sys.stderr)
        return 1
    finally:
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
