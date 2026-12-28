# Joinery J2-A Authentication & Setup Contract

- **First-run claim:** While `users` is empty, startup issues a single-use expiring Crockford base32 code (`XXXX-XXXX-XXXX`, SHA-256 stored in memory, plain code written to `<data_dir>/locks/setup-code.txt` mode `0600`).
  - `GET /api/v1/setup` returns `{"setup_required": bool}` (never discloses the code).
  - `POST /api/v1/setup` requires matching `Origin`, checks rate limit, verifies setup code in constant time, enforces username/display-name/password policy (12–256 chars), atomically claims owner (`BEGIN IMMEDIATE`), discards and unlinks the setup code file, and sets an `HttpOnly` session cookie.
- **Passwords:** Argon2id PHC strings via `argon2-cffi` (concurrency-bounded). Unknown/disabled accounts burn `dummy_verify()` and return the same generic `401 UNAUTHENTICATED` message.
- **Sessions & CSRF:** Server-side CSPRNG session token stored as SHA-256 hash; fresh session issued on every login (previous session cookie revoked to prevent fixation). `POST` mutations require matching `Origin` and `X-CSRF-Token` header (`403 CSRF_FAILED`).
- **Host/Origin/Proxy:** `HostPolicy` enforces allowed `Host` headers (`400 HOST_NOT_ALLOWED`). `X-Forwarded-Host` and `X-Forwarded-Proto` are honored **only** when the peer IP matches `trusted_proxies`.
- **Rate limiting:** Bounded in-memory `SlidingWindowLimiter` (`MAX_KEYS = 10_000`) returns `429 RATE_LIMITED` with `Retry-After`.
- **No defaults/external deps:** Zero default passwords, no anonymous admin access, no external identity provider.
