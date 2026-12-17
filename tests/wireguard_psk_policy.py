"""WireGuard pre-shared key policy (T-FR-PQ3): verifies vyos-1x patch 082."""
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
PATCH = next(
    p for d in ('../data', '.') for p in (Path(__file__).parent / d).glob('vyos-1x-082-*.patch')
)


def _load_helper():
    for hunk in PATCH.read_text().split('@@ '):
        added = '\n'.join(
            line[1:]
            for line in hunk.splitlines()
            if line.startswith('+') and not line.startswith('+++')
        )
        if 'def verify_wireguard_preshared_keys(' in added:
            break
    else:
        raise AssertionError('verify_wireguard_preshared_keys not found in patch 082')
    warnings = []
    scope = {
        'Warning': lambda msg: warnings.append(msg),
        'ConfigError': ValueError,
    }
    exec(added, scope)
    return scope['verify_wireguard_preshared_keys'], warnings


def test_peer_with_psk_produces_no_warning_or_error():
    fn, warnings = _load_helper()
    cfg = {
        'require_preshared_key': {},
        'peer': {'p1': {'public_key': 'k1', 'preshared_key': 'psk1'}},
    }
    fn(cfg)
    assert warnings == []


def test_peer_without_psk_warns_by_default():
    fn, warnings = _load_helper()
    cfg = {'peer': {'p1': {'public_key': 'k1'}}}
    fn(cfg)
    assert len(warnings) == 1
    assert 'p1' in warnings[0]
    assert 'preshared-key' in warnings[0]


def test_peer_without_psk_fails_when_required():
    fn, warnings = _load_helper()
    cfg = {
        'require_preshared_key': {},
        'peer': {'p1': {'public_key': 'k1'}},
    }
    with pytest.raises(ValueError, match='preshared-key'):
        fn(cfg)
    assert warnings == []


def test_disabled_peer_without_psk_is_exempt():
    fn, warnings = _load_helper()
    cfg = {
        'require_preshared_key': {},
        'peer': {'p1': {'public_key': 'k1', 'disable': {}}},
    }
    fn(cfg)
    assert warnings == []


def test_verify_calls_helper_and_xml_declares_leaf():
    text = PATCH.read_text()
    assert '<leafNode name="require-preshared-key">' in text
    assert re.search(r'^\+\s+verify_wireguard_preshared_keys\(wireguard\)', text, re.M)
