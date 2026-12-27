# 5 SQUAD — status

## v3 (current) — fix FUNCTION_INVOCATION_FAILED
- Root cause: `core/xc4.py` imports `requests` / `urllib3`, but neither was in
  `requirements.txt`, so Vercel never installed them → the function crashed while
  importing on every request (`500 FUNCTION_INVOCATION_FAILED`, static `/` still 200).
- Added `requests>=2.31` and `urllib3>=2.0`; pinned `protobuf>=6.30.0,<8`
  (`core/Pb2/PorTs_pb2.py` validates a 6.30 runtime).
- `app.py` now imports the engine lazily (`get_manager()`), so a dependency problem
  returns a readable JSON error instead of killing `/`, `/healthz` and `/api/status`.
- `/healthz` reports `engine: ready|unavailable`.
- Verified in a clean venv: `/`, `/healthz`, `/api/status`, `400` cases and the batch
  limits all answer; real login reached the game servers, the online socket itself is
  blocked from the sandbox (same as before).

## v2 — persistent session
- Login happens once (`/api/start`, or automatically on first `/group`).
- Session lives in a background event loop with keepalive + reader pump.
- Login result cached to `/tmp/ff-squad-login.json` (0600, TTL 900s), so a dropped
  socket reconnects without a full login.
- `/group`, `/api/group`, `/api/invite` all use the shared session; concurrent
  invites are serialized on it.
- New routes: `/api/start`, `/api/status`, `/api/reset`; the landing page has a
  Bot session card. `?fresh=1` forces a new login, `?fast=1` trims invite waits.
- Extra speed: version config + Play Store app version are cached in memory for
  fresh logins.
- Tested locally with a stubbed login engine and fake socket (reuse, reconnect,
  fallback, concurrency, batch, endpoints). Real Garena login/invite was not run
  from the sandbox.

## v1 — initial Vercel port
- Routes: `/`, `/group?uid=`, `/api/group`, `/api/invite`.
- Logged in fresh on every request (slow).
