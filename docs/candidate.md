# Joinery 0.1.0rc2 • private candidate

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

## RC2 follow-up

The original RC1 and RC2 archives remain separate historical receipts. Before independent review fixes, the regrouped commit 48f1f7b9a70d7e779dfba43a79c1daa102f58010 reproduced the tree of RC2 commit 13f62e1206d0ac628d9c196c56078bcfafda94ac. Use the current draft head for new acceptance runs. The UI package is unchanged at 0.1.0-rc.1. Re-run the packaged browser drill with Python Playwright, Chromium at /usr/bin/chromium, curl, Docker, a free loopback port 18200 and a locally built image. The installer is Linux-specific and uses a random volume ownership label.

```sh
python scripts/browser_acceptance.py "$(docker image inspect --format '{{.Id}}' joinery-ref:smoke)"
```

Use the image of the checkout under test. The drill installs onto a new disposable volume, rejects a second install, checks setup permissions and disabled MCP, recreates the instance with opt-in, claims the owner through the UI and submits proposals through the installed agent CLI. A human approves one and rejects a second after credential rotation invalidates it. It tests revocation and the offline doctor, then removes its synthetic container and volume. Keep the browser host isolated. No real credentials are needed.

TLS tests require OpenSSL to make ephemeral certificates. Only the DNS answers and numeric destination routing are substituted. The socket connects exclusively to loopback with real certificate and hostname verification. No external sites are used. The queue worker processes one private integrity check per invocation. Polling and production worker supervision remain application responsibilities.

## Review follow-ups before wider adoption

These items track the independent reviews of the four milestone drafts. Recheck the list at the exact candidate revision. The release threat-model review remains pending. Include the scope of deployment, residual risks, mitigations and test references in that review.

- **J3**. Replace raw SDK validation responses with bounded protocol errors. Check malformed envelopes for reflected private input. Require a non-null revision in discovery for operations that need it and exercise omitted and null values. Reject oversized CLI input before parsing a truncated prefix.
- **J4**. Enforce an overall fetch deadline including DNS and all redirects. Reject unsupported image previews before filesystem writes and verify dry runs leave no files. Describe raw uploads and WebP downloads in OpenAPI and regenerate the typed client.
- **J5**. Rebuild FTS segments during snapshot sanitization and check for deleted terms in the archive bytes. Restore clears replay receipts, so reconcile previous commands before retrying a create. Exercise that case after login and evaluate retaining unexpired non-sensitive receipts. Check license declarations against an inventory and verify notices. Exercise the packaged React wizard and lightbox in a browser, including focus, credential dismissal and URL cleanup.
- **J6**. Retain and compare wheel digests across wheel-check, image installation and packaging. Validate the extracted UI package in a fresh consumer and record its digest. Run the hardware and client gates listed above separately.
