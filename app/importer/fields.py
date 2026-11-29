"""Database fields the importer can fill, and the header names we recognise for each."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Target:
    key: str
    label: str
    need: str            # "required", "recommended" or "optional"
    help: str
    aliases: tuple[str, ...]
    avoid: tuple[str, ...] = ()   # header words that rule a column out


TARGETS: list[Target] = [
    Target("email", "Email address", "required",
           "Who we email. Rows without a valid email are skipped.",
           ("email", "work email", "email address", "e mail", "business email",
            "primary email", "contact email")),
    Target("first_name", "First name", "recommended",
           "Used in the greeting; falls back to 'there'.",
           ("first name", "firstname", "given name"), ("company",)),
    Target("last_name", "Last name", "recommended", "",
           ("last name", "lastname", "surname", "family name"), ("company",)),
    Target("full_name", "Full name", "optional",
           "Only used if first and last name aren't mapped; split on the first space.",
           ("full name", "contact name", "person name"), ("company", "organization", "organisation")),
    Target("job_title", "Job title", "recommended", "Drives the lead score.",
           ("title", "job title", "position", "role"), ("company",)),
    Target("company_name", "Company name", "recommended", "",
           ("company", "company name", "organization", "organisation", "account name", "employer")),
    Target("website", "Company website or domain", "recommended",
           "Identifies the company. If unmapped, the email domain is used (free-mail addresses are then skipped).",
           ("website", "company website", "company domain", "domain", "web site", "company url"),
           ("linkedin", "facebook", "twitter", "instagram")),
    Target("country", "Person's country", "optional", "",
           ("country", "person country", "contact country"), ("company",)),
    Target("company_country", "Company country", "optional", "",
           ("company country", "organization country", "hq country")),
    Target("industry", "Industry", "optional", "",
           ("industry", "company industry", "sector")),
    Target("description", "Company description", "optional", "",
           ("short description", "description", "company description", "seo description", "company bio")),
    Target("phone", "Phone", "optional", "",
           ("work direct phone", "direct phone", "mobile phone", "phone", "mobile", "work phone", "phone number"),
           ("corporate", "company")),
    Target("linkedin_url", "Person's LinkedIn URL", "optional", "",
           ("person linkedin url", "linkedin url", "linkedin profile", "linkedin"),
           ("company", "organization", "organisation")),
    Target("email_status", "Email status", "optional",
           "Lets you skip unverified addresses.",
           ("email status", "email verification", "verification status", "email validity", "email quality")),
]

TARGET_BY_KEY = {t.key: t for t in TARGETS}
REQUIRED_KEYS = [t.key for t in TARGETS if t.need == "required"]
