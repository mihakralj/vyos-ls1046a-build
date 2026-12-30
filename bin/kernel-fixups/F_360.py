"""F-360 (T-FR-X3): offload 4-byte coalesced TCP/UDP port loads in nft_payload.c.

nftables userspace coalesces adjacent `sport` + `dport` matches (for example
`udp sport 12345 udp dport 54321`) into a single 4-byte transport payload load
at offset 0 (`[ payload load 4b @ transport header + 0 ]`). Upstream
nft_payload_offload_tcp() and nft_payload_offload_udp() only accept a 2-byte
load at offset 0 (`sizeof(__be16)`), so every 5-tuple TCP/UDP rule in a
`netdev` `ingress` chain with `flags offload` fails with `-EOPNOTSUPP`.

`struct flow_dissector_key_ports` already aliases `{ __be16 src; __be16 dst; }`
with `__be32 ports` at offset 0 in network byte order. Accept a 4-byte load at
offset 0 in both helpers and emit `FLOW_DISSECTOR_KEY_PORTS` over `tp.ports`.
Other lengths (`!= 2` and `!= 4`) continue to fail closed via
`nft_payload_offload_mask()`.

Idempotent; count-gated anchors.
"""

import sys
from pathlib import Path

MARK = "F-360"
NFT_PAYLOAD_C = Path("net/netfilter/nft_payload.c")

TCP_OLD = (
    "\tswitch (priv->offset) {\n"
    "\tcase offsetof(struct tcphdr, source):\n"
    "\t\tif (!nft_payload_offload_mask(reg, priv->len, sizeof(__be16)))\n"
    "\t\t\treturn -EOPNOTSUPP;\n"
    "\n"
    "\t\tNFT_OFFLOAD_MATCH(FLOW_DISSECTOR_KEY_PORTS, tp, src,\n"
    "\t\t\t\t  sizeof(__be16), reg);\n"
    "\t\tbreak;\n"
)

TCP_NEW = (
    "\tswitch (priv->offset) {\n"
    "\tcase offsetof(struct tcphdr, source):\n"
    "\t\t/* F-360 (T-FR-X3): nft coalesces sport+dport into a 4-byte load. */\n"
    "\t\tif (priv->len == sizeof(__be32)) {\n"
    "\t\t\tif (!nft_payload_offload_mask(reg, priv->len, sizeof(__be32)))\n"
    "\t\t\t\treturn -EOPNOTSUPP;\n"
    "\n"
    "\t\t\tNFT_OFFLOAD_MATCH(FLOW_DISSECTOR_KEY_PORTS, tp, ports,\n"
    "\t\t\t\t\t  sizeof(__be32), reg);\n"
    "\t\t\tbreak;\n"
    "\t\t}\n"
    "\t\tif (!nft_payload_offload_mask(reg, priv->len, sizeof(__be16)))\n"
    "\t\t\treturn -EOPNOTSUPP;\n"
    "\n"
    "\t\tNFT_OFFLOAD_MATCH(FLOW_DISSECTOR_KEY_PORTS, tp, src,\n"
    "\t\t\t\t  sizeof(__be16), reg);\n"
    "\t\tbreak;\n"
)

UDP_OLD = (
    "\tswitch (priv->offset) {\n"
    "\tcase offsetof(struct udphdr, source):\n"
    "\t\tif (!nft_payload_offload_mask(reg, priv->len, sizeof(__be16)))\n"
    "\t\t\treturn -EOPNOTSUPP;\n"
    "\n"
    "\t\tNFT_OFFLOAD_MATCH(FLOW_DISSECTOR_KEY_PORTS, tp, src,\n"
    "\t\t\t\t  sizeof(__be16), reg);\n"
    "\t\tbreak;\n"
)

UDP_NEW = (
    "\tswitch (priv->offset) {\n"
    "\tcase offsetof(struct udphdr, source):\n"
    "\t\t/* F-360 (T-FR-X3): nft coalesces sport+dport into a 4-byte load. */\n"
    "\t\tif (priv->len == sizeof(__be32)) {\n"
    "\t\t\tif (!nft_payload_offload_mask(reg, priv->len, sizeof(__be32)))\n"
    "\t\t\t\treturn -EOPNOTSUPP;\n"
    "\n"
    "\t\t\tNFT_OFFLOAD_MATCH(FLOW_DISSECTOR_KEY_PORTS, tp, ports,\n"
    "\t\t\t\t\t  sizeof(__be32), reg);\n"
    "\t\t\tbreak;\n"
    "\t\t}\n"
    "\t\tif (!nft_payload_offload_mask(reg, priv->len, sizeof(__be16)))\n"
    "\t\t\treturn -EOPNOTSUPP;\n"
    "\n"
    "\t\tNFT_OFFLOAD_MATCH(FLOW_DISSECTOR_KEY_PORTS, tp, src,\n"
    "\t\t\t\t  sizeof(__be16), reg);\n"
    "\t\tbreak;\n"
)

EDITS = (
    ("nft_payload_offload_tcp 4-byte sport+dport", TCP_OLD, TCP_NEW),
    ("nft_payload_offload_udp 4-byte sport+dport", UDP_OLD, UDP_NEW),
)


def apply(root: Path) -> None:
    path = root / NFT_PAYLOAD_C
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        print(f"### {MARK}: FATAL: {NFT_PAYLOAD_C} not found")
        sys.exit(1)

    if MARK in text:
        if text.count("NFT_OFFLOAD_MATCH(FLOW_DISSECTOR_KEY_PORTS, tp, ports,") != 2:
            print(f"### {MARK}: FATAL: marker present but port offload hooks incomplete")
            sys.exit(1)
        print(f"### {MARK}: already applied to {NFT_PAYLOAD_C}")
        return

    for label, old, new in EDITS:
        count = text.count(old)
        if count != 1:
            print(f"### {MARK}: FATAL: anchor '{label}' in {NFT_PAYLOAD_C} found {count} times (expected 1)")
            sys.exit(1)
        text = text.replace(old, new, 1)

    path.write_text(text, encoding="utf-8")
    print(f"### {MARK}: patched {NFT_PAYLOAD_C} (4-byte TCP/UDP sport+dport offload)")


if __name__ == "__main__":
    apply(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
