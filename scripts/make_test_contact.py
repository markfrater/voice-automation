import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database.database import SessionLocal, init_db
from app.database.models import Company, Contact, ContactPermission

if len(sys.argv) != 2:
    raise SystemExit("Usage: python scripts/make_test_contact.py you@example.com")

email = sys.argv[1].lower()
init_db()
db = SessionLocal()

company = db.query(Company).filter(Company.domain == "test-carrier.invalid").first()
if not company:
    company = Company(
        name="Test Carrier Ltd", domain="test-carrier.invalid",
        website="https://test-carrier.invalid", source="test", company_score=90,
        score_rationale=json.dumps([{"signal": "Test company", "points": 0}]),
    )
    db.add(company)
    db.flush()

if not db.query(Contact).filter(Contact.email == email).first():
    contact = Contact(
        company_id=company.id, first_name="Test", last_name="Contact",
        job_title="Head of Voice", email=email, contact_score=96,
        email_status="test", email_source="test",
    )
    db.add(contact)
    db.flush()
    db.add(ContactPermission(
        contact_id=contact.id, consent_status="express",
        source_type="test", notes="Own address, test send",
    ))
db.commit()
db.close()
print(f"Test contact ready: {email}")