"""5 SQUAD — Free Fire 5-slot squad invite.

Routes
  GET  /                         landing page
  GET  /api/start                log in once and keep the online session warm
  GET  /api/status               is the bot logged in / is the socket alive
  POST /api/reset                drop the session (next call logs in fresh)
  GET  /group?uid=UID            invite via the shared session (HTML or JSON)
  GET  /api/group?uid=UID        same, JSON
  POST /api/invite {uids:[...]}  batch, up to 5 UIDs on the same session
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from flask import Flask, request, send_from_directory  # noqa: E402

from core.pages import render_result  # noqa: E402
from core.web_common import json_response, wants_json  # noqa: E402

app = Flask(__name__, static_folder=None)

PUBLIC_DIR = os.path.join(ROOT, "public")
MAX_BATCH = int(os.environ.get("FF_BATCH_MAX", "5") or "5")

_manager = None
_manager_error = None


def get_manager():
    """Import the engine lazily so the landing page always loads even if a
    dependency is missing — the error then shows up as JSON, not a dead 500."""
    global _manager, _manager_error
    if _manager is not None:
        return _manager
    try:
        from core.session import manager as _m
        _manager = _m
        _manager_error = None
        return _manager
    except Exception as exc:  # noqa: BLE001
        _manager_error = "%s: %s" % (type(exc).__name__, exc)
        return None


def _flag(name):
    return (request.args.get(name) or "").lower() in ("1", "true", "yes", "on")


@app.route("/")
def home():
    try:
        return send_from_directory(PUBLIC_DIR, "index.html")
    except Exception:
        return "5 SQUAD is up. Open /group?uid=YOUR_UID to send an invite.", 200


@app.route("/healthz")
def healthz():
    return {"ok": True, "engine": "ready" if get_manager() is not None else "unavailable"}


@app.route("/start", methods=["GET", "POST"])
@app.route("/api/start", methods=["GET", "POST"])
def start():
    mgr = get_manager()
    if mgr is None:
        return json_response({"ok": False, "logged_in": False, "error": _manager_error}, 500)
    info = mgr.warm(force=_flag("force"))
    return json_response(info, 200 if info.get("ok") else 500)


@app.route("/status", methods=["GET"])
@app.route("/api/status", methods=["GET"])
def status():
    mgr = get_manager()
    if mgr is None:
        return json_response({"ok": False, "logged_in": False, "error": _manager_error}, 500)
    return json_response(mgr.status())


@app.route("/api/reset", methods=["POST", "GET"])
def reset():
    mgr = get_manager()
    if mgr is None:
        return json_response({"ok": False, "error": _manager_error}, 500)
    return json_response(mgr.reset())


@app.route("/group", methods=["GET", "POST"])
@app.route("/api/group", methods=["GET", "POST"])
def group():
    as_json = request.path.startswith("/api/") or wants_json()
    uid = (request.args.get("uid") or "").strip()
    if not uid:
        body = request.get_json(silent=True) or {}
        uid = str(body.get("uid", "")).strip()

    if not uid or not uid.isdigit() or int(uid) <= 0:
        payload = {"ok": False, "error": "missing or invalid uid", "results": []}
        if as_json:
            return json_response(payload, 400)
        return render_result(payload, uid or "—"), 400

    mgr = get_manager()
    if mgr is None:
        payload = {"ok": False, "error": _manager_error, "results": []}
        if as_json:
            return json_response(payload, 500)
        return render_result(payload, uid), 500

    started = time.time()
    try:
        result = mgr.invite(
            [uid],
            fast=_flag("fast"),
            force_login=_flag("fresh"),
        )
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "results": []}

    result["elapsed_ms"] = int((time.time() - started) * 1000)

    if as_json:
        return json_response(result)
    return render_result(result, uid)


@app.route("/api/invite", methods=["POST", "OPTIONS"])
def invite():
    if request.method == "OPTIONS":
        return json_response({"ok": True})

    data = request.get_json(silent=True) or {}
    raw = data.get("uids")
    if raw is None:
        raw = request.form.getlist("uid") or request.form.getlist("uids[]")
    if isinstance(raw, str):
        raw = [p for p in raw.replace(",", " ").split() if p.strip()]
    if not isinstance(raw, list):
        raw = []

    uids = [str(x).strip() for x in raw if str(x).strip()]

    if not uids:
        return json_response({"ok": False, "error": "no uids", "results": []}, 400)
    if len(uids) > MAX_BATCH:
        return json_response(
            {"ok": False, "error": "too many uids (max %d)" % MAX_BATCH, "results": []}, 400
        )

    mgr = get_manager()
    if mgr is None:
        return json_response({"ok": False, "error": _manager_error, "results": []}, 500)

    started = time.time()
    try:
        result = mgr.invite(uids, fast=True, force_login=_flag("fresh"))
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "results": []}

    result["elapsed_ms"] = int((time.time() - started) * 1000)
    return json_response(result)


@app.after_request
def _cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "3000")), debug=False)
