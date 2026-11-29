import html
import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import settings
from app.database.database import SessionLocal
from app.database.models import AppSetting, Contact
from app.pipeline.leads import _pending_query, import_leads, score_pending
from app.outreach.senders import DEFAULT_SENDER, SENDERS

router = APIRouter(prefix="/control", tags=["control"])

# Safe defaults: sending starts OFF, low daily limit while the domain warms up.
DEFAULTS = {"sending_enabled": "false", "daily_limit": "10", "active_sender": DEFAULT_SENDER}
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_DAILY_LIMIT = 100


def get_setting(db, key: str) -> str:
    row = db.get(AppSetting, key)
    return row.value if row else DEFAULTS[key]


def set_setting(db, key: str, value: str) -> None:
    row = db.get(AppSetting, key)
    if row:
        row.value = value
    else:
        db.add(AppSetting(key=key, value=value))


def read_settings(db) -> dict:
    return {
        "sending_enabled": get_setting(db, "sending_enabled") == "true",
        "daily_limit": int(get_setting(db, "daily_limit")),
        "active_sender": get_setting(db, "active_sender"),
    }


def _page(message: str = "") -> str:
    db = SessionLocal()
    try:
        cfg = read_settings(db)
        total_contacts = db.query(Contact).count()
        qualified = db.query(Contact).filter(
            Contact.contact_score >= settings.outreach_score_threshold,
            Contact.email.isnot(None),
        ).count()
        pending = _pending_query(db).count()
    finally:
        db.close()

    state = "ON" if cfg["sending_enabled"] else "OFF (paused)"
    colour = "#1a7f37" if cfg["sending_enabled"] else "#b42318"
    flash = f"<pre>{html.escape(message)}</pre>" if message else ""
    sender_options = "".join(
        "<option value='{}'{}>{}</option>".format(
            key, " selected" if key == cfg["active_sender"] else "", html.escape(profile["label"])
        )
        for key, profile in SENDERS.items()
    )
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Outreach control</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body {{ font-family: system-ui, sans-serif; max-width: 640px; margin: 2rem auto; padding: 0 1rem; }}
.card {{ border: 1px solid #ccc; border-radius: 8px; padding: 1rem; margin-bottom: 1rem; }}
button {{ padding: .5rem 1rem; margin-right: .5rem; }}
pre {{ background: #f4f4f4; padding: .75rem; overflow-x: auto; }}
</style></head><body>
<h1>Outreach control</h1>
<p><a href="/monitor">Monitor: replies, last batch, next batch</a></p>
{flash}
<div class="card">
  <h2>Sending: <span style="color:{colour}">{state}</span></h2>
  <form method="post" action="/control/settings">
    <label>Emails per day
      <input type="number" name="daily_limit" min="0" max="{MAX_DAILY_LIMIT}" value="{cfg['daily_limit']}">
    </label>
    <label>Sending as <select name="sender">{sender_options}</select></label>
    <p>
      <button name="action" value="start">Start sending</button>
      <button name="action" value="stop">Stop sending</button>
      <button name="action" value="save">Save limit only</button>
    </p>
  </form>
</div>
<div class="card">
  <h2>Import leads</h2>
  <p><a href="/import">Import a CSV from any source (Apollo, Topa.ai, your own)</a></p>
</div>
<div class="card">
  <h2>Pipeline</h2>
  <p>Contacts: {total_contacts} &middot; Qualified (score {settings.outreach_score_threshold}+): {qualified}
     &middot; Companies waiting to be scored: {pending}</p>
  <form method="post" action="/control/score"><button>Score pending companies now</button></form>
  <p><small>Scoring crawls each site and takes a minute or so per company. Refresh to watch the waiting count fall.</small></p>
</div>
</body></html>"""


@router.get("", response_class=HTMLResponse)
def control_page():
    return _page()


@router.get("/settings.json")
def settings_json():
    db = SessionLocal()
    try:
        return read_settings(db)
    finally:
        db.close()


@router.post("/settings")
def update_settings(action: str = Form(...), daily_limit: int = Form(10), sender: str = Form("")):
    daily_limit = max(0, min(daily_limit, MAX_DAILY_LIMIT))
    db = SessionLocal()
    try:
        set_setting(db, "daily_limit", str(daily_limit))
        if sender in SENDERS:
            set_setting(db, "active_sender", sender)
        if action == "start":
            set_setting(db, "sending_enabled", "true")
        elif action == "stop":
            set_setting(db, "sending_enabled", "false")
        db.commit()
    finally:
        db.close()
    return RedirectResponse("/control", status_code=303)


@router.post("/upload", response_class=HTMLResponse)
async def upload(file: UploadFile = File(...)):
    name = Path(file.filename or "").name
    if not name.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Please upload a .csv file")
    data = await file.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File too large (5 MB max)")

    inbox = Path(settings.leads_inbox_dir)
    inbox.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    (inbox / f"{stamp}_{name}").write_bytes(data)

    summary = import_leads()
    return _page(message=json.dumps(summary, indent=2))


@router.post("/score")
async def score_now(background: BackgroundTasks):
    background.add_task(score_pending)
    return RedirectResponse("/control", status_code=303)