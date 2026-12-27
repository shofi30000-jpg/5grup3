"""Persistent login session shared across requests.

The old flow logged in from scratch on every request. This keeps one
authenticated online connection alive inside a dedicated background event loop
and reuses it for every invite. If the socket dies, it reconnects with the
cached login result (no full login) and only falls back to a fresh login when
the cache is missing or expired.
"""
import asyncio
import json
import os
import tempfile
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeoutError

from . import flow
from . import limon_core as login_engine

# How long a cached login result may be reused for a reconnect.
SESSION_TTL = float(os.environ.get("FF_LOGIN_CACHE_TTL", "900"))
# A socket that has not sent keepalive data for this long was probably frozen
# (serverless) and is treated as stale, forcing a cheap reconnect.
SESSION_STALE_AFTER = max(10.0, flow.KEEPALIVE_EVERY * 4)
DEFAULT_WAIT_LOCK = float(os.environ.get("FF_LOCK_WAIT", "25"))


# ------------------------------------------------------------------ cache file

def _cache_path():
    return os.environ.get("FF_LOGIN_CACHE") or os.path.join(
        tempfile.gettempdir(), "ff-squad-login.json"
    )


def _encode_obj(obj):
    """JSON-safe copy of the login dict (key/iv/token may be bytes)."""
    if isinstance(obj, (bytes, bytearray)):
        return {"$b": bytes(obj).hex()}
    if isinstance(obj, dict):
        return {str(k): _encode_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_encode_obj(v) for v in obj]
    return obj


def _decode_obj(obj):
    if isinstance(obj, dict):
        if list(obj.keys()) == ["$b"]:
            try:
                return bytes.fromhex(obj["$b"])
            except Exception:
                return b""
        return {k: _decode_obj(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_decode_obj(v) for v in obj]
    return obj


def _load_cached_login():
    try:
        path = _cache_path()
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        saved = float(data.get("saved_at", 0))
        acct = _decode_obj(data.get("account") or {})
        if not acct or time.time() - saved > SESSION_TTL:
            return None
        for key in ("bot_uid", "token", "key", "iv", "region", "online_ip", "online_port"):
            if not acct.get(key):
                return None
        return acct
    except Exception:
        return None


def _save_cached_login(account):
    try:
        path = _cache_path()
        tmp = "%s.%s.tmp" % (path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"saved_at": time.time(), "account": _encode_obj(account)},
                      fh, default=str)
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            pass
        os.replace(tmp, path)
    except Exception:
        pass


def _clear_cache():
    try:
        os.remove(_cache_path())
    except Exception:
        pass


# ------------------------------------------------------------------ manager

class SessionManager:
    """Owns the background event loop and the live OnlineSession."""

    def __init__(self):
        self._loop = None
        self._loop_lock = threading.Lock()
        self._lock = None          # asyncio.Lock, created inside the loop
        self._session = None
        self._source = None
        self._account = None
        self._logged_in_at = 0.0
        self._last_error = None

    # ---------- loop plumbing (called from request threads) ----------

    def _ensure_loop(self):
        with self._loop_lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                ready = threading.Event()

                def _runner():
                    asyncio.set_event_loop(loop)
                    ready.set()
                    loop.run_forever()

                thread = threading.Thread(target=_runner, name="ff-session", daemon=True)
                thread.start()
                ready.wait(5)
                self._loop = loop
            return self._loop

    def _submit(self, coro, timeout):
        loop = self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return fut.result(timeout)
        except FutureTimeoutError:
            fut.cancel()
            raise

    # ---------- internals (run inside the manager loop) ----------

    async def _get_lock(self):
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def _drop_session_locked(self):
        sess = self._session
        self._session = None
        if sess is not None:
            try:
                await sess.close()
            except Exception:
                pass

    async def _ensure_session_locked(self, force=False):
        """Return (session, source). Caller must hold the lock."""
        now = time.time()
        if self._session is not None:
            fresh_keepalive = (now - getattr(self._session, "last_sent", 0)) <= SESSION_STALE_AFTER
            if not force and self._session.alive() and fresh_keepalive:
                return self._session, "reused"
            await self._drop_session_locked()

        account_uid, password, region = flow.load_account()

        login = None if force else _load_cached_login()
        source = "cached-login" if login is not None else None

        if login is None:
            login = await login_engine.do_login(account_uid, password, region)
            if not login:
                raise RuntimeError("login failed (check account uid/pass/region)")
            _save_cached_login(login)
            source = "fresh-login"

        session = flow.OnlineSession(login)
        try:
            await session.connect()
        except Exception:
            if source != "cached-login":
                raise
            # Cached credentials/route stopped working: one real login retry.
            _clear_cache()
            login = await login_engine.do_login(account_uid, password, region)
            if not login:
                raise RuntimeError("login failed (check account uid/pass/region)")
            _save_cached_login(login)
            source = "fresh-login"
            session = flow.OnlineSession(login)
            await session.connect()

        self._session = session
        self._source = source
        self._account = {
            "uid": str(login.get("bot_uid", "")),
            "region": login.get("region", region),
            "name": login.get("account_name", ""),
        }
        self._logged_in_at = time.time()
        self._last_error = None
        return session, source

    async def _warm(self, force=False):
        lock = await self._get_lock()
        async with lock:
            started = time.time()
            try:
                session, source = await self._ensure_session_locked(force=force)
            except Exception as exc:  # noqa: BLE001
                self._last_error = "%s: %s" % (type(exc).__name__, exc)
                return {"ok": False, "logged_in": False, "error": self._last_error}
            return {
                "ok": True,
                "logged_in": True,
                "session": source,
                "alive": session.alive(),
                "account": dict(self._account or {}),
                "elapsed_ms": int((time.time() - started) * 1000),
                "logged_in_at": int(self._logged_in_at),
            }

    async def _invite_all(self, uids, fast=False, max_seconds=None, force_login=False):
        clean, bad = flow._clean_uids(uids)
        result = {
            "ok": False,
            "results": [{"uid": b, "ok": False, "error": "invalid uid"} for b in bad],
            "uids": clean,
        }
        if not clean:
            result["error"] = "no valid uid supplied"
            return result

        deadline = time.monotonic() + (max_seconds or flow.TOTAL_BUDGET)

        started = time.time()
        try:
            session, source = await self._ensure_session_locked(force=force_login)
        except Exception as exc:  # noqa: BLE001
            self._last_error = "%s: %s" % (type(exc).__name__, exc)
            result["error"] = self._last_error
            return result

        result["session"] = source
        result["session_elapsed_ms"] = int((time.time() - started) * 1000)
        result["account"] = dict(self._account or {})

        if fast:
            per_open, per_size, per_hold = 1.0, 1.0, 4.0
        else:
            per_open, per_size, per_hold = flow.OPEN_DELAY, flow.SIZE_DELAY, flow.HOLD_SECONDS

        for uid in clean:
            left = deadline - time.monotonic()
            if left < per_open + per_size + per_hold + 1.0:
                result["results"].append({"uid": uid, "ok": False, "error": "skipped (time budget)"})
                continue

            item = None
            for attempt in range(2):
                try:
                    item = await asyncio.wait_for(
                        flow.invite_one(session, uid, per_open, per_size, per_hold),
                        timeout=min(flow.PER_UID_TIMEOUT, max(1.0, deadline - time.monotonic())),
                    )
                    break
                except asyncio.TimeoutError:
                    item = {"uid": uid, "ok": False, "error": "timeout"}
                    break
                except Exception as exc:  # noqa: BLE001
                    item = {"uid": uid, "ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
                    # The shared socket died mid-flow: reconnect once and retry.
                    await self._drop_session_locked()
                    if attempt == 0 and time.monotonic() < deadline - (per_open + per_size + per_hold):
                        try:
                            session, source = await self._ensure_session_locked()
                            result["session"] = source
                        except Exception as exc2:  # noqa: BLE001
                            item["error"] += " / reconnect: %s: %s" % (type(exc2).__name__, exc2)
                            break
                    else:
                        break
            result["results"].append(item)

        ok_count = sum(1 for r in result["results"] if r.get("ok"))
        result["ok"] = ok_count == len(clean)
        result["success_count"] = ok_count
        result["total"] = len(clean)
        return result

    async def _run_invite(self, uids, fast, max_seconds, force_login, wait_lock):
        lock = await self._get_lock()
        try:
            await asyncio.wait_for(lock.acquire(), timeout=wait_lock)
        except asyncio.TimeoutError:
            return {
                "ok": False,
                "error": "busy: another invite is running, try again in a few seconds",
                "results": [],
            }
        try:
            return await self._invite_all(uids, fast=fast, max_seconds=max_seconds,
                                          force_login=force_login)
        finally:
            lock.release()

    async def _reset(self):
        lock = await self._get_lock()
        async with lock:
            await self._drop_session_locked()
            self._source = None
            self._account = None
            self._logged_in_at = 0.0
        _clear_cache()
        return self.status()

    # ---------- public, thread-safe API ----------

    def warm(self, force=False, timeout=55.0):
        try:
            return self._submit(self._warm(force=force), timeout)
        except Exception as exc:  # noqa: BLE001
            self._last_error = "%s: %s" % (type(exc).__name__, exc)
            return {"ok": False, "logged_in": False, "error": self._last_error}

    def invite(self, uids, fast=False, max_seconds=None, force_login=False,
               wait_lock=None, timeout=56.0):
        if wait_lock is None:
            wait_lock = DEFAULT_WAIT_LOCK
        try:
            return self._submit(
                self._run_invite(uids, fast, max_seconds, force_login, wait_lock),
                timeout,
            )
        except Exception as exc:  # noqa: BLE001
            self._last_error = "%s: %s" % (type(exc).__name__, exc)
            return {"ok": False, "error": self._last_error, "results": []}

    def reset(self, timeout=10.0):
        try:
            return self._submit(self._reset(), timeout)
        except Exception as exc:  # noqa: BLE001
            self._last_error = "%s: %s" % (type(exc).__name__, exc)
            return {"ok": False, "error": self._last_error}

    def status(self):
        sess = self._session
        alive = bool(sess is not None and sess.alive())
        logged_in_at = int(self._logged_in_at) if self._logged_in_at else 0
        return {
            "ok": True,
            "logged_in": sess is not None,
            "alive": alive,
            "session": self._source if sess is not None else None,
            "account": dict(self._account) if self._account else None,
            "logged_in_at": logged_in_at,
            "uptime_s": int(time.time() - self._logged_in_at) if self._logged_in_at else 0,
            "cached_login": _load_cached_login() is not None,
            "last_error": self._last_error,
        }


manager = SessionManager()
