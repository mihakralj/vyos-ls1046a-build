# PQ7: Signing and Boot-Chain Post-Quantum Roadmap

## Current signing inventory

| Artifact / surface | Key and algorithm | Where stored / managed | Lifetime | Verifier | What it protects |
|---|---|---|---|---|---|
| Out-of-tree and in-tree `.ko` modules | `ask-persistent-keys/signing_key.pem` (RSA + SHA-512) and `board/mok/MOK.pem` (`CN = VyOS LS1046A Secure Boot CA`, RSA-4096, `sha256WithRSAEncryption`) | Public cert in `board/mok/MOK.pem`; private key in CI secret `MOK_KEY` (copied to `board/mok/MOK.key` at build) | `MOK.pem`: 2026-03-20 to 2126-02-24 (100 years). Persistent build key: per-build | Running Linux kernel (`CONFIG_MODULE_SIG_FORCE=y`, `CONFIG_SYSTEM_TRUSTED_KEYRING=y`) | Prevents loading unsigned or tampered kernel modules after boot |
| ISO images (`*.iso`) | `minisign` Ed25519 (public key ID `982AD6F93125C828`) | Public key in `data/vyos-ls1046a.minisign.pub`; private key in CI secret `MINISIGN_PRIVATE_KEY` | Indefinite (rotated manually by replacing pubkey + CI secret) | VyOS `add system image` (`minisign -Vm`) and operator host verification | Integrity and authenticity of downloaded ISO images before installation |
| Release manifests (`*.release-manifest.json`) | Same `minisign` Ed25519 key (`982AD6F93125C828`) | Same as ISO | Same as ISO | CI (`bin/ci-build-iso.sh`) and operator verification | Integrity of package/kernel/crypto provenance records |
| Boot loader to kernel (`Image`, `initrd.img`, `.dtb`) | None (unverified `ext4load` + `booti` via `/boot/vyos.env`) | N/A | N/A | None on U-Boot path | Not cryptographically verified at boot |

## U-Boot verification path on LS1046A

The LS1046A board boots directly from QSPI NOR U-Boot using `vyos.env` to load an uncompressed kernel `Image`, `initrd.img`, and `.dtb` from `/boot/<image>/` on eMMC or USB via `booti`.

- There is no UEFI shim / MOK enrollment path on this board; `board/mok/MOK.pem` is embedded only into the Linux kernel's `SYSTEM_TRUSTED_KEYS` keyring for `MODULE_SIG_FORCE`.
- U-Boot on the board does not boot signed FIT images and does not enforce NXP Trust Architecture / Code Signing Tool (CST) / HAB secure boot.
- No post-quantum signature verifier (ML-DSA, LMS, or XMSS) exists in the shipped U-Boot binary.

## Go / No-Go recommendation

### Boot chain (U-Boot / FIT / CST): **NO-GO**

Do not propose or implement a dual-signature boot-chain scheme today. No verifier exists on the LS1046A U-Boot path, and introducing verified FIT boot or NXP CST fuse programming would require custom U-Boot builds, recovery validation, and explicit operator approval.

### Kernel module signing (`trixie` / Linux 7.4+): **DEFERRED GO (post-qualification, operator approval required)**

Linux 7.4-rc6 already includes `CONFIG_MODULE_SIG_KEY_TYPE_MLDSA_65` / `_87` and `CONFIG_CRYPTO_MLDSA`, and the `trixie` builder ships OpenSSL `3.5.9` (`CONFIG_OPENSSL_SUPPORTS_ML_DSA=y`). Because the running kernel is both the builder-controlled signer and the runtime verifier, module signing can migrate to ML-DSA-65 or ML-DSA-87 on `trixie` without touching U-Boot. Prerequisites before any change:

1. Generate a separate ML-DSA module-signing key (keep `MOK.pem` intact for `rolling` / 6.18 compatibility).
2. Test `CONFIG_MODULE_SIG_KEY_TYPE_MLDSA_65=y` and `CONFIG_PKCS7_WAIVE_AUTHATTRS_REJECTION_FOR_MLDSA=y` in a full `trixie` CI build covering all out-of-tree modules (`ask.ko`, `jool`, `accel-ppp`, `ipt_NETFLOW`).
3. Verify cold-boot module loading under `CONFIG_MODULE_SIG_FORCE=y` on a DUT.

### ISO and manifest signing (`minisign` + ML-DSA dual signature): **FUTURE GO (once both channels ship OpenSSL 3.5+)**

Authenticity (signing) is not vulnerable to harvest-now-decrypt-later; an attacker would need a cryptographically relevant quantum computer at the moment of image delivery to forge an Ed25519 `minisign` signature. Dual-signing ISOs and release manifests (keeping `.minisig` for existing `add system image` clients and adding a detached `.mldsa.sig` verified via `openssl pkeyutl -verify`) is low-risk and requires no U-Boot changes, but should wait until both active channels ship OpenSSL 3.5+ so the verifier is present in the installed OS.
