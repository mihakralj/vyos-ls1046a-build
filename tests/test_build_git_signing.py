"""Build scripts must not inherit a personal git signing setup from the runner."""

import os
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]


def test_plain_tag_works_with_signing_configured(tmp_path):
    (tmp_path / ".gitconfig").write_text(
        "[user]\n\tname = t\n\temail = t@example.invalid\n\tsigningkey = 0\n"
        "[tag]\n\tgpgsign = true\n[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = false\n")
    script = (ROOT / "bin/assemble-sources.sh").read_text()
    exports = "\n".join(re.findall(r"(?m)^export GIT_CONFIG_.*$", script))
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_EDITOR": "false"}
    subprocess.run(["bash", "-ec", exports + "\ngit init -q r\ncd r\n"
                    "git commit -q --allow-empty -m x\ngit tag -f verify-base HEAD\n"
                    "test \"$(git cat-file -t verify-base)\" = commit"],
                   cwd=tmp_path, env=env, check=True, timeout=30)


@pytest.mark.parametrize("name", ["auto-build.yml", "verify-assembled.yml"])
def test_workflow_disables_signing(name):
    env = (ROOT / ".github/workflows" / name).read_text()
    for i, key in enumerate(("tag.gpgsign", "commit.gpgsign")):
        assert re.search(rf'(?m)^( +)GIT_CONFIG_KEY_{i}: {key}\n\1GIT_CONFIG_VALUE_{i}: "false"$', env)
    assert re.search(r'(?m)^ +GIT_CONFIG_COUNT: "2"$', env)
