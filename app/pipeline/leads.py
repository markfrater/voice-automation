import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException
from sqlalchemy import or_

from app.config import settings
from app.database.database import SessionLocal
from app.database.models import Company, Contact, Evidence
from app.discovery.crawler import crawl_domain
from app.importer.engine import (  # noqa: F401  (FREE_MAIL is re-exported for other modules)
    FREE_MAIL, find_profile, import_rows, move_to_processed, read_csv, resolve_mapping,
)
from app.scoring.rules import lead_score, score_evidence

router = APIRouter(prefix="/leads", tags=["leads"])
_scoring_lock = asyncio.Lock()


@router.post("/import")
def import_leads():
    """Import every inbox file that matches a saved mapping; leave the rest for /import."""
    inbox = Path(settings.leads_inbox_dir)
    inbox.mkdir(parents=True, exist_ok=True)
    summary = {"files": 0, "imported": [], "needs_mapping": [], "errors": []}
    db = SessionLocal()
    try:
        for path in sorted(inbox.glob("*.csv")):
            try:
                headers, rows = read_csv(path)
            except Exception as exc:
                summary["errors"].append(f"{path.name}: {exc}")
                continue
            profile = find_profile(db, headers)
            if profile is None:
                summary["needs_mapping"].append(path.name)
                continue
            mapping = resolve_mapping(json.loads(profile.mapping_json), headers)
            options = json.loads(profile.options_json or "{}")
            result = import_rows(
                db, rows, mapping, profile.name, path.name,
                require_verified=bool(options.get("require_verified")),
            )
            profile.last_used_at = datetime.now(timezone.utc)
            db.commit()
            move_to_processed(path)
            summary["files"] += 1
            summary["imported"].append({"file": path.name, "profile": profile.name, **result})
        return summary
    finally:
        db.close()


def _pending_query(db):
    return db.query(Company).filter(
        Company.score_rationale.is_(None),
        or_(Company.source.is_(None), Company.source.notin_(["demo", "test"])),
    )


async def _crawl_and_score(db, company):
    pages = await crawl_domain(company.domain)  # returns [] on failure

    if not pages:
        company.company_score = 0
        company.score_rationale = json.dumps(
            [{"signal": "Crawl failed or no pages", "points": 0}]
        )
    else:
        for page in {p["url"]: p for p in pages}.values():
            ev = db.query(Evidence).filter(
                Evidence.company_id == company.id, Evidence.url == page["url"]
            ).first()
            if ev:
                ev.page_title = page["title"]
                ev.text = page["text"]
                ev.relevance_score = page["score"]
                ev.collected_at = datetime.now(timezone.utc)
            else:
                db.add(Evidence(
                    company_id=company.id, url=page["url"], page_title=page["title"],
                    evidence_type="website", text=page["text"],
                    relevance_score=page["score"],
                ))
        db.flush()
        texts = [t for (t,) in db.query(Evidence.text).filter(Evidence.company_id == company.id)]
        scores = score_evidence(texts)
        company.nz_relevance = scores["nz_relevance"]
        company.au_relevance = scores["au_relevance"]
        company.voice_relevance = scores["voice_relevance"]
        company.company_score = scores["company_score"]
        company.score_rationale = json.dumps(scores["score_rationale"])

    for contact in company.contacts:
        contact.contact_score = lead_score(company.company_score, contact.job_title)
    db.commit()
    return {"domain": company.domain, "pages": len(pages), "company_score": company.company_score}


@router.post("/score-pending")
async def score_pending(limit: int = 25):
    if _scoring_lock.locked():
        raise HTTPException(status_code=409, detail="Scoring already running")
    async with _scoring_lock:
        db = SessionLocal()
        try:
            companies = _pending_query(db).order_by(Company.id).limit(limit).all()
            results = [await _crawl_and_score(db, c) for c in companies]
            return {"processed": len(results), "remaining": _pending_query(db).count(), "companies": results}
        finally:
            db.close()


@router.get("/qualified")
def qualified(min_score: int | None = None):
    threshold = settings.outreach_score_threshold if min_score is None else min_score
    db = SessionLocal()
    try:
        rows = (
            db.query(Contact, Company)
            .join(Company, Contact.company_id == Company.id)
            .filter(Contact.contact_score >= threshold, Contact.email.isnot(None))
            .order_by(Contact.contact_score.desc())
            .all()
        )
        return [
            {
                "company": c.name, "domain": c.domain,
                "contact": f"{p.first_name or ''} {p.last_name or ''}".strip(),
                "title": p.job_title, "email": p.email,
                "lead_score": p.contact_score, "company_score": c.company_score,
                "rationale": json.loads(c.score_rationale) if c.score_rationale else [],
            }
            for p, c in rows
        ]
    finally:
        db.close()
        