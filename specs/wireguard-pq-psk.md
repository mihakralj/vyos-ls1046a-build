# WireGuard Pre-Shared Key Policy (Post-Quantum Protection)

## Threat model

WireGuard's Noise_IKpsk2 handshake derives ephemeral session keys from Curve25519 Diffie-Hellman exchanges. A cryptographically relevant quantum computer running Shor's algorithm could recover the Curve25519 shared secrets from recorded handshakes ("harvest now, decrypt later") and decrypt captured transport traffic retroactively.

Adding a 256-bit symmetric `preshared-key` mixes an independent secret into the Noise chaining key during every handshake (WireGuard whitepaper, section 5.4). Symmetric ChaCha20-Poly1305 and BLAKE2s retain at least 128 bits of post-quantum security against Grover's algorithm, so a unique, high-entropy pre-shared key protects recorded WireGuard sessions against retroactive quantum decryption.

## Key generation and distribution

Generate a distinct 32-byte base64 pre-shared key for every peer pair. Do not reuse a pre-shared key across peers or tunnels, and do not transfer the key over the unprotected tunnel itself.

```
generate wireguard preshared-key
```

Or on a Linux peer with `wireguard-tools`:

```bash
wg genpsk
```

Exchange the key out of band (for example over an SSH session using `mlkem768x25519-sha256` or physical/offline media), and rotate it on the same schedule as peer credentials or immediately if either endpoint is compromised.

## VyOS configuration

Assign the pre-shared key on each peer:

```
configure
set interfaces wireguard wg0 peer remote1 preshared-key '<base64-psk>'
commit
```

### Commit-time check and enforcement

VyOS Frontier (`data/vyos-1x-082-wireguard-psk-policy.patch`) checks every enabled peer on `interfaces wireguard <wgN>` at commit time:

- **Default (warning mode):** Any enabled peer without `preshared-key` commits with a warning noting that the Noise handshake is not post-quantum resistant. Existing configurations continue to commit and boot without breaking.
- **Strict enforcement:** Enable `require-preshared-key` on the interface to reject commits that contain any enabled peer missing a `preshared-key`:

```
configure
set interfaces wireguard wg0 require-preshared-key
commit
```

Disabled peers (`set interfaces wireguard wg0 peer <name> disable`) are skipped by both the warning and the strict check.

## WGFP hardware fast-path interaction

The LS1046A WireGuard fast path (`wgfp`) operates on the established symmetric transport keys (ChaCha20-Poly1305) after the kernel's Noise handshake completes. Because the pre-shared key is mixed only into the handshake chaining key, the transport framing, key format, and WGFP offload path are identical with or without a pre-shared key. Board drift and soak verification with a pre-shared key is tracked under `T-FR-PQ3` / `T-FR-K4`.
