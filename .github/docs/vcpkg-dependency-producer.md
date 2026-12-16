# Dependency producer candidate

Builds real vcpkg packages for Windows x64, Linux x64 and Android arm64. Source and vcpkg pins are workflow-owned; branch outputs are candidates only. Cold write-only native package cache, no shared bootstrap cache, no personalization or signing keys. Build jobs cannot issue attestations; separate hosted jobs attest the exact same-run artifact. Runner/toolchain variation can cause ABI misses.

Temporary Actions artifacts have 30-day retention; durable storage is a separately approved immutable GitHub release for a signed `vcpkg-deps-*` tag. The workflow never publishes releases or grants contents-write rights. Follow [production consumer approval procedure](vcpkg-production-consumer.md); verify each tag-run artifact and publish it as an immutable release only after review. Branch-run artifacts are never authorized. Keep the existing signed client workflow tags unchanged.
