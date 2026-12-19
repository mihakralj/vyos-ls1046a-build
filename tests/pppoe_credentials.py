import stat

import pytest

from _flowtable_pppoe import _write_server_config


@pytest.mark.host
def test_pppoe_config_replaces_existing_file_with_private_mode(tmp_path):
    config = tmp_path / "secrets"
    config.write_text("stale config\n")
    config.chmod(0o644)

    _write_server_config(config, "test credentials\n")

    assert config.read_text() == "test credentials\n"
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert list(tmp_path.iterdir()) == [config]
