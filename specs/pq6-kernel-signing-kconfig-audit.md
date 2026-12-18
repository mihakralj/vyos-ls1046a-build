# PQ6: Kernel 7.x Signature and Kconfig Audit

## Scope and verified inputs

This audit inspects Kconfig symbols and resolved `.config` output for kernel module signing and post-quantum signature verification across the two active Frontier channels:

- **Linux 6.18.x (`rolling`)**: checked against `/mnt/builds/linux` (6.18.20 Kconfig) and `kernel/common/vyos-base/02-module-signing.config`. Host build toolchain OpenSSL: `3.0.22`.
- **Linux 7.4-rc6 (`trixie`)**: checked against `/mnt/builds/lsf-work/linux-rt` (7.4.0-rc6 Kconfig) and resolved build output `config-7.4.0-rc6-1-vyos`. Trixie builder OpenSSL: `3.5.9`.

(A kernel Kconfig symbol that does not exist in the tree is silently ignored by `scripts/config` / `olddefconfig`, so every symbol below was checked against both Kconfig definitions and the resolved `.config`.)

## Symbol inventory

| Symbol | Linux 6.18.x (`rolling`) | Linux 7.4-rc6 (`trixie`) Kconfig | Resolved `config-7.4.0-rc6-1-vyos` | Notes |
|---|---|---|---|---|
| `CONFIG_MODULE_SIG` | Present | Present (`init/Kconfig`) | `y` | Module signature verification enabled |
| `CONFIG_MODULE_SIG_FORCE` | Present | Present (`init/Kconfig`) | `y` | Unsigned modules rejected at `insmod` |
| `CONFIG_MODULE_SIG_ALL` | Present | Present (`init/Kconfig`) | `y` | Sign all in-tree modules at build |
| `CONFIG_MODULE_SIG_SHA512` | Present | Present (`init/Kconfig`) | `y` | `CONFIG_MODULE_SIG_HASH="sha512"` |
| `CONFIG_MODULE_SIG_KEY_TYPE_RSA` | Present | Present (`certs/Kconfig:25`) | `y` | Active default |
| `CONFIG_MODULE_SIG_KEY_TYPE_ECDSA` | Present | Present (`certs/Kconfig:30`) | `n` | Classical alternative |
| `CONFIG_OPENSSL_SUPPORTS_ML_DSA` | Absent | Present (`certs/Kconfig:190`) | `y` | Probes `openssl list -key-managers \| grep -q ML-DSA-87`; true on trixie OpenSSL 3.5.9, false on Debian 12 OpenSSL 3.0.x |
| `CONFIG_CRYPTO_MLDSA` | Absent | Present (`crypto/Kconfig:344`) | `n` | FIPS 204 ML-DSA verification; selects `CRYPTO_LIB_MLDSA` |
| `CONFIG_MODULE_SIG_KEY_TYPE_MLDSA_44` | Absent | Present (`certs/Kconfig:42`) | `n` | Selects `CRYPTO_MLDSA`; depends on `OPENSSL_SUPPORTS_ML_DSA` |
| `CONFIG_MODULE_SIG_KEY_TYPE_MLDSA_65` | Absent | Present (`certs/Kconfig:53`) | `n` | Selects `CRYPTO_MLDSA`; depends on `OPENSSL_SUPPORTS_ML_DSA` |
| `CONFIG_MODULE_SIG_KEY_TYPE_MLDSA_87` | Absent | Present (`certs/Kconfig:64`) | `n` | Selects `CRYPTO_MLDSA`; depends on `OPENSSL_SUPPORTS_ML_DSA` |
| `CONFIG_PKCS7_WAIVE_AUTHATTRS_REJECTION_FOR_MLDSA` | Absent | Present (`crypto/asymmetric_keys/Kconfig:57`) | `n` | Depends on `CRYPTO_MLDSA`; required when OpenSSL signs ML-DSA CMS without `CMS_NOATTR` |
| `CONFIG_CRYPTO_LMS` / `*LMS*` | Absent | Absent | Absent | Not in upstream 7.4-rc6 Kconfig; would be silently dropped |
| `CONFIG_CRYPTO_XMSS` / `*XMSS*` | Absent | Absent | Absent | Not in upstream 7.4-rc6 Kconfig; would be silently dropped |
| `CONFIG_CRYPTO_SLH_DSA` / `*SLH_DSA*` | Absent | Absent | Absent | Not in upstream 7.4-rc6 Kconfig; would be silently dropped |

## Decision

1. **Linux 6.18.x (`rolling`)**: **No change.** Neither ML-DSA nor stateful hash-based signatures (LMS/XMSS) exist in 6.18 Kconfig, and Debian 12 OpenSSL 3.0.x cannot generate or sign ML-DSA keys. Retain `CONFIG_MODULE_SIG_KEY_TYPE_RSA=y` with `CONFIG_MODULE_SIG_SHA512=y` and `CONFIG_MODULE_SIG_FORCE=y`.
2. **Linux 7.4.x (`trixie`)**: **Keep `CONFIG_MODULE_SIG_KEY_TYPE_RSA=y` for the current release.** ML-DSA module signing (`CONFIG_MODULE_SIG_KEY_TYPE_MLDSA_65` / `_87`) is present in 7.4-rc6 and `CONFIG_OPENSSL_SUPPORTS_ML_DSA=y` already evaluates true in the trixie builder, but switching is deferred pending PQ7 review and end-to-end verification of:
   - `scripts/sign-file` and `CONFIG_PKCS7_WAIVE_AUTHATTRS_REJECTION_FOR_MLDSA` with OpenSSL 3.5.9,
   - out-of-tree module signing (`fdo.ko`, `jool`, `accel-ppp`, `ipt_NETFLOW`) against `ask-persistent-keys/signing_key.pem`,
   - `CONFIG_SYSTEM_TRUSTED_KEYS` compatibility with `board/mok/MOK.pem` (currently RSA-4096).
3. **Never add LMS/XMSS/SLH-DSA symbols** to any kernel config fragment until they exist in the target kernel's Kconfig, and always verify resolved `.config` after `olddefconfig`.
