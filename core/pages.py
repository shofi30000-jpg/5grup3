"""Server-rendered result page for /group?uid=... hits from a browser."""
import html

_STYLE = """
*{box-sizing:border-box;margin:0;padding:0}
body{min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px;
  font-family:'Segoe UI',system-ui,-apple-system,sans-serif;color:#e7ecf7;
  background:#05070f radial-gradient(900px 600px at 15% -10%,rgba(37,99,235,.28),transparent 60%),
  radial-gradient(800px 600px at 110% 10%,rgba(168,85,247,.25),transparent 55%);}
.card{width:100%;max-width:560px;background:rgba(15,20,36,.82);border:1px solid rgba(120,150,255,.22);
  border-radius:22px;padding:30px 28px;backdrop-filter:blur(14px);
  box-shadow:0 24px 70px rgba(0,0,0,.55)}
.brand{display:flex;align-items:center;gap:10px;font-weight:800;letter-spacing:1.5px;font-size:14px;
  color:#8fa3c8;text-transform:uppercase}
.dot{width:9px;height:9px;border-radius:50%;background:#22d3ee;box-shadow:0 0 14px #22d3ee}
h1{font-size:26px;margin:18px 0 6px;letter-spacing:-.4px}
.sub{color:#8fa3c8;font-size:14px;line-height:1.55}
.uid{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:22px;font-weight:700;color:#e7ecf7}
.badge{display:inline-flex;align-items:center;gap:8px;margin-top:20px;padding:10px 16px;border-radius:12px;
  font-weight:700;font-size:15px}
.ok{background:rgba(34,197,94,.14);border:1px solid rgba(34,197,94,.45);color:#6ee7a0}
.fail{background:rgba(244,63,94,.12);border:1px solid rgba(244,63,94,.45);color:#fb7185}
.steps{margin-top:20px;display:flex;flex-wrap:wrap;gap:8px}
.step{font-size:12px;padding:6px 10px;border-radius:8px;background:rgba(120,150,255,.12);
  border:1px solid rgba(120,150,255,.2);color:#a9b8d8}
.err{margin-top:14px;font-size:13px;color:#fb7185;word-break:break-word}
a.btn{display:inline-block;margin-top:26px;padding:12px 20px;border-radius:12px;font-weight:700;font-size:14px;
  text-decoration:none;color:#04121a;background:linear-gradient(135deg,#22d3ee,#60a5fa)}
"""


def render_result(result, uid):
    items = result.get("results") or []
    hit = next((r for r in items if str(r.get("uid")) == str(uid)), None)
    ok = bool(hit and hit.get("ok"))
    steps = (hit or {}).get("steps") or []
    err = (hit or {}).get("error") or result.get("error") or ""
    ms = (hit or {}).get("ms")

    step_html = "".join(
        f'<span class="step">{html.escape(str(s).replace("_", " "))}</span>' for s in steps
    )
    status_line = "Invite request sent" if ok else "Invite failed"
    if ok and ms:
        status_line += f" &middot; {round(ms / 100) / 10:.1f}s"
    if result.get("session") == "reused":
        status_line += " &middot; reused session"
    elif result.get("session") == "cached-login":
        status_line += " &middot; reconnected"

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>5 SQUAD &middot; {html.escape(str(uid))}</title>
<style>{_STYLE}</style></head>
<body><div class="card">
  <div class="brand"><span class="dot"></span>5 SQUAD</div>
  <h1>Target UID</h1>
  <div class="uid">{html.escape(str(uid))}</div>
  <p class="sub" style="margin-top:14px">A 5-slot squad was opened from the bot account and an invite request was sent to this UID.</p>
  <div class="badge {'ok' if ok else 'fail'}">{'&#10003;' if ok else '&#10007;'} {status_line}</div>
  {f'<div class="steps">{step_html}</div>' if step_html else ''}
  {f'<div class="err">{html.escape(err)}</div>' if err and not ok else ''}
  <a class="btn" href="/">Back to 5 SQUAD</a>
</div></body></html>"""
