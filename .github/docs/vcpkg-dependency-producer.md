# Dependency producer candidate

This workflow produces real vcpkg packages for Windows x64, Linux x64 and Android arm64. It does not publish releases or enable any existing client producer to consume them.

- Source SHA `b1af662d0b43fd238b9379dc3934642d0b970bea` and vcpkg commit `9e593bb18ea69cc5095e012465dcd675a822ed0d` are workflow-owned, not dispatch inputs. Compiler/NDK settings are aligned with the current producer; hosted runner images and apt dependencies can vary, so ABI matches must still be measured. No claim of reproducible toolchains.
- Build uses a fresh runner and write-only native vcpkg binary cache, with bootstrap Actions cache disabled. No personalized data or client signing keys. The compile job does not receive OIDC or attestation-write permission.
- A separate hosted job downloads the exact current-run artifact, issues provenance and publishes the candidate for 30 days. The branch-run attestations are **not** authorized by the production verifier. Even a tag-run candidate is not approved until its digest and identity are pinned in reviewed consumer policy.
- GitHub Actions artifacts are temporary transport for validation, not a durable release distribution decision. No use of mutable Actions cache. No automatic trust in job outputs, artifact metadata or published digests.
- The next integration gate is an independently approved tagged producer, read-only consumer, source/platform binding, actual ABI hits and cold fallback; no existing signed workflow tag is moved. Security acceptance S01–S16 remains mandatory.
