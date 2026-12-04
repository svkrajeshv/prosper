# Prosper API contract

This document fixes the contract between the Python backend and the new React web
app (and, later, the React Native Android app). The machine-readable version is
[openapi.yaml](./openapi.yaml); generate the typed TypeScript client from it.

Status: **v1 implemented** (REST routes in `dashboard.py`, live stream still
pending, see section 5). Today's pages keep using the v0 routes below until the
React app replaces them; both versions share the same in-memory state.

## 1. Current routes (v0)

All routes live in `dashboard.py` (Flask, port 8050). Every route except the
sign-in pages (`/login`, `/forgot`, `/reset`) needs a signed-in session cookie
(`prosper_session`); without one APIs answer 401 and pages redirect to `/login`.
While the default password is still in use, APIs answer 403 until it is changed.
Cross-site writes are rejected.

| Method | Path | Request | Response today |
|---|---|---|---|
| GET | `/` | - | HTML: main dashboard with embedded sub-views |
| GET | `/positions`, `/pnl`, `/paper`, `/settings` | - | HTML pages |
| GET | `/sound_alert.js` | - | JavaScript |
| GET | `/api/state` | - | JSON snapshot (`State` in the spec) |
| GET | `/api/history?days=N` | `days` 1-100 | JSON `{days, trades}` from `trade_history.db` |
| GET | `/api/logs?date=YYYY-MM-DD` | optional date | JSON `{days, date, text, truncated}`; 404 / 503 as JSON |
| POST | `/api/logs/delete` | `{}` | JSON `{deleted}` |
| POST | `/api/settings` | `{key: value, ...}` | text `ok` or `Invalid value for: a, b` (always 200) |
| POST | `/api/watch` | `{action, symbol, ...}` | text `ok` or a message (always 200) |
| POST | `/api/paper` | `{action: reset}` or `{action: squareoff, key?}` | text `ok` |
| WS | `ws://127.0.0.1:8051/ws` | - | full `State` JSON on connect and on every change (local only) |

The pause / resume feature (`POST /api/run`) was removed: the engine always runs.

`/api/watch` actions: `add` (`symbol`, `exchange`, `timeframe`), `remove`,
`toggle`, `lots` (`lots`), `tf` (`timeframe`), `risk` (`field` = `sl`/`tgt`/
`trail`/`trail_tgt`, `value`, blank = default).

Payload shapes were captured from a live demo-mode run, not only read from the
code; the read schemas in `openapi.yaml` match them exactly.

## 2. Problems the new contract fixes

Found while probing the v0 routes:

1. **Failures look like success.** Write routes return HTTP 200 with plain text,
   so `"Invalid value for: poll_seconds"` and `"ok"` are indistinguishable without
   parsing the message.
2. **Partial updates.** `/api/settings` applies the valid keys and skips the bad
   ones, leaving settings half-changed.
3. **Silent no-ops.** Unknown actions and unknown symbols on `/api/watch` and
   `/api/paper` return `ok`.
4. **Crashes on bad input.** A missing field (e.g. `POST /api/watch {}`) returns
   500 with a Python `KeyError` message.
5. **One RPC route per area.** `action` fields hide what each call does, so the
   routes cannot be documented, typed or authorised individually.
6. **Hidden dependencies.** The timeframe list is injected into the HTML page;
   a separate client has no way to fetch it.
7. **Live updates are local only.** The WebSocket listens on a second port bound
   to `127.0.0.1`, so it is disabled on Azure and unreachable from a phone.

## 3. v1 design rules

- Base path `/api/v1`. Resource-style routes; one route = one operation.
- JSON only. Correct status codes: 200/201/204 on success, 404 unknown item,
  409 duplicate, 422 invalid input, 401 login required, 503 feature not ready.
- Errors are `application/problem+json` (RFC 9457) with a per-field `errors` map,
  e.g. `{"title":"Invalid settings","status":422,"errors":{"poll_seconds":"must be a number"}}`.
- Writes are all-or-nothing and return the updated resource, so the client does
  not need a second request to refresh.
- Unknown fields are rejected (422). Time settings accept `H:M` or empty (= off)
  and are stored as `HH:MM`; `poll_seconds` below 0.2 is raised to 0.2.
- **Read payloads are unchanged** from v0 (same field names and nesting). The React
  app can be built against today's data, and the server change stays small.
  Settings keys keep their names because they are persisted in `dashboard_state.json`.
- Times stay as IST strings (`HH:MM:SS`, `YYYY-MM-DD HH:MM:SS`). Moving to ISO 8601
  with offset is deferred to the backend split (step 3) and would be a v2 change.
- Fields marked *Internal* in the spec (`prem0`, `spot0`, `high`, `ex`, `tok`,
  `limit_px`) are engine bookkeeping. Clients must not depend on them; they will be
  dropped from responses in step 3.

## 4. v0 to v1 mapping

| v0 call | v1 call |
|---|---|
| `GET /api/state` | `GET /api/v1/state` (also `/settings`, `/watchlist`, `/alerts`, `/paper`, `/engine` for single parts) |
| *(timeframes embedded in HTML)* | `GET /api/v1/meta` |
| `POST /api/settings {k: v}` | `PATCH /api/v1/settings {k: v}` |
| `POST /api/watch {action: add}` | `POST /api/v1/watchlist` |
| `POST /api/watch {action: remove}` | `DELETE /api/v1/watchlist/{symbol}` |
| `POST /api/watch {action: toggle}` | `PATCH /api/v1/watchlist/{symbol} {enabled}` (explicit value, not a toggle) |
| `POST /api/watch {action: lots}` | `PATCH /api/v1/watchlist/{symbol} {lots}` |
| `POST /api/watch {action: tf}` | `PATCH /api/v1/watchlist/{symbol} {timeframe}` |
| `POST /api/watch {action: risk, field, value}` | `PATCH /api/v1/watchlist/{symbol} {sl \| tgt \| trail \| trail_tgt: number \| null}` |
| `POST /api/paper {action: squareoff, key}` | `POST /api/v1/paper/positions/{key}/close` (key URL-encoded, e.g. `NIFTY%7C5m`) |
| `POST /api/paper {action: squareoff}` | `POST /api/v1/paper/close-all` |
| `POST /api/paper {action: reset}` | `POST /api/v1/paper/reset` |
| `GET /api/history?days=` | `GET /api/v1/history?days=` |
| `GET /api/logs?date=` | `GET /api/v1/logs?date=` |
| `POST /api/logs/delete` | `DELETE /api/v1/logs` |

The toggle becomes an explicit `enabled` value so a retried or duplicated request
cannot flip the symbol back.

## 5. Live updates (stream)

**Not implemented yet - planned for the backend split (step 3).** Until then,
clients poll `GET /api/v1/state` (every 3 s, as today's pages do when their
WebSocket is down). Locally, the existing port 8051 WebSocket still pushes the
same `State` payload.

Why it is deferred: on Azure the app runs one Gunicorn worker
(`WEB_CONCURRENCY=1`, see `DEPLOYMENT.md`) with App Service's default
synchronous worker type. A long-lived stream connection would occupy that only
worker and freeze every other request. FastAPI (ASGI) handles WebSockets
natively, so the stream is added there instead of patching the Flask server.

Planned design (OpenAPI does not describe WebSockets, so it is specified here):

- URL: `/api/v1/stream` on the **same host and port** as the API (`wss://` on
  Azure), so it works through App Service and from a phone, and uses the same login.
- Server to client only. Every message is a JSON envelope:

  ```json
  {"type": "state", "seq": 42, "data": { /* State, same as GET /api/v1/state */ }}
  ```

- On connect the server sends one `state` message immediately, then a new one
  only when the snapshot changes (checked every 0.5 s, as today).
- `seq` increases by one per message; a gap means the client should call
  `GET /api/v1/state`.
- Clients reconnect with backoff (1 s doubling to 30 s) and poll
  `GET /api/v1/state` every 3 s while disconnected, matching today's pages.
- Reserved message types for later steps: `alert` (single new alert, for push
  notifications) and `heartbeat`.

## 6. Security

- Local runs are bound to `127.0.0.1`. Local and Azure runs both use the same
  session-cookie login (single account, password hashed in `auth.json`, reset
  codes via the Telegram bot). Token login for the Android app is still step 3.
- Every v1 request other than GET is rejected with 403 when the browser reports
  it as cross-site (`Sec-Fetch-Site`) or its `Origin` is a different host. This
  stops other websites from using the signed-in browser session to change
  state (for example resetting the paper account). A React dev server on another
  port must therefore proxy API calls so they reach the backend as same-origin.
- Broker credentials, the TOTP secret and the Telegram token are never part of
  any response.

## 7. Rollout

1. Contract agreed (this document and `openapi.yaml`). **Done.**
2. `/api/v1` REST routes added to `dashboard.py` as thin adapters over the
   existing functions; v0 routes unchanged. Contract tests in `test_api_v1.py`
   validate real responses against `openapi.yaml` and check that every documented
   route is implemented. **Done.** The stream (section 5) moves to step 3.
3. Build the React app against `/api/v1` with a client generated from this spec.
   **In progress:** `frontend/` (Vite, React, TypeScript, Mantine, types from
   `openapi-typescript`) is served by Flask at `/app`; Dashboard and Positions
   are done, P&L, Settings and Logs still link to the classic UI.
4. When the React app replaces the old pages, remove the v0 routes and the
   port 8051 WebSocket.

## 8. Testing

```powershell
python -m pip install -r requirements-dev.txt
python -m unittest test_api_v1 test_appservice
```

`frontend/src/api/schema.d.ts` is generated from `openapi.yaml`
(`npm run gen:api` in `frontend/`); regenerate it in the same change so the
React app's type-check catches every affected screen.

`test_api_v1.py` runs the engine on demo data against temporary state files, so
it never touches the real `paper_state.json`, `dashboard_state.json` or
`trade_history.db`. Any change to a route or payload must update `openapi.yaml`
in the same change; the tests fail otherwise.

Any change to a response shape after the React app ships is either additive
(new optional field) or goes to `/api/v2`.
