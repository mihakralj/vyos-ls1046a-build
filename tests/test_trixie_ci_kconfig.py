"""Verify trixie CI kernel config overrides match vyos-base fragments."""

from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
CI_SETUP_KERNEL = REPO / "bin" / "ci-setup-kernel.sh"
NET_CONFIG = REPO / "kernel" / "common" / "vyos-base" / "10-networking.config"


def _post_defconfig_block() -> str:
    text = CI_SETUP_KERNEL.read_text()
    start = text.index("cat > /tmp/ls1046a-post-defconfig.sh << 'LS1046A_POSTDEFCONFIG_EOF'")
    end = text.index("LS1046A_POSTDEFCONFIG_EOF", start + 70)
    return text[start:end]


def test_inet_raw_diag_forced_in_ci_post_defconfig() -> None:
    """iproute2 7.4 ss -a queries INET_RAW_DIAG; CI must override upstream vyos-build."""
    assert "CONFIG_INET_RAW_DIAG=m" in NET_CONFIG.read_text()
    block = _post_defconfig_block()
    anchor = "scripts/config --disable CONFIG_IO_STRICT_DEVMEM\nmake olddefconfig"
    assert anchor in block, "FDO persistent-key anchor pair must remain intact"
    pre_olddefconfig = block.split(anchor, 1)[0]
    assert "scripts/config --set-val CONFIG_INET_RAW_DIAG m" in pre_olddefconfig


def test_debian_testing_n1_ordering_and_libbpf_build_deps() -> None:
    """N1 must build and install libbpf-dev before xdp-tools and iproute2, without shipping -dev."""
    script = (REPO / "bin" / "ci-build-debian-testing.sh").read_text()
    assert "SOURCES=(libbpf xdp-tools iproute2 squid haproxy)" in script
    assert '[libbpf]="libbpf1"' in script
    assert '[xdp-tools]="libxdp1"' in script
    assert '[iproute2]="iproute2"' in script
    assert '[libbpf]="libbpf-dev"' in script
    assert 'dpkg -i "$cache"/*.deb "$cache/build-deps"/*.deb' in script
    assert 'cp -v "$cache"/*.deb "$DEST_DIR/"' in script

