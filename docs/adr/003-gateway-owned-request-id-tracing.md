# ADR-003: Gateway-Owned Fail-Closed `X-Request-ID` Distributed Tracing

**Status:** Accepted

## Context
Users and operators need to trace any failed HTTP request across Frontend error toasts, Backend structured JSON logs, PostgreSQL `audit_logs`, `outbox_events`, `async_jobs`, `payment_ledger`, and background workers using a single correlation ID (`GET /api/admin/audit/trace/{request_id}`).

## Options Considered
1. **Trust client/browser-generated `X-Request-ID`:** Easy to implement, but allows malicious clients to spoof log correlation IDs, inject CRLF log-forging characters, or collide with another tenant's trace IDs.
2. **Always generate a new UUID inside the backend:** Secure, but breaks correlation with upstream Cloudflare/NGINX/ALB edge access logs.
3. **Gateway-Owned Fail-Closed Trust Model (Chosen):** Accept upstream correlation headers (`X-Request-ID`, `X-Correlation-ID`, `CF-Ray`, `X-Amzn-Trace-Id`) **only** when `TRUST_GATEWAY_REQUEST_ID=true` AND the TCP peer IP belongs to `TRUSTED_GATEWAY_IPS` (explicit IP/CIDR allowlist) AND the header matches `SAFE_REQUEST_ID_RE`; otherwise generate a fresh UUID4 in `RequestIdMiddleware`.

## Decision
`RequestIdMiddleware` binds `request_id` into Python `ContextVar`s + `request.state`, echoes the authoritative `X-Request-ID` on every response (including 4xx/5xx error JSON bodies via `UnhandledExceptionMiddleware` inside `CORSMiddleware` so CORS/OWASP headers are never dropped on 500s), and persists `request_id` in indexed columns across audit, outbox, async jobs, webhooks, ledger, and idempotency tables. The frontend never generates `X-Request-ID` — it strictly reads and displays the backend/gateway response header.

## Consequences
- **Positive:** Prevents log spoofing and CRLF log injection while preserving full edge-to-worker traceability in a single timeline drawer (`RequestTraceDrawer`).
- **Trade-offs:** Production deployments behind a reverse proxy must configure `TRUSTED_GATEWAY_IPS` accurately and strip untrusted browser `X-Request-ID` headers at the edge.
