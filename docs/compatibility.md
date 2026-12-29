# J7 compatibility at two consumer drafts

**Pre-release.** Both drafts passed functional qualification with the same inputs. Both dependency audits failed. A passing Joinery build alone does not clear either audit. These receipts describe the pinned revisions, not future commits or a household deployment.

## Reproducible inputs

[Joinery 3552dc1](https://github.com/Elemental-Development-Engineering/Joinery/commit/3552dc137aafcb4a2cda0e4a62cae516072ee4d4) is the merged source. Its tree matches reviewed head `93c72fbc89652e2eb6e431479c05c29ff437dc73`. Both consumers commit a `joinery.sha256` manifest. At either checkout, run `sha256sum -c joinery.sha256` from its root before installing.

| Private input | SHA-256 of the vendored file |
|---|---|
| `elemental_joinery-0.1.0rc2-py3-none-any.whl` | `885fc25d699a04b15e04c121c3bcaeea0d650b5b232e9acc3ec4a1f0b3350aed` |
| `elemental-joinery-ui-0.1.0-rc.1.tgz` | `a905705de4f55c737d89b769d64616294021529e254e0b77ec44037d15e5e081` |

| Consumer and evidence | Packaging and behavior at the tested head | Outstanding |
|---|---|---|
| [Slipcase #5](https://github.com/Elemental-Development-Engineering/Slipcase/pull/5) · [0b208cfe8280c9729b9b766ac8b9325a5e21d31b](https://github.com/Elemental-Development-Engineering/Slipcase/tree/0b208cfe8280c9729b9b766ac8b9325a5e21d31b) | Embedded Python, pnpm UI. [CI](https://github.com/Elemental-Development-Engineering/Slipcase/actions/runs/52449514252) passed 11 of 12 jobs. Functional coverage included 4,591 tests, catalog search, barcode resolution, denied holding write, review, authenticated media and recovery. | [Dependency audit](https://github.com/Elemental-Development-Engineering/Slipcase/actions/runs/52449514252/job/162252091143) failed. Draft. |
| [Corkboard #1](https://github.com/Elemental-Development-Engineering/Corkboard/pull/1) · [2884b29fdda8fd2e13716d822d482019a65c3419](https://github.com/Elemental-Development-Engineering/Corkboard/tree/2884b29fdda8fd2e13716d822d482019a65c3419) | Installed Python dependency, npm UI. [Functional CI](https://github.com/Elemental-Development-Engineering/Corkboard/actions/runs/52470282667/job/162320028248) passed. Separate member account, board and pin creation, replay, rejection of proposed removal, scoped search/export, same-origin sanitized media and fresh restore passed. Responsive browser checks observed no automatic outbound retrieval. | [Audit](https://github.com/Elemental-Development-Engineering/Corkboard/actions/runs/52470282667/job/162320027879) failed. Draft. Garage browser and automated container drill were not run there. |

The linked PRs record independent synthetic rootless Docker installs and actual Hermes Agent 1.0.4 runtime interoperability over Streamable HTTP (client Python 3.14.9, MCP SDK 2.3.0). They tested scoped access and revocation, including 401 for old credentials and working fresh access after restore. The Corkboard host lacked Chromium. Hosted and cloud browser checks are separate evidence. No persistent agent registration, model orchestration or production deployment is implied.

The [Slipcase baseline](baseline/slipcase-inventory.md) predates adoption. A synthetic archive from `b903a064e1e26749be7a617ae450414f7482ae6d` restored independently into that prior build and the draft. Both retained the ISBN, holding and cover variants. This verifies a rollback using the prior archive. It does not establish that older code can read every future archive.

## Change policy

[Consumer contracts](consumer-contracts.md) lists the protected behavior and extension recipes. Freeze means preserve that specific import path, call shape, persisted representation or observable behavior for the pinned users during stabilization. It is a limited compatibility commitment inside 0.x. Even a single dependent consumer warrants a migration plan. Keep private helpers internal and experimental features opt-in. Do not remove an export solely because it lacks a direct import.

For an intentional change, identify affected rows, add a failing fixture for the old input, document any transition and rollback, and test both packaging modes before changing pins. Review the changelog, dependency declarations, package contents, hashes, notices and clean installs. Record exact commits, checks, artifacts and skipped gates. Never infer matching bytes from a version label.

## Release qualification

- [x] Pin both consumer source revisions and compare the actual wheel and UI hashes. Record functional, access-control, recovery and independent runtime receipts above.
- [ ] Resolve [CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) without a waiver. Pillow 13.0.0 is locked. On 2026-12-29 the anticipated 13.1.0 was absent from PyPI. Verify an official corrected release and advisory before selecting it. Joinery's images extra and dev constraint allow Pillow 13.x. Re-lock and audit Joinery's dev and web/images environments including `uv.lock` and `requirements-web.lock`. Re-run both consumers' independent audits, functional CI, image and restore checks. Keep both Joinery artifacts pinned for a Pillow-only correction unless a demonstrated incompatibility requires new builds.
- [ ] Verify the exact resulting consumer heads and owner decisions before release. Record the release threat model and mitigations, distribution SBOMs, native codec notices and license review. Joinery CI's dependency count is not an audit.
- [ ] Qualify ARM64 on target hardware, peak memory with two concurrent 40 MP decodes and HEIC fixtures if that extra is enabled. Review keyboard, focus and assistive technology against the packaged UI.
- [ ] Keep remote retrieval disabled until explicit authorization, egress isolation, IPv6 site-local denial, and a total deadline covering DNS, redirects and response streaming are proven. Retest private and mixed answers, rebinding, redirect limits and slow responses.
- [ ] Separately authorize and test private household HTTPS, trusted proxy settings, secure cookies, backup and recovery before any household rollout. Keep this distinct from isolated rootless and SDK checks.

See [candidate procedures](candidate.md) for reproduction and remaining operational follow-ups. Passing these checks does not publish a package or authorize a deployment.
