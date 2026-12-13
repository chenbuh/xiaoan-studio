# Security Policy

## Cryptographic Storage & Authentication

- **Zero Plaintext Secrets on Frontend**: User API keys are never persisted in browser `localStorage`/`IndexedDB` in multi-user mode or exposed in API responses (only masked `key_hint` values are returned).
- **No Weak Password Hashes (Zero MD5)**: Password hashes use **Argon2id** (`memory_cost=65536`, `time_cost=3`, `parallelism=2`) with server-side HMAC-SHA256 Pepper pre-binding (falling back to **scrypt** `N=32768, r=8, p=1`). Session tokens, CSRF tokens, and single-use SVG captchas use HMAC-SHA256.
- **Encrypted Key Vault**: User API keys are encrypted at rest with **AES-256-GCM**, per-record random salts, **HKDF-SHA256**, and `user_id:connection_id` AAD binding.
- **Anti-Scraping & Anti-Replay**: Protected by `HttpOnly` + `SameSite=Lax` cookies, CSRF tokens, `Origin`/`Sec-Fetch-Site` validation (including blocking cross-site API GET requests), `X-Request-Timestamp` replay windows, `/robots.txt` (`Disallow: /`), `X-Robots-Tag: noindex, nofollow, noarchive`, scanner probe & scanner UA blocking (`403`), and disabled production sourcemaps.
- **Post-Login Tenant Isolation & Anti-Enumeration**: Authenticated users are strictly bound by server-side session `user_id` across connections, gallery assets, jobs, agent sessions, and pending/rejected prompt submissions (while approved public prompt library cards display contributor attribution); host CLI discovery/execution is locked down for non-admin/public-proxy users; private media disables proxy caching (`Cache-Control: private, no-store`, `Vary: Cookie`), absolute server paths are stripped, and repeated `404`/`403` enumeration attempts trigger automatic `429` circuit-breaking and audit logging.

See [docs/auth-admin-security.md](docs/auth-admin-security.md) for the complete security architecture.

## API keys

Never include an API key in an issue, pull request, log, screenshot, prompt, or committed file. Revoke and rotate a key immediately if it is exposed.

## Reporting a vulnerability

Do not open a public issue for a vulnerability that could expose credentials or user data. Report it privately through GitHub Security Advisories for this repository.

Include the affected version, reproduction steps, and impact. Do not include real user credentials or data.
