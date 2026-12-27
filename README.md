# 5 SQUAD — Vercel deployable

Free Fire 5-slot squad invite, as a web app.

- `/` — landing page: start the bot session, send a single UID, a batch of up to 5, or copy a share link.
- `GET/POST /api/start` — log in once, open the online socket and keep it warm.
- `GET /api/status` — is the bot logged in, is the socket alive, which account.
- `POST /api/reset` — drop the session + cached login (next request logs in fresh).
- `/group?uid=1234567890` — invite that UID from the shared logged-in session (HTML result page, or JSON with `format=json`).
- `/api/group?uid=1234567890` — same, JSON.
- `POST /api/invite` with `{"uids": ["...", "..."]}` — batch (up to 5, same session).

## How the session works

The first call (`/api/start`, or the first invite if you skip it) does the full login
(`LIMON.json` account → token → MajorLogin → GetLoginData) and opens the online TCP
socket. That connection is held inside a background event loop with a keepalive loop, and
the login result is cached to `/tmp/ff-squad-login.json` (0600, 15 min TTL).

- Next `/group` calls **reuse the live socket** — no login, no handshake, just open squad
  → size 5 → invite → leave. That's the fast path.
- If the socket dropped (idle, server reset), it reconnects from the cached login result
  instead of doing the whole login again.
- If the cache is missing/expired, it logs in fresh automatically.
- `?fresh=1` on `/group` forces a fresh login; `?fast=1` trims the open/set-size/hold waits.
- Concurrent invites are queued on the shared socket (one at a time), so packets never
  interleave.

Add `&format=json` (or hit `/api/...`) to see the timing breakdown: `session`
(`reused` / `cached-login` / `fresh-login`), `session_elapsed_ms`, `elapsed_ms`.

### About Vercel

Vercel runs the Flask app in a serverless instance. Module state (and the background
session loop) survives while that instance stays warm; a cold instance starts with an
empty session and logs in on its first request. For an always-warm, single-session setup
run it as one long-lived process instead — anywhere that keeps a process up (VPS, Render,
Railway, Docker, or even your own PC):

```bash
gunicorn -w 1 --threads 4 -b 0.0.0.0:3000 app:app   # -w 1 matters: one shared session
# or simply
python app.py
```

## Deploy (about 2 minutes)

**Option A — CLI**

```bash
npm i -g vercel
cd ff-squad-vercel
vercel login
vercel deploy --prod
```

**Option B — Git**

Push this folder to a GitHub repo, then on vercel.com → **Add New → Project** → import
the repo → Framework Preset: **Flask** → Deploy.

Vercel reads `requirements.txt`, detects Flask, and serves `app.py` as one function.
`vercel.json` sets `maxDuration: 60` so a request has room.

## If you ever see 500 FUNCTION_INVOCATION_FAILED

That means the function threw before answering — almost always a package listed in
`requirements.txt` is missing (a module the engine imports but nobody installed).
Check `/healthz` first: `{"ok":true,"engine":"ready"}` = engine loaded fine,
`"engine":"unavailable"` = the error message is in the same JSON payload.

## Account

`LIMON.json` holds `uid`, `pass`, `region` and is used as-is. You can also override it
with Vercel environment variables (Project → Settings → Environment Variables):

| Name | Meaning |
| --- | --- |
| `FF_UID` | account UID |
| `FF_PASS` | account password |
| `FF_REGION` | `BD` / `ID` / `IND` / ... |
| `FF_HOLD` | seconds to wait after the invite (default `8`) |
| `FF_BATCH_MAX` | max UIDs per batch (default `5`) |
| `FF_LOGIN_CACHE_TTL` | seconds a cached login may be reused for reconnects (default `900`) |
| `FF_LOGIN_CACHE` | path of the login cache file (default `/tmp/ff-squad-login.json`) |

`LIMON.json` is never served publicly — only the function reads it.

## Local run

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python app.py          # http://localhost:3000
```
