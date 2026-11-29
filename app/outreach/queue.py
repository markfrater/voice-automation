from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import holidays
from fastapi import HTTPException
from sqlalchemy import or_

from app.config import settings
from app.database.models import (
    Contact, ContactPermission, Outreach, Response, Suppression,
)
from app.outreach.senders import SENDERS, profile_problems
from app.outreach.sequence_copy import render
from app.pipeline.control import read_settings

NZ = ZoneInfo("Pacific/Auckland")
SEQUENCE_LENGTH = 3
GAP_WORKING_DAYS = 3
MAX_FAILURES = 2
BAD_EMAIL_STATUSES = {"bounced", "invalid"}

# Consent states we refuse to send to. "unknown" (what imports get) is allowed.
# Whether Apollo-sourced business addresses count as deemed/inferred consent is a
# legal judgement this code can't verify. Tighten this once you've taken advice.
BLOCKED_CONSENT = {"not_permitted", "suppressed"}

# Keep in step with the WF2 schedule in n8n (weekdays 9:30, NZ time).
WF2_RUN_TIME = time(9, 30)

# National public holidays only (regional ones like Auckland Anniversary are not included).
_NZ_HOLIDAYS = holidays.country_holidays("NZ")


def nz_today() -> date:
    return datetime.now(NZ).date()


def to_nz_date(dt: datetime) -> date:
    if dt.tzinfo is None:  # stored as naive UTC
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(NZ).date()


def is_working_day(d: date) -> bool:
    return d.weekday() < 5 and d not in _NZ_HOLIDAYS


def add_working_days(start: date, days: int) -> date:
    d = start
    while days > 0:
        d += timedelta(days=1)
        if is_working_day(d):
            days -= 1
    return d


def next_run_time() -> datetime:
    """When WF2 will next run (assumes weekdays at WF2_RUN_TIME, NZ working days only)."""
    now = datetime.now(NZ)
    d = now.date()
    if is_working_day(d) and now.time() < WF2_RUN_TIME:
        return datetime.combine(d, WF2_RUN_TIME, tzinfo=NZ)
    return datetime.combine(add_working_days(d, 1), WF2_RUN_TIME, tzinfo=NZ)


def _block_reason(db, contact) -> str | None:
    """Why this contact must not be emailed, or None if nothing blocks them."""
    email = (contact.email or "").strip().lower()
    if not email:
        return "no email address"
    if contact.email_status in BAD_EMAIL_STATUSES:
        return f"email marked {contact.email_status}"

    reply = (
        db.query(Response)
        .filter(Response.contact_id == contact.id)
        .order_by(Response.id.desc())
        .first()
    )
    if reply:
        return f"a reply was recorded on {to_nz_date(reply.received_at).isoformat()}"

    domain = email.rsplit("@", 1)[-1]
    sup = db.query(Suppression).filter(
        or_(Suppression.email == email, Suppression.domain == domain)
    ).first()
    if sup:
        return f"on the suppression list ({sup.reason})"

    perm = (
        db.query(ContactPermission)
        .filter(ContactPermission.contact_id == contact.id)
        .order_by(ContactPermission.id.desc())
        .first()
    )
    if perm is not None and perm.consent_status in BLOCKED_CONSENT:
        return f"consent status is {perm.consent_status}"
    return None


def _contact_blocked(db, contact) -> bool:
    return _block_reason(db, contact) is not None


def _sequence_state(db, contact, on_date: date) -> dict:
    rows = db.query(Outreach).filter(Outreach.contact_id == contact.id).all()
    if any(r.delivery_status == "queued" for r in rows):
        return {"state": "in_flight", "step": None, "due_on": None,
                "reason": "an email is queued and waiting to be confirmed sent"}
    if sum(1 for r in rows if r.delivery_status == "failed") >= MAX_FAILURES:
        return {"state": "stopped", "step": None, "due_on": None,
                "reason": f"{MAX_FAILURES} send attempts failed"}
    sent = [r for r in rows if r.delivery_status == "sent" and r.sent_at]
    if not sent:
        return {"state": "ready", "step": 1, "due_on": on_date,
                "reason": "no email sent yet"}
    last = max(sent, key=lambda r: r.sequence_no)
    if last.sequence_no >= SEQUENCE_LENGTH:
        return {"state": "complete", "step": None, "due_on": None,
                "reason": "all three emails have been sent"}
    step = last.sequence_no + 1
    due_on = add_working_days(to_nz_date(last.sent_at), GAP_WORKING_DAYS)
    state = "ready" if on_date >= due_on else "waiting"
    return {"state": state, "step": step, "due_on": due_on,
            "reason": f"email {step} due {due_on.isoformat()}"}


def _next_step(db, contact, on_date: date) -> int | None:
    seq = _sequence_state(db, contact, on_date)
    return seq["step"] if seq["state"] == "ready" else None


def explain_contact(db, contact, on_date: date | None = None) -> dict:
    """Plain-English verdict on one contact, using the same rules as the queue."""
    today = on_date or nz_today()
    block = _block_reason(db, contact)
    seq = _sequence_state(db, contact, today)
    score = contact.contact_score or 0

    if block:
        return {"verdict": "STOPPED", "headline": f"Automated sending is stopped: {block}."}
    if seq["state"] == "stopped":
        return {"verdict": "STOPPED", "headline": f"Automated sending is stopped: {seq['reason']}."}
    if seq["state"] == "complete":
        return {"verdict": "COMPLETE", "headline": "The three-email sequence has finished. Nothing more will be sent."}
    if score < settings.outreach_score_threshold:
        return {"verdict": "NOT QUEUED",
                "headline": f"Lead score {score} is below the {settings.outreach_score_threshold} threshold, so this contact is never queued."}
    if seq["state"] == "in_flight":
        return {"verdict": "IN FLIGHT", "headline": "An email is queued and waiting for n8n to confirm it was sent."}
    if seq["state"] == "waiting":
        return {"verdict": "WAITING",
                "headline": f"Email {seq['step']} is due on {seq['due_on'].strftime('%a %d %b %Y')}."}
    return {"verdict": "READY",
            "headline": f"Email {seq['step']} is due now. It goes out in the next batch if sending is on and the daily limit has room."}


def _item(row: Outreach) -> dict:
    profile = SENDERS[row.sender]
    contact = row.contact
    return {
        "outreach_id": row.id,
        "sequence_no": row.sequence_no,
        "sender": row.sender,
        "mailer": profile["mailer"],
        "from_address": profile["from_address"],
        "from_name": profile["from_name"],
        "to": contact.email,
        "subject": row.subject,
        "body": row.body,
        "company": contact.company.name if contact.company else None,
    }


def _preview(contact, step: int, subject: str, body: str, sender_key: str) -> dict:
    profile = SENDERS[sender_key]
    return {
        "outreach_id": None,
        "sequence_no": step,
        "sender": sender_key,
        "mailer": profile["mailer"],
        "from_address": profile["from_address"],
        "from_name": profile["from_name"],
        "to": contact.email,
        "subject": subject,
        "body": body,
        "company": contact.company.name if contact.company else None,
    }


def build_batch(db, dry_run: bool = False, on_date: date | None = None) -> dict:
    """Live mode queues emails for n8n. dry_run=True only computes the plan and writes nothing."""
    cfg = read_settings(db)
    today = on_date or nz_today()
    sender_key = cfg["active_sender"]
    profile = SENDERS.get(sender_key)
    problems = profile_problems(sender_key)
    blockers: list[str] = []

    if not cfg["sending_enabled"]:
        if not dry_run:
            return {"reason": "sending is switched off", "items": []}
        blockers.append("sending is switched off")
    if not is_working_day(today):
        if not dry_run:
            return {"reason": "not a NZ working day", "items": []}
        blockers.append("not a NZ working day")
    if problems:
        message = f"Sender profile '{sender_key}' incomplete: {', '.join(problems)}"
        if not dry_run:
            raise HTTPException(status_code=409, detail=message)
        blockers.append(message)
    if profile is None:  # can only happen in a dry run (live mode raised above)
        return {"items": [], "blockers": blockers, "capacity": 0,
                "ready_total": 0, "held_back": 0, "sender": sender_key,
                "daily_limit": cfg["daily_limit"], "on_date": today.isoformat()}

    sent_rows = db.query(Outreach.sent_at).filter(
        Outreach.delivery_status == "sent", Outreach.sent_at.isnot(None)
    ).all()
    sent_on_day = sum(1 for (ts,) in sent_rows if to_nz_date(ts) == today)
    remaining = cfg["daily_limit"] - sent_on_day
    if remaining <= 0:
        if not dry_run:
            return {"reason": "daily limit reached", "sent_today": sent_on_day, "items": []}
        blockers.append("daily limit reached")
        remaining = 0

    # Re-offer anything queued but never confirmed sent (at-least-once delivery).
    items: list[dict] = []
    for row in (
        db.query(Outreach)
        .filter(Outreach.delivery_status == "queued")
        .order_by(Outreach.id)
        .all()
    ):
        if _contact_blocked(db, row.contact):
            if not dry_run:
                row.delivery_status = "cancelled"
                row.error = "contact replied, was suppressed or blocked before sending"
        elif len(items) < remaining:
            items.append(_item(row))
    if not dry_run:
        db.commit()

    room = max(remaining - len(items), 0)
    followups, fresh = [], []
    candidates = (
        db.query(Contact)
        .filter(
            Contact.contact_score >= settings.outreach_score_threshold,
            Contact.email.isnot(None),
        )
        .order_by(Contact.contact_score.desc())
        .all()
    )
    for contact in candidates:
        if _contact_blocked(db, contact):
            continue
        step = _next_step(db, contact, today)
        if step is None:
            continue
        (fresh if step == 1 else followups).append((contact, step))

    ready = followups + fresh  # follow-ups first
    for contact, step in ready[:room]:
        company_name = contact.company.name if contact.company else None
        subject, body = render(step, contact, company_name, profile)
        if dry_run:
            items.append(_preview(contact, step, subject, body, sender_key))
        else:
            row = Outreach(
                contact_id=contact.id, channel="email", sequence_no=step,
                subject=subject, body=body, delivery_status="queued", sender=sender_key,
            )
            db.add(row)
            db.flush()
            items.append(_item(row))
    if not dry_run:
        db.commit()
        return {"reason": "ok", "sent_today": sent_on_day, "items": items}

    return {
        "items": items,
        "blockers": blockers,
        "capacity": remaining,
        "ready_total": len(ready),
        "held_back": max(len(ready) - room, 0),
        "sender": sender_key,
        "daily_limit": cfg["daily_limit"],
        "on_date": today.isoformat(),
    }