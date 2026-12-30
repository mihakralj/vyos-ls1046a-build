"""firewall hardware-offload-min-bytes: a flow is added at the packet or the byte threshold."""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / "data/vyos-1x-099-offload-min-bytes.patch").read_text()


def patched(path):
    """The lines of `path` that the patch leaves in place or adds."""
    section = PATCH.split(f"diff --git a/{path} b/{path}\n", 1)[1].split("\ndiff --git ", 1)[0]
    lines = section[section.index("\n@@ ") + 1:].splitlines()
    return "\n".join(line[1:] for line in lines if line[:1] in (" ", "+"))


TEMPLATE = patched("data/templates/firewall/nftables-offload.j2")
RULE = patched("python/vyos/firewall.py")


def flow_add(*args):
    jinja2 = pytest.importorskip("jinja2")
    start = TEMPLATE.index("{% macro flow_add(")
    end = "{% endmacro %}"
    macro = TEMPLATE[start:TEMPLATE.index(end, start) + len(end)]
    env = jinja2.Environment(trim_blocks=True)
    text = env.from_string(macro + "{{ flow_add(*args) }}").render(args=args)
    return [line.strip() for line in text.splitlines() if line.strip()]


def nft_offload(*args):
    body = RULE[RULE.index("def nft_offload("):RULE.index("def parse_rule(")]
    scope = {}
    exec(body, scope)  # the helper as the patch adds it
    return scope["nft_offload"](*args)


ADD = "flow add @VYOS_FLOWTABLE_FT"


@pytest.mark.parametrize("packets, size, rules", [
    (0, 0, [f"counter {ADD}"]),
    (16, 0, [f"ct packets >= 16 counter {ADD}"]),
    (0, 64000, [f"ct bytes >= 64000 counter {ADD}"]),
    (16, 64000, [f"ct packets >= 16 counter {ADD}", f"ct bytes >= 64000 counter {ADD}"]),
])
def test_chain_rules(packets, size, rules):
    assert flow_add("FT", packets, size) == rules
    assert flow_add("FT", packets, size, "tcp ") == [f"tcp {rule}" for rule in rules]


@pytest.mark.parametrize("packets, size, expected", [
    (0, 0, ("", ADD)),
    (None, None, ("", ADD)),
    (16, 0, ("ct packets >= 16", ADD)),
    (0, 64000, ("ct bytes >= 64000", ADD)),
    (16, 64000, ("", "jump VYOS_OFFLOAD_FT")),
])
def test_user_rule_is_one_rule(packets, size, expected):
    assert nft_offload("FT", packets, size) == expected


def test_jump_target_exists_exactly_when_a_rule_jumps():
    assert re.search(r"{% if min_packets and min_bytes %}\n\n    chain VYOS_OFFLOAD_{{ name }} {\n"
                     r"{{ flow_add\(name, min_packets, min_bytes\) }}", TEMPLATE)


def test_byte_threshold_alone_turns_on_accounting():
    firewall = patched("src/conf_mode/firewall.py")
    assert "(firewall.get('fdo_offload_min_packets') or firewall.get('fdo_offload_min_bytes'))" in firewall
    assert "    if volume_gate:\n" in firewall and "packet_gate" not in firewall
    assert "if (offload_min_pkts > 0 or int(offload_min_bytes or 0) > 0) and (" in patched(
        "src/conf_mode/system_conntrack.py")
