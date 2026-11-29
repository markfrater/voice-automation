import html
from collections import Counter
from datetime import datetime, timezone

from fastapi import APIRouter
from fastapi.responses import HTMLResponse
from sqlalchemy import or_

from app.database.database import SessionLocal
from app.database.models import (
    Contact, ContactPermission, Outreach, Response, Suppression,
)
from app.outreach.queue import NZ, build_batch, explain_contact, next_run_time, to_nz_date
from app.outreach.senders import SENDERS
from app.pipeline.control import read_settings

router = APIRouter(tags=["monitor"])
_e = html.escape

_STYLE = """<style>
body { font-family: system-ui, sans-serif; max-width: 980px; margin: 1.5rem auto; padding: 0 1rem; }
.card { border: 1px solid #ccc; border-radius: 8px; padding: 1rem; margin-bottom: 1rem; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; padding: .35rem .5rem; border-bottom: 1px solid #eee; vertical-align: top; }
pre { background: #f4f4f4; padding: .6rem; white-space: pre-wrap; }
.verdict { display: inline-block; padding: .2rem .6rem; border-radius: 4px; color: #fff; font-weight: 600; }
.muted { color: #666; }
</style>"""

_VERDICT_COLOURS = {
    "STOPPED": "#b42318", "COMPLETE": "#667085", "NOT QUEUED": "#667085",
    "WAITING": "#b54708", "READY": "#1a7f37", "IN FLIGHT": "#175cd3",
}


def _fmt(dt: datetime | None) -> str:
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(NZ).strftime("%a %d %b %H:%M")


def _email_cell(subject, body) -> str:
    return f"<details><summary>{_e(subject or '')}</summary><pre>{_e(body or '')}</pre></details>"


def _history_table(rows) -> str:
    if not rows:
        return "<p class='muted'>No emails yet.</p>"
    body = "".join(
        f"<tr><td>{_fmt(o.sent_at or o.created_at)}</td><td>{o.sequence_no}</td>"
        f"<td>{_e(o.contact.email or '')}</td>"
        f"<td>{_e(o.delivery_status or '')}"
        f"{'<br><small>' + _e(o.error) + '</small>' if o.error else ''}</td>"
        f"<td>{_email_cell(o.subject, o.body)}</td></tr>"
        for o in rows
    )
    return ("<table><tr><th>When (NZ)</th><th>Step</th><th>To</th><th>Status</th>"
            f"<th>Email</th></tr>{body}</table>")


def _preview_table(items) -> str:
    body = "".join(
        f"<tr><td>{i['sequence_no']}</td><td>{_e(i['to'] or '')}</td>"
        f"<td>{_e(i['company'] or '')}</td><td>{_email_cell(i['subject'], i['body'])}</td></tr>"
        for i in items
    )
    return ("<table><tr><th>Step</th><th>To</th><th>Company</th><th>Email</th></tr>"
            f"{body}</table>")


def _last_batch(db):
    last = db.query(Outreach).order_by(Outreach.created_at.desc()).first()
    if not last:
        return None, []
    day = to_nz_date(last.created_at)
    rows = [o for o in db.query(Outreach).order_by(Outreach.id).all()
            if to_nz_date(o.created_at) == day]
    return day, rows


def _lookup_card(db, raw_email: str) -> str:
    email = raw_email.strip().lower()
    contact = db.query(Contact).filter(Contact.email == email).first()

    if not contact:
        text = f"No contact with {email} in the database."
        if "@" in email:
            domain = email.rsplit("@", 1)[-1]
            sup = db.query(Suppression).filter(
                or_(Suppression.email == email, Suppression.domain == domain)
            ).first()
            if sup:
                text += f" It is on the suppression list ({sup.reason}), so it can't be imported or contacted."
        return f"<div class='card'><p>{_e(text)}</p></div>"

    verdict = explain_contact(db, contact)
    colour = _VERDICT_COLOURS.get(verdict["verdict"], "#667085")
    company = contact.company
    name = f"{contact.first_name or ''} {contact.last_name or ''}".strip() or "(no name)"

    replies = (db.query(Response).filter(Response.contact_id == contact.id)
               .order_by(Response.id).all())
    if replies:
        reply_html = "<table><tr><th>Received (NZ)</th><th>Intent</th><th>Text</th></tr>" + "".join(
            f"<tr><td>{_fmt(r.received_at)}</td><td>{_e(r.intent or '')}</td>"
            f"<td>{_e((r.body or '')[:300])}</td></tr>" for r in replies) + "</table>"
    else:
        reply_html = "<p>No reply recorded.</p>"

    sup = db.query(Suppression).filter(
        or_(Suppression.email == email, Suppression.domain == email.rsplit("@", 1)[-1])
    ).first()
    sup_html = (f"<p>On the suppression list: {_e(sup.reason)}.</p>" if sup
                else "<p>Not on the suppression list.</p>")

    perm = (db.query(ContactPermission).filter(ContactPermission.contact_id == contact.id)
            .order_by(ContactPermission.id.desc()).first())
    history = (db.query(Outreach).filter(Outreach.contact_id == contact.id)
               .order_by(Outreach.id).all())

    return f"""<div class="card">
<h2>{_e(email)}</h2>
<p><span class="verdict" style="background:{colour}">{_e(verdict['verdict'])}</span>
 {_e(verdict['headline'])}</p>
<p class="muted">{_e(name)} &middot; {_e(contact.job_title or 'no title')} &middot;
 {_e(company.name if company else 'no company')} &middot; lead score {contact.contact_score or 0}
 &middot; email status: {_e(contact.email_status or 'unknown')}
 &middot; consent: {_e(perm.consent_status if perm else 'none recorded')}</p>
<h3>Replies</h3>{reply_html}
<h3>Suppression</h3>{sup_html}
<h3>Emails</h3>{_history_table(history)}
</div>"""


@router.get("/monitor", response_class=HTMLResponse)
def monitor(email: str = ""):
    db = SessionLocal()
    try:
        cfg = read_settings(db)
        run_at = next_run_time()
        plan = build_batch(db, dry_run=True, on_date=run_at.date())
        last_day, last_rows = _last_batch(db)
        lookup_html = _lookup_card(db, email) if email.strip() else ""

        sender_label = SENDERS.get(cfg["active_sender"], {}).get("label", cfg["active_sender"])
        state = "ON" if cfg["sending_enabled"] else "OFF"
        colour = "#1a7f37" if cfg["sending_enabled"] else "#b42318"

        if plan["blockers"]:
            blockers_html = ("<p><strong>Nothing will go out unless this changes:</strong></p><ul>"
                             + "".join(f"<li>{_e(b)}</li>" for b in plan["blockers"]) + "</ul>")
        else:
            blockers_html = ""
        if plan["items"]:
            next_html = _preview_table(plan["items"])
        else:
            next_html = "<p class='muted'>No emails would be sent.</p>"

        if last_day is None:
            last_html = "<p class='muted'>Nothing has been sent yet.</p>"
            last_title = "Last batch"
        else:
            counts = Counter(o.delivery_status for o in last_rows)
            summary = ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
            last_title = f"Last batch: {last_day.strftime('%a %d %b %Y')}"
            last_html = f"<p>{_e(summary)}</p>{_history_table(last_rows)}"

        return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Outreach monitor</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
{_STYLE}</head><body>
<h1>Outreach monitor</h1>
<p><a href="/control">Back to controls</a> &middot; <a href="/monitor">Refresh</a></p>
<p>Sending: <strong style="color:{colour}">{state}</strong> &middot; as {_e(sender_label)}
 &middot; limit {cfg['daily_limit']} a day &middot; next run {_fmt(run_at)} (NZ)</p>

<div class="card">
<h2>Look up an address</h2>
<form method="get" action="/monitor">
<input type="search" name="email" value="{_e(email)}" placeholder="name@company.com" size="40">
<button type="submit">Look up</button>
</form>
<p class="muted">Replies are recorded by hand (POST /outreach/replied) until WF3 exists.</p>
</div>
{lookup_html}

<div class="card">
<h2>Next batch (preview, {_fmt(run_at)})</h2>
{blockers_html}
<p>{len(plan['items'])} email(s) would go out &middot; {plan['ready_total']} contact(s) ready
 &middot; {plan['held_back']} held back by the daily limit</p>
{next_html}
<p class="muted">Preview only: nothing is queued. The real list is worked out again when WF2 runs, so late replies or suppressions will change it.</p>
</div>

<div class="card">
<h2>{_e(last_title)}</h2>
{last_html}
</div>
</body></html>"""
    finally:
        db.close()