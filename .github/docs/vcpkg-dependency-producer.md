# Native dependency producer

Builds cold native vcpkg packages for Windows x64, Linux x64 and Android arm64 using pinned workflow-owned source/vcpkg/toolchain inputs. Build jobs have no signing or publishing rights; separate hosted jobs attest the exact same-run artifacts. No client data or mutable Actions cache. Runner variation may cause ABI misses.

Branch runs only create candidates. A protected `vcpkg-deps-*` tag run can publish the three verified bundles in a separate non-latest release and print proposed policy records. Publication is not authorization: the normal reviewed client workflow policy pins the digest and producer identity. No external service, separate policy branch or automatic generation manager. Refresh only when measured ABI misses/dependency or toolchain changes warrant it. See [production consumer](vcpkg-production-consumer.md).
