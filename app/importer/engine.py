import csv
import json
import re
import shutil
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import or_

from app.config import settings
from app.database.models import (
    Company, Contact, ContactPermission, ImportProfile, Suppression,
)
from app.importer.suggest import normalise
from app.scoring.rules import lead_score

FREE_MAIL = {
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com",
    "me.com", "live.com", "proton.me", "protonmail.com",
}
EMAIL_OK = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
BAD_STATUSES = {"invalid", "bounced"}
ENCODINGS = ("utf-8-sig", "cp1252")


def clean_domain(value: str | None) -> str | None:
    if not value:
        return None
    v = value.strip().lower()
    if "//" not in v:
        v = "//" + v
    host = urlparse(v).netloc.split("@")[-1].split(":")[0].removeprefix("www.")
    return host if "." in host else None


def read_csv(path: Path, max_rows: int | None = None) -> tuple[list[str], list[dict[str, str]]]:
    last_error: Exception | None = None
    for encoding in ENCODINGS:
        try:
            with path.open("r", newline="", encoding=encoding) as fh:
                sample = fh.read(4096)
                fh.seek(0)
                try:
                    dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
                except csv.Error:
                    dialect = csv.excel
                reader = csv.DictReader(fh, dialect=dialect)
                headers = [h.strip() for h in (reader.fieldnames or []) if h and h.strip()]
                rows: list[dict[str, str]] = []
                for raw in reader:
                    rows.append({k.strip(): v.strip() for k, v in raw.items()
                                 if k and isinstance(v, str)})
                    if max_rows and len(rows) >= max_rows:
                        break
            return headers, rows
        except UnicodeDecodeError as exc:
            last_error = exc
    raise ValueError(f"Could not decode {path.name}: {last_error}")


def sample_values(rows, headers, n: int = 30) -> dict[str, list[str]]:
    samples: dict[str, list[str]] = {h: [] for h in headers}
    for row in rows:
        for h in headers:
            value = row.get(h, "")
            if value and len(samples[h]) < n:
                samples[h].append(value[:80])
        if all(len(v) >= n for v in samples.values()):
            break
    return samples


def resolve_mapping(mapping: dict[str, str], headers: list[str]) -> dict[str, str]:
    """Translate a saved mapping onto this file's actual header spellings."""
    lookup = {normalise(h): h for h in headers}
    return {field: lookup[normalise(h)] for field, h in mapping.items() if normalise(h) in lookup}


def find_profile(db, headers: list[str]) -> ImportProfile | None:
    """The saved mapping whose columns are all present in this file (most specific wins)."""
    present = {normalise(h) for h in headers}
    best, best_key = None, None
    for profile in db.query(ImportProfile).all():
        mapping = json.loads(profile.mapping_json)
        if "email" not in mapping:
            continue
        if all(normalise(h) in present for h in mapping.values()):
            key = (len(mapping), profile.last_used_at or profile.created_at)
            if best is None or key > best_key:
                best, best_key = profile, key
    return best


def save_profile(db, name: str, mapping: dict[str, str], options: dict) -> None:
    profile = db.query(ImportProfile).filter(ImportProfile.name == name).first()
    if profile is None:
        profile = ImportProfile(name=name, mapping_json="{}")
        db.add(profile)
    profile.mapping_json = json.dumps(mapping)
    profile.options_json = json.dumps(options)
    profile.last_used_at = datetime.now(timezone.utc)


def move_to_processed(path: Path) -> None:
    processed = Path(settings.leads_processed_dir)
    processed.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    shutil.move(str(path), str(processed / f"{stamp}_{path.name}"))


def _get(row: dict, mapping: dict, field: str) -> str:
    header = mapping.get(field)
    return (row.get(header) or "").strip() if header else ""


def import_rows(db, rows, mapping, source: str, filename: str,
                require_verified: bool = False, dry_run: bool = False) -> dict:
    """Create companies and contacts from rows. dry_run counts everything, then rolls back."""
    stats = {"rows": 0, "new_companies": 0, "new_contacts": 0, "duplicate_contacts": 0}
    skipped: dict[str, int] = defaultdict(int)
    examples: dict[str, list[str]] = defaultdict(list)

    def skip(reason: str, example: str) -> None:
        skipped[reason] += 1
        if len(examples[reason]) < 3:
            examples[reason].append(example)

    for number, row in enumerate(rows, start=2):  # row 1 is the header line
        stats["rows"] += 1
        email = _get(row, mapping, "email").lower()
        if not email:
            skip("no_email", f"row {number}")
            continue
        if not EMAIL_OK.match(email):
            skip("invalid_email", email)
            continue

        status = _get(row, mapping, "email_status").lower()
        if status in BAD_STATUSES:
            skip("bad_email_status", f"{email} ({status})")
            continue
        if require_verified and status != "verified":
            skip("not_verified", f"{email} ({status or 'blank'})")
            continue

        domain = clean_domain(_get(row, mapping, "website")) or clean_domain(email.split("@", 1)[1])
        if not domain or domain in FREE_MAIL:
            skip("no_company_domain", email)
            continue
        if db.query(Suppression).filter(
            or_(Suppression.email == email, Suppression.domain == domain)
        ).first():
            skip("suppressed", email)
            continue
        if db.query(Contact).filter(Contact.email == email).first():
            stats["duplicate_contacts"] += 1
            continue

        country = _get(row, mapping, "country") or None
        company = db.query(Company).filter(Company.domain == domain).first()
        if company is None:
            company = Company(
                name=_get(row, mapping, "company_name") or domain,
                domain=domain, website=f"https://{domain}",
                country=_get(row, mapping, "company_country") or country,
                industry=_get(row, mapping, "industry") or None,
                description=_get(row, mapping, "description") or None,
                source=f"import:{source}", source_url=filename,
            )
            db.add(company)
            db.flush()
            stats["new_companies"] += 1
        else:  # fill blanks only; never overwrite what we already know
            company.industry = company.industry or _get(row, mapping, "industry") or None
            company.description = company.description or _get(row, mapping, "description") or None
            company.country = company.country or _get(row, mapping, "company_country") or country

        first = _get(row, mapping, "first_name")
        last = _get(row, mapping, "last_name")
        if not first and not last:
            parts = _get(row, mapping, "full_name").split(" ", 1)
            first, last = parts[0], (parts[1] if len(parts) > 1 else "")
        title = _get(row, mapping, "job_title")

        contact = Contact(
            company_id=company.id,
            first_name=first or None, last_name=last or None, job_title=title or None,
            email=email, phone=_get(row, mapping, "phone") or None,
            linkedin_url=_get(row, mapping, "linkedin_url") or None,
            country=country, email_status=status or None, email_source=f"import:{source}",
        )
        if company.score_rationale is not None:  # company already scored
            contact.contact_score = lead_score(company.company_score, title or None)
        db.add(contact)
        db.flush()

        # Record the source at capture. Consent stays "unknown" until we decide per
        # country; we don't assert deemed consent just because a list supplied the address.
        db.add(ContactPermission(
            contact_id=contact.id, country=country, source_type=f"csv:{source}",
            consent_status="unknown", last_checked=datetime.now(timezone.utc),
            notes=f"Imported from {filename}",
        ))
        stats["new_contacts"] += 1

    if dry_run:
        db.rollback()
    else:
        db.commit()
    return {**stats, "skipped": dict(skipped), "examples": dict(examples)}