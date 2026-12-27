"""Squad-invite orchestrator.

Login -> open online socket -> open squad -> set capacity 5 -> invite -> wait -> leave.
Ported from the CLI entry script so the wire packets stay byte-identical.
"""
import asyncio
import json
import os
import time

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from . import limon_core as login_engine
from . import xc4 as proto

PACKET_OPEN = 0
PACKET_SIZE = 1
PACKET_INVITE = 2
PACKET_LEAVE = 3


def _env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except Exception:
        return default


OPEN_DELAY = _env_float("FF_OPEN_DELAY", 1.5)
SIZE_DELAY = _env_float("FF_SIZE_DELAY", 1.5)
HOLD_SECONDS = _env_float("FF_HOLD", 8.0)
LEAVE_DELAY = _env_float("FF_LEAVE_DELAY", 0.6)
KEEPALIVE_EVERY = _env_float("FF_KEEPALIVE", 3.0)

# Soft budget so a batch never hits the serverless function timeout.
TOTAL_BUDGET = _env_float("FF_BUDGET", 50.0)
PER_UID_TIMEOUT = _env_float("FF_UID_TIMEOUT", 26.0)


# ------------------------------------------------------------------ config

def _config_paths():
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    return [
        os.path.join(root, "LIMON.json"),
        os.path.join(os.path.dirname(root), "LIMON.json"),
        os.path.join(os.getcwd(), "LIMON.json"),
        "/var/task/LIMON.json",
    ]


def load_account():
    cfg = {}
    for path in _config_paths():
        try:
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8") as fh:
                    cfg = json.load(fh)
                if cfg:
                    break
        except Exception:
            continue

    uid = (os.environ.get("FF_UID") or str(cfg.get("uid", ""))).strip()
    password = (os.environ.get("FF_PASS") or str(cfg.get("pass", ""))).strip()
    region = (os.environ.get("FF_REGION") or str(cfg.get("region", ""))).strip() or "BD"
    if not uid or not password:
        raise RuntimeError("account not configured (LIMON.json or FF_UID/FF_PASS)")
    return uid, password, region


# ------------------------------------------------------------------ handshake

def _ob56_suffix(region_value):
    reg = str(region_value or "BD").upper()
    return "19" if reg in ("ID", "BD") else "14" if reg == "IND" else "15"


def _to_bytes(value):
    if isinstance(value, str):
        try:
            return bytes.fromhex(value)
        except ValueError:
            return value.encode()
    return value


def build_ob55_online_auth(account_uid, token, timestamp, key, iv, region="BD"):
    k, v = _to_bytes(key), _to_bytes(iv)
    encrypted = AES.new(k, AES.MODE_CBC, v).encrypt(
        pad(token.encode("utf-8"), 16)
    )
    uid_hex = f"{int(account_uid):016x}"
    ts_hex = f"{int(timestamp):08x}"
    length_hex = f"{len(encrypted):08x}"
    packet = bytes.fromhex(
        f"73{_ob56_suffix(region)}{uid_hex}{ts_hex}"
        f"00000000{ts_hex}{length_hex}{encrypted.hex()}"
    )
    return packet, encrypted


class OnlineSession:
    """Holds one authenticated online-socket connection.

    Long lived on purpose: it is created once and reused by many invite flows.
    A reader pump drains anything the server sends (and notices a dropped
    connection), while a keepalive loop holds the TCP session open.
    """

    def __init__(self, result):
        self.result = result
        self.writer = None
        self._ka = None
        self._reader_task = None
        self._dead = False
        self.created_at = time.time()
        self.last_sent = 0.0
        self.last_rx = 0.0

    def alive(self):
        if self._dead or self.writer is None:
            return False
        try:
            return not self.writer.is_closing()
        except Exception:
            return False

    async def connect(self):
        res = self.result
        auth, _ = build_ob55_online_auth(
            int(res["bot_uid"]), res["token"], int(res["timestamp"]),
            res["key"], res["iv"], res["region"],
        )
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(res["online_ip"], int(res["online_port"])),
            timeout=15,
        )
        self.writer = writer
        writer.write(auth)
        await writer.drain()
        self._dead = False
        self._reader_task = asyncio.create_task(self._pump(reader))
        self._ka = asyncio.create_task(self._keepalive())
        await asyncio.sleep(0.5)
        if not self.alive():
            raise ConnectionError("online socket closed right after auth")

    async def _pump(self, reader):
        try:
            while True:
                data = await reader.read(8192)
                if not data:
                    break
                self.last_rx = time.time()
        except (asyncio.CancelledError, ConnectionError, OSError):
            pass
        finally:
            self._dead = True

    async def _keepalive(self):
        packet = bytes.fromhex("02" + _ob56_suffix(self.result.get("region")))
        try:
            while not self._dead:
                if self.writer is None or self.writer.is_closing():
                    break
                self.writer.write(packet)
                await self.writer.drain()
                self.last_sent = time.time()
                await asyncio.sleep(KEEPALIVE_EVERY)
        except (asyncio.CancelledError, ConnectionError, OSError):
            pass
        finally:
            self._dead = True

    async def send(self, packet):
        if not self.alive():
            raise ConnectionError("online socket is closed")
        self.writer.write(packet)
        await self.writer.drain()
        self.last_sent = time.time()

    async def close(self):
        self._dead = True
        if self._ka:
            self._ka.cancel()
            self._ka = None
        if self._reader_task:
            self._reader_task.cancel()
            self._reader_task = None
        try:
            if self.writer is not None:
                self.writer.close()
                await asyncio.wait_for(self.writer.wait_closed(), timeout=2)
        except Exception:
            pass
        self.writer = None


# ------------------------------------------------------------------ invite

async def invite_one(session, target_uid, open_delay=None, size_delay=None,
                     hold=None, leave_delay=None):
    res = session.result
    key, iv, region = res["key"], res["iv"], res["region"]
    captain = int(res["bot_uid"])
    uid = str(target_uid).strip()

    open_delay = OPEN_DELAY if open_delay is None else open_delay
    size_delay = SIZE_DELAY if size_delay is None else size_delay
    hold = HOLD_SECONDS if hold is None else hold
    leave_delay = LEAVE_DELAY if leave_delay is None else leave_delay

    started = time.time()
    steps = []

    await session.send(await proto.OpEnSq_new(key, iv, region))
    steps.append("squad_opened")
    await asyncio.sleep(open_delay)

    await session.send(await proto.cHSq_new(5, captain, key, iv, region))
    steps.append("size_5_set")
    await asyncio.sleep(size_delay)

    await session.send(await proto.SEnd_InV_new(5, uid, key, iv, region))
    steps.append("invite_sent")

    await asyncio.sleep(hold)

    await session.send(await proto.ExiT(None, key, iv))
    steps.append("left_squad")
    await asyncio.sleep(leave_delay)

    return {
        "uid": uid,
        "ok": True,
        "steps": steps,
        "ms": int((time.time() - started) * 1000),
    }


def _clean_uids(raw):
    uids, bad, seen = [], [], set()
    for item in raw:
        s = str(item).strip()
        if not s:
            continue
        if not s.isdigit() or int(s) <= 0:
            bad.append(s)
            continue
        if s in seen:
            continue
        seen.add(s)
        uids.append(s)
    return uids, bad


async def run(uids, fast=False, max_seconds=None):
    """Log in once, then invite each UID from a fresh 5-slot squad."""
    uids, bad = _clean_uids(uids)
    result = {
        "ok": False,
        "results": [{"uid": b, "ok": False, "error": "invalid uid"} for b in bad],
        "uids": uids,
    }
    if not uids:
        result["error"] = "no valid uid supplied"
        return result

    deadline = time.monotonic() + (max_seconds or TOTAL_BUDGET)

    account_uid, password, region = load_account()
    login = await login_engine.do_login(account_uid, password, region)
    if not login:
        result["error"] = "login failed (check account uid/pass/region)"
        return result

    result["account"] = {
        "uid": str(login.get("bot_uid", "")),
        "region": login.get("region", region),
        "name": login.get("account_name", ""),
    }

    session = OnlineSession(login)
    try:
        await session.connect()

        if fast:
            per_open, per_size, per_hold = 1.0, 1.0, 4.0
        else:
            per_open, per_size, per_hold = OPEN_DELAY, SIZE_DELAY, HOLD_SECONDS

        for uid in uids:
            left = deadline - time.monotonic()
            if left < per_open + per_size + per_hold + 1.0:
                result["results"].append({
                    "uid": uid, "ok": False, "error": "skipped (time budget)"
                })
                continue
            try:
                item = await asyncio.wait_for(
                    invite_one(session, uid, per_open, per_size, per_hold),
                    timeout=min(PER_UID_TIMEOUT, left),
                )
            except asyncio.TimeoutError:
                item = {"uid": uid, "ok": False, "error": "timeout"}
            except Exception as exc:  # noqa: BLE001
                item = {"uid": uid, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
            result["results"].append(item)
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        await session.close()

    ok_count = sum(1 for r in result["results"] if r.get("ok"))
    result["ok"] = ok_count == len(uids)
    result["success_count"] = ok_count
    result["total"] = len(uids)
    return result
