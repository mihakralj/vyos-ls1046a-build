# T-FR-PQ5: OpenSSL 3.5+ Evaluation (`rolling` Debian 12 vs `trixie` Debian 13)

**Decision: DEFER OpenSSL 3.5+ backport on Debian 12 (`rolling`); deliver `X25519MLKEM768` and ML-DSA TLS via Debian 13 (`trixie`, `T-FR-B1`).**

## 1. Context

- `rolling` (Debian 12 / Bookworm) ships OpenSSL `3.0.22 (+vyos1)`, which has no native ML-KEM (`X25519MLKEM768`) or ML-DSA support for TLS (`nginx`, `vyos-http-api`, `curl`, Python `ssl`).
- `trixie` (Debian 13) ships OpenSSL `3.5.x` natively as part of the base OS, with full `X25519MLKEM768` TLS hybrid key exchange and ML-DSA support out of the box.
- Both channels already ship post-quantum hybrid key exchange on the two highest-value long-lived confidentiality surfaces:
  - **SSH (`T-FR-PQ1`/`PQ4`):** OpenSSH `10.6p2` (`mlkem768x25519-sha256` default first).
  - **IPsec IKEv2 (`T-FR-PQ2`):** strongSwan `6.1.0-2+vyos0` (`ml` plugin, `x25519` + `ke1_mlkem768`).
  - **WireGuard (`T-FR-PQ3`):** optional/enforced pre-shared key policy (`vyos-1x-082`).

## 2. Backport Risk Analysis on Debian 12 (`rolling`)

Backporting OpenSSL 3.5 LTS onto Debian 12 would require carrying and maintaining a custom `libssl3`/`libcrypto3` ABI/provider transition across every reverse dependency in the VyOS image:

| Consumer | Impact on Debian 12 |
|---|---|
| `python3` (`_ssl`, `_hashlib`) | Built against Bookworm OpenSSL 3.0 headers; requires rebuild or ABI/provider audit for `SSLContext` group negotiation |
| `nginx` & `vyos-http-api` | TLS group configuration (`ssl_ecdh_curve X25519MLKEM768:...`) requires 3.5 provider registration and `vyos-1x` template updates |
| `strongswan` (`6.1.0-2+vyos0`) | Already provides ML-KEM via its native `ml` plugin; does not need OpenSSL 3.5 on Bookworm |
| `openssh` (`10.6p2`) | Already provides `mlkem768x25519-sha256` natively; does not need OpenSSL 3.5 on Bookworm |
| `curl`, `frr`, `squid`, `suricata`, `apt` | All link `libssl3`/`libcrypto3`; carrying a custom `+vyos` OpenSSL 3.5 on Bookworm breaks upstream Debian security-update parity and contradicts the `rolling` channel contract ("tracks upstream VyOS rolling packages") |

## 3. Conclusion

1. **Do not backport OpenSSL 3.5 onto Debian 12 (`rolling`).** The reverse-dependency churn is high, it diverges from `rolling`'s upstream-tracking contract, and `trixie` already solves it cleanly at the base-OS layer.
2. **Do not independently bump to OpenSSL 4.x** on either channel (`FDO-MASTER-PLAN.md` §4.10 `T-FR-PQ5`, `T-FR-B1`).
3. **Verification on `trixie`:** `bin/ci_crypto_inventory.py` (`T-FR-PQ8`) records the shipped OpenSSL version in `.release-manifest.json`; verify `X25519MLKEM768` TLS negotiation against `vyos-http-api`/`nginx` during `trixie` qualification (`TX-7`).
