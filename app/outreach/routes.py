from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.database.database import SessionLocal
from app.database.models import Contact, Outreach, Response, Suppression
from app.outreach.queue import build_batch, nz_today, to_nz_date

router = APIRouter(prefix="/outreach", tags=["outreach"])


class FailedPayload(BaseModel):
    error: str = "send failed"


class SuppressPayload(BaseModel):
    email: str
    reason: str = "unsubscribe"


class RepliedPayload(BaseModel):
    email: str
    body: str = ""
    intent: str = "MANUAL"


@router.post("/next-batch")
def next_batch():
    db = SessionLocal()
    try:
        return build_batch(db)
    finally:
        db.close()


@router.post("/{outreach_id}/sent")
def mark_sent(outreach_id: int):
    db = SessionLocal()
    try:
        row = db.get(Outreach, outreach_id)
        if not row:
            raise HTTPException(status_code=404, detail="No such outreach row")
        row.delivery_status = "sent"
        row.sent_at = datetime.now(timezone.utc)
        row.error = None
        db.commit()
        return {"ok": True}
    finally:
        db.close()


@router.post("/{outreach_id}/failed")
def mark_failed(outreach_id: int, payload: FailedPayload):
    db = SessionLocal()
    try:
        row = db.get(Outreach, outreach_id)
        if not row:
            raise HTTPException(status_code=404, detail="No such outreach row")
        row.delivery_status = "failed"
        row.error = payload.error[:500]
        db.commit()
        return {"ok": True}
    finally:
        db.close()


@router.post("/suppress")
def suppress(payload: SuppressPayload):
    email = payload.email.strip().lower()
    db = SessionLocal()
    try:
        if not db.query(Suppression).filter(Suppression.email == email).first():
            db.add(Suppression(email=email, reason=payload.reason, source="api"))
            db.commit()
        return {"suppressed": email}
    finally:
        db.close()


@router.post("/replied")
def replied(payload: RepliedPayload):
    email = payload.email.strip().lower()
    db = SessionLocal()
    try:
        contact = db.query(Contact).filter(Contact.email == email).first()
        if not contact:
            raise HTTPException(status_code=404, detail="No contact with that email")
        db.add(Response(
            contact_id=contact.id, body=payload.body or "(logged manually)",
            intent=payload.intent, next_action="HUMAN_HANDOFF",
        ))
        db.commit()
        return {"stopped": email}
    finally:
        db.close()


@router.get("/status")
def status():
    db = SessionLocal()
    try:
        today = nz_today()
        rows = db.query(Outreach).all()
        return {
            "queued": sum(1 for r in rows if r.delivery_status == "queued"),
            "failed": sum(1 for r in rows if r.delivery_status == "failed"),
            "sent_total": sum(1 for r in rows if r.delivery_status == "sent"),
            "sent_today": sum(
                1 for r in rows
                if r.delivery_status == "sent" and r.sent_at and to_nz_date(r.sent_at) == today
            ),
        }
    finally:
        db.close()

@router.get("/log")
def log(limit: int = 50):
    db = SessionLocal()
    try:
        rows = (
            db.query(Outreach, Contact)
            .join(Contact, Outreach.contact_id == Contact.id)
            .order_by(Outreach.id.desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "id": o.id,
                "to": c.email,
                "step": o.sequence_no,
                "status": o.delivery_status,
                "sender": o.sender,
                "subject": o.subject,
                "sent_at_utc": o.sent_at.isoformat() if o.sent_at else None,
                "error": o.error,
            }
            for o, c in rows
        ]
    finally:
        db.close()