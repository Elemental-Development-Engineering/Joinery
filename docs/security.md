# Joinery Security Model & Threat Matrix

All personal agents are treated as untrusted clients using human-sponsored, revocable, narrowly scoped credentials. Humans and agents share the same domain command/query boundary.

| Threat | Mitigation | Required test milestone |
|---|---|---|
| Token/ACL bypass or stale sponsor grants | Per-request scope intersection, ACL before pagination/counts | J2 / J3 / J4 |
| Concurrent duplicate mutation | Scoped idempotency key + canonical fingerprint | J2 |
| Proposal self-approval / race | Server-side review policy, atomic approve transaction | J2 |
| Unauthorized route access | Deny-by-default auth seams; explicit health-only anonymous routes | J1 / J2 |
| Second server on same SQLite DB | `InstanceLock` advisory file lock on data dir | J1 |
| Path traversal / symlink escape | Generated storage keys, resolved-path containment checks | J1 / J4 |
| SSRF / DNS rebinding / redirect abuse | DNS pinning, private-IP block, no cookies/proxy leakage, bounded decode | J4 |
| Image decompression bomb | Format sniff, pixel/byte cap, bounded decode concurrency, EXIF strip | J4 |
| Incomplete / corrupt backup | Maintenance gate, online SQLite snapshot, checksums, isolated restore | J5 |
| Supply-chain drift | Locked dependencies, wheel install verification, MIT/LGPL notice checks | J1 / J5 |
