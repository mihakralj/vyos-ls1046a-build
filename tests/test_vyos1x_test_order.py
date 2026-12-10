"""Verify that parallel VyOS tests wait for their generated runtime inputs."""

from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def test_vyos1x_tests_wait_for_interface_generation(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    # Only the target header matters; recipes model the two generated inputs.
    (tmp_path / "Makefile").write_text(
        "clean:\n\t$(MAKE) -C src/ocaml clean\n\n"
        ".PHONY: test\n"
        "test: generate-configd-include-json\n"
        "\tset -e; python3 -m compileall -q -x '/vmware-tools/scripts/' .\n"
        "\tPYTHONPATH=python/ python3 -m nose2 -v\n\n"
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "apply",
         str(ROOT / "data/vyos-1x-071-test-build-dependencies.patch")],
        check=True, capture_output=True, text=True,
    )
    (tmp_path / "inputs.mk").write_text(
        ".PHONY: libvyosconfig interface_definitions\n"
        "libvyosconfig:\n\ttouch library\n"
        "interface_definitions: libvyosconfig\n\ttouch xml-cache\n"
        "generate-configd-include-json:\n\t@:\n"
        "test:\n\ttest -f library && test -f xml-cache\n"
    )
    result = subprocess.run(
        ["make", "--no-print-directory", "-j8", "-f", "Makefile",
         "-f", "inputs.mk", "test"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
