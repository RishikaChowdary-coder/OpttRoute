# Security Audit

Audit scope is source inspection in `/tmp/OpttRoute-safe-work`; no runtime penetration test or live database check was performed.

## Controls found in source

- Passwords are stored as salted PBKDF2-HMAC-SHA256; legacy Argon2 hashes verify and are upgraded only after successful login.
- JWT access tokens are signed with HS256 and expire; each API request reloads the user and checks active state. Authorization uses the database role rather than trusting the JWT role claim.
- User provisioning is dispatcher-only. No public registration route was found.
- Dispatcher/hub-inspector, rider, and customer APIs use role dependencies. Customer tracking checks ownership; rider tasks/GPS/delivery/proof require the authenticated rider's current assignment. Proof read access is role/owner checked.
- API access uses SQLAlchemy expressions for application queries; no user-controlled SQL interpolation was found in API routes reviewed. Migration reflection uses expected table signatures and refuses schema drift.
- Proof upload enforces content type, byte limit, and JPEG/PNG signature, uses generated filenames, and resolves the storage path before access.
- GPS is accepted only from authenticated rider submissions. No GPS seed or fake tracker was found.
- CORS uses configured explicit origins, and login preflight middleware is present.
- `.env.example` contains placeholders; `.env`, uploads, local database files, node_modules and build output are ignored. No secret value was identified in tracked filenames/source review.

## Fixes made

- WebSocket credentials were previously sent as `?token=` and could be captured in request URLs/logs. Authentication now occurs in the first WebSocket data frame. WebSockets are bounded by a 10-second auth-frame timeout and JWT expiry. A test was added but not executed.
- The prior Compose file joined the external `optroute_default` network. It now uses a uniquely named QA project/database volume and a private project network so the QA API cannot resolve that old database service by default.
- PBKDF2 iteration values were accepted without an upper bound. Verification now rejects oversized/malformed encodings and unreasonable work factors. A test was added but not executed.
- Several idempotent replay paths returned success for a key used on a different task, actor, plan, proof, or recovery request. Conflicts now return 409; focused tests were added for delivery and finalization key reuse but not executed.
- Aware GPS timestamps were previously compared after forcibly replacing the timezone. Staleness calculation now converts aware values to UTC.
- Frontend now clears the session and returns to sign-in on authenticated HTTP 401 or WebSocket 4401 expiration, including proof-upload responses.

## Remaining security risks and verification gaps

1. **No login rate limiting or lockout is implemented.** Add rate limiting at a trusted gateway or API layer before external exposure.
2. **JWTs live in `sessionStorage`**, accessible to same-origin JavaScript. Use a strong CSP, avoid unsafe HTML, and consider a backend-for-frontend/HttpOnly-cookie design for a broader production security review.
3. **WebSocket broadcasts are process-local.** Multi-worker instances will not share events and role revocation does not close a socket until token expiry. Use shared pub/sub and revocation/session policy before horizontal scaling.
4. **Default configuration is development-oriented.** Production must set a unique secret, `APP_ENV=production`, exact CORS origins, TLS/database TLS, private durable proof storage, secure backups and restricted network access. The QA Compose file no longer joins the old external `optroute_default` network; it creates its own named PostgreSQL volume and binds the API on localhost port 18000. Use it only as a disposable local stack.
5. **Proof external references are metadata only.** The system does not verify external provider URLs or retrieve external content. Local disk storage is not shared/durable across replicas.
6. **No dependency audit, SAST, DAST, browser XSS assessment, token revocation test, or runtime authorization matrix was executed.**
7. **Hub inspector privileges need business confirmation.** Several manager endpoints are shared with dispatcher; only selected operations are dispatcher-only.
8. **Operational identifiers and customer data in logs/monitoring require deployment-specific redaction controls.** No structured production logging/retention policy is implemented here.

## Decision

Source has baseline authentication, role checks and data ownership controls, with the concrete replay and WebSocket issues above fixed. Security is not independently verified; no production security approval is implied. Do not deploy before all runtime checks and remaining controls are addressed.
