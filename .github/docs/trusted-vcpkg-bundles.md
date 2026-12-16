# Trusted vcpkg dependency bundles (Issue #32)

## Decision

Use native vcpkg ABI-keyed ZIP packages, not an installed tree, Cargo target, or client output. The outer bundle is a ZIP_STORED archive containing only `<first-two-hex>/<64-hex-ABI>.zip` entries. The measured maximum for the three platforms was 100 MiB; cap the initial implementation at 512 MiB and 256 packages.

Transport candidates: GitHub Actions artifacts (bounded retention; convenient first experiment), immutable release assets or GHCR (durable distribution, separate lifecycle). Transport is not the trust authority. Do not restore production packages from shared Actions cache. A signed workflow tag must authorize the bundle digest, approved producer workflow commit/tag and source/platform mapping. GitHub artifact attestations (Sigstore) additionally bind the bundle to the approved producer. This repository is public and supports attestations.

## Producer / consumer contract

- Producer is independently approved, runs on GitHub-hosted runners from an immutable tag, checks out a pinned source SHA, pinned vcpkg, overlays and toolchain. Build cold with no existing binary cache. No client payload, signing key or personalized files. Publish only native package archives and attest their outer bundle. No PR run or unapproved tag is trusted, even if it can generate its own attestation.
- Consumer uses only a workflow-owned policy from the signed client workflow tag, never values from DFP1 or mutable metadata returned with the archive. Policy binds source SHA, platform, approved producer ref and SHA, expected bundle digest. Verify both digest and GitHub attestation (repository, signer workflow path, signer/source SHA, source tag, hosted runner) before creating any package files.
- Restore into a fresh private runner-temp directory. Use `VCPKG_BINARY_SOURCES=clear;files,<verified-directory>,read`. vcpkg calculates actual ABI compatibility; misses build from source without writing back. On missing/rejected bundle use `clear` and rebuild cleanly. Never silently reuse an unverified directory.
- Do not use shared Rust target / executable caches or vcpkg bootstrap cache for published builds unless separately proven and authorized. No runtime cache credentials exported to build steps.

## Current implementation boundary

The helper in this PR verifies an approved digest and attestation, strictly validates outer archive entries and extracts only opaque package ZIP files into a fresh directory. Verification and extraction use the same bounded private snapshot; callers must provide a private runner-temp parent and run before untrusted code. It does not publish bundles, select a trusted policy, or modify any client producer. Unit tests mock the external gh verification command to exercise archive validation and fail-closed paths. The separate real attestation regression runs on pushes to the dedicated experiment branch or on a dedicated test tag, with a synthetic package bundle and no client data. Only synthetic fixture issuer jobs receive attestation-write and OIDC permissions. Independent hosted Linux and Windows consumers use the actual gh verifier to check exact repository, signer workflow, commit and ref, reject wrong identities and tampering (even with a recomputed digest), and reject a branch-attested bundle under the production tag policy. Full positive production restore is exercised only when the test runs from a tag. The synthetic expected digest comes from a sibling job for this test only; never use this as a production approval mechanism. Real vcpkg restores, source/platform mismatch, changed ABI and end-to-end cold fallback still need integration. Do not approve a new production tag before these checks.

References: https://github.com/rustdesk/rustdesk/pull/17299 ; https://github.com/rustdesk/rustdesk/pull/17300 ; https://cli.github.com/manual/gh_attestation_verify ; https://learn.microsoft.com/en-us/vcpkg/reference/binarycaching ; benchmark https://github.com/bashrusakh/rustdesk/actions/runs/49839057251 .

## Adversarial acceptance

The mandatory S01–S16 matrix is tracked in Issue #32 §6. The verifier regression adds bounded attestation timeout, noncanonical paths, archive limits, malformed/truncated archive, CRC failure after a first valid package, interrupted extraction and independent concurrent destinations. Genuine attestation integration additionally verifies a second approved-signer artifact and an actual different reusable workflow signer; rejects digest rotation/replay and unauthorized provenance. These synthetic checks do not replace real producer/consumer validation: S01, S03, S08–S09, S11–S16 require end-to-end evidence where applicable. No production trust or cache write permissions are granted to the experiment.
