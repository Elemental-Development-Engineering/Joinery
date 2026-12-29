# Joinery 0.1.0rc1 • private candidate

This is a review candidate. No publication, consumer changes or operational adoption are authorized by this document. Keep the exact commit, both packaged artifacts, SHA256SUMS and test receipt together. Checksums identify local outputs and provide no signature or provenance guarantee.

## Build and acceptance

Use Python 3.12, uv, npm and a local Linux Docker host. From a clean checkout run the following. Use a new absolute output directory.

```sh
uv sync --locked
make lint typecheck test wheel-check
make container-smoke
sh scripts/package.sh /tmp/joinery-rc
PYTHONPATH=examples/reference-app/src uv run python scripts/benchmark.py
```

The smoke image installs requirements-web.lock and the wheel with no dependency resolution, runs pip check and imports the SDK. Supply JOINERY_BUILD_CA only for a private build CA bundle, mounted via BuildKit without persisting the file. Smoke uses disposable local data, checks the disabled endpoint, recreates the container with MCP enabled, and invokes the installed CLI with fresh clients. The recovery test exercises live snapshot, inert credentials, media, fresh login, reissuance and fault boundaries. See [recovery](restore.md), [tools](application-contracts.md) and [media](media.md).

The optional local installer accepts an existing full image ID and unused joinery-prefixed volume name. It binds only loopback for local HTTP and reports the private setup path. Retrieve the code privately and never log it. For multiarch OCI output use scripts/build-architectures.sh on a configured builder. Do not treat an amd64 result as arm64 evidence.

## Integration sequence after approval

1. Malcador verifies the commit and both artifact digests independently in a disposable rootless environment. Test a real Hermes client against a newly issued restricted bearer. Verify scoped discovery, hidden records, direct create, proposal review through a separate human, search visibility after approval, revocation, restart, second-process refusal and the recovery drill. Record versions and redacted results.
2. Re-run Slipcase S0 baseline and inventory on the selected consumer revision. Keep old wire names, token validation, commands, migration history, media layout and archive adapters intact. Test the synthetic old archive in both upgrade and rollback directions before switching any implementation. Adopt one adapter at a time. Preserve existing CLI exit codes and catalog tool names.
3. Start Corkboard separately with its ACL design and app-owned migrations. Use opaque memberships for shared content and keep all network actions opt-in. Neither app should import the reference application.
4. Treat exported joinery submodules as provisional 0.x interfaces. Pin exact package hashes. Reference routes, schemas and migrations are examples. Internal underscore helpers are private. The UI tarball accepts React as a peer and contains no CDN dependency.

## Remaining acceptance

Hosted CI on the actual PR, real Hermes/rootless hardware, arm64, assistive-technology review, peak memory on two simultaneous 40 MP decodes, HEIC fixtures and native-library notices remain separate checks. The benchmark reports synthetic TestClient times and process RSS. The license inventory detects missing declarations for installed runtime distributions and UI dependencies. It does not replace legal review, a vulnerability audit, or base-image scanning. The optional HEIC extra is outside the default runtime SBOM. Consumer authorization callbacks, job polling and scheduling, retention, encrypted storage, egress controls, DNS deadlines and fault recovery remain deployment responsibilities. Never expose an archive restore or raw digest lookup as an agent tool.
