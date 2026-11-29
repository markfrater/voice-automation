import html
import re
from datetime import datetime, timezone
from typing import Any

import imaplib
import threading

from fastapi import APIRouter, Body
from sqlalchemy import func

from app.database.database import SessionLocal
from app.database.models import Contact, InboundMessage, Outreach, Response, Suppression
from app.inbound.classify import classify_message, extract_message
from app.pipeline.leads import FREE_MAIL
from app.inbound.poller import process_unseen

router = APIRouter(prefix="/inbound", tags=["inbound"])

NOTIFY_INTENTS = {"REPLY", "PRICE_REQUEST", "WRONG_PERSON", "NOT_INTERESTED"}
LEAD_STATUS = {"NOT_INTERESTED": "UNQUALIFIED", "WRONG_PERSON": "UNQUALIFIED"}  # others: NEW

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
HARD_BOUNCE = re.compile(
    r"(\b5\.\d{1,3}\.\d{1,3}\b|address not found|user unknown|no such user|"
    r"does not exist|doesn't exist|couldn't be found|unknown recipient|recipient rejected)",
    re.I,
)


def _idle(action: str, **extra) -> dict:
    return {"action": action, "notify": False, "create_lead": False, **extra}


def _log(db, msg, contact, kind, intent, matched_by):
    db.add(InboundMessage(
        message_id=msg["message_id"] or None,
        contact_id=contact.id if contact else None,
        from_address=msg["from_address"],
        subject=msg["subject"][:500],
        kind=kind, intent=intent, matched_by=matched_by,
    ))


def _match_contact(db, sender: str):
    """Exact address first; otherwise someone else at a company we've emailed."""
    if not sender:
        return None, None
    contact = db.query(Contact).filter(func.lower(Contact.email) == sender).first()
    if contact:
        return contact, "email"
    domain = sender.rsplit("@", 1)[-1] if "@" in sender else ""
    if not domain or domain in FREE_MAIL:
        return None, None
    contact = (
        db.query(Contact)
        .join(Outreach, Outreach.contact_id == Contact.id)
        .filter(Outreach.delivery_status == "sent", Contact.email.like(f"%@{domain}"))
        .order_by(Outreach.sent_at.desc())
        .first()
    )
    return (contact, "domain") if contact else (None, None)


def _find_bounced_contact(db, text: str):
    found = {e.lower() for e in EMAIL_RE.findall(text or "")}
    if not found:
        return None
    return (
        db.query(Contact)
        .join(Outreach, Outreach.contact_id == Contact.id)
        .filter(Outreach.delivery_status == "sent", func.lower(Contact.email).in_(found))
        .order_by(Outreach.sent_at.desc())
        .first()
    )


def _handle_bounce(db, msg):
    contact = _find_bounced_contact(db, msg["text"])
    if contact is None:
        return _idle("bounce_unmatched")
    hard = bool(HARD_BOUNCE.search(msg["text"]))
    if hard:
        contact.email_status = "bounced"
    _log(db, msg, contact, "bounce" if hard else "soft_bounce", None, "bounce")
    db.commit()
    return _idle("bounce_marked" if hard else "soft_bounce_logged", contact=contact.email)


def _handle_reply(db, msg, parsed, contact, matched_by):
    intent = parsed["intent"]
    sender = msg["from_address"]
    reply_text = parsed["reply_text"] or "(no text)"
    company = contact.company

    if intent == "UNSUBSCRIBE":
        for addr in {contact.email.lower(), sender}:
            if addr and not db.query(Suppression).filter(Suppression.email == addr).first():
                db.add(Suppression(email=addr, reason="unsubscribe", source="inbound reply"))
        db.add(Response(contact_id=contact.id, body=reply_text[:5000],
                        intent=intent, next_action="SUPPRESSED"))
        action = "unsubscribed"
    else:
        db.add(Response(contact_id=contact.id, body=reply_text[:5000],
                        intent=intent, next_action="HUMAN_HANDOFF"))
        action = "reply_recorded"
    _log(db, msg, contact, "reply", intent, matched_by)
    db.commit()

    company_name = company.name if company else ""
    full_name = f"{contact.first_name or ''} {contact.last_name or ''}".strip()
    notify = intent in NOTIFY_INTENTS

    if matched_by == "email":
        lead = {"email": contact.email, "firstname": contact.first_name or "",
                "lastname": contact.last_name or "", "jobtitle": contact.job_title or "",
                "company": company_name}
    else:  # a colleague replied: the lead is the person who actually wrote
        parts = (msg["from_name"] or "").split(" ", 1)
        lead = {"email": sender, "firstname": parts[0], "lastname": parts[1] if len(parts) > 1 else "",
                "jobtitle": "", "company": company_name}

    note_text = (
        f"Outreach reply ({intent})\nSubject: {msg['subject']}\n"
        f"In reply to outreach sent to: {contact.email}"
        + (" (matched by company domain)" if matched_by == "domain" else "")
        + f"\n\n{reply_text[:3000]}"
    )
    note_html = html.escape(note_text).replace("\n", "<br>")

    return {
        "action": action, "intent": intent,
        "notify": notify, "create_lead": notify,
        "matched_by": matched_by, "sender": sender, "subject": msg["subject"],
        "contact": {"email": contact.email, "name": full_name,
                    "title": contact.job_title or "", "company": company_name},
        "reply_text": reply_text[:1500],
        "hubspot": {
            "search": {
                "filterGroups": [{"filters": [
                    {"propertyName": "email", "operator": "EQ", "value": lead["email"]}]}],
                "properties": ["email"], "limit": 1,
            },
            "create": {"properties": {**lead, "hs_lead_status": LEAD_STATUS.get(intent, "NEW")}},
            "note_properties": {
                "hs_timestamp": datetime.now(timezone.utc).isoformat(),
                "hs_note_body": note_html,
            },
        },
    }


def process_message(payload: dict[str, Any]) -> dict:
    msg = extract_message(payload)
    db = SessionLocal()
    try:
        if msg["message_id"] and db.query(InboundMessage).filter(
            InboundMessage.message_id == msg["message_id"]
        ).first():
            return _idle("duplicate")

        parsed = classify_message(msg)
        if parsed["kind"] == "bounce":
            return _handle_bounce(db, msg)

        # Anything not from a known contact is ignored and NOT stored (it's your personal mail).
        contact, matched_by = _match_contact(db, msg["from_address"])
        if contact is None:
            return _idle("ignored_unmatched")

        if parsed["kind"] == "auto_reply":
            _log(db, msg, contact, "auto_reply", None, matched_by)
            db.commit()
            return _idle("auto_reply_ignored", contact=contact.email)

        return _handle_reply(db, msg, parsed, contact, matched_by)
    finally:
        db.close()

@router.post("/process")
def process(payload: dict[str, Any] = Body(...)):
    return process_message(payload)


_poll_lock = threading.Lock()


@router.post("/poll")
def poll():
    if not _poll_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A poll is already running")
    try:
        return process_unseen(process_message)
    except (RuntimeError, imaplib.IMAP4.error, OSError) as exc:
        raise HTTPException(status_code=503, detail=f"Mailbox poll failed: {exc}")
    finally:
        _poll_lock.release()

@router.get("/log")
def inbound_log(limit: int = 50):
    db = SessionLocal()
    try:
        rows = db.query(InboundMessage).order_by(InboundMessage.id.desc()).limit(limit).all()
        return [
            {"id": r.id, "received_at_utc": r.received_at.isoformat(), "from": r.from_address,
             "subject": r.subject, "kind": r.kind, "intent": r.intent,
             "matched_by": r.matched_by, "contact_id": r.contact_id}
            for r in rows
        ]
    finally:
        db.close()
