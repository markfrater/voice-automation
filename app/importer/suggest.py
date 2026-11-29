import difflib
import re
from dataclasses import dataclass

from app.importer.fields import TARGET_BY_KEY, TARGETS, Target

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
URLISH_RE = re.compile(r"^(https?://)?([a-z0-9-]+\.)+[a-z]{2,}(/.*)?$", re.I)
SOCIAL = ("linkedin.com", "facebook.com", "twitter.com", "instagram.com")
MIN_SCORE = 0.6


def normalise(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (header or "").lower()).strip()


@dataclass
class Suggestion:
    field: str
    header: str
    score: float
    reason: str

    @property
    def confidence(self) -> str:
        if self.score >= 0.95:
            return "high"
        return "good" if self.score >= 0.8 else "check"


def _header_score(target: Target, header: str) -> tuple[float, str]:
    norm = normalise(header)
    tokens = set(norm.split())
    if not norm or any(word in tokens for word in target.avoid):
        return 0.0, ""
    best, why = 0.0, ""
    for alias in target.aliases:
        if norm == alias:
            return 1.0, f'header matches "{alias}"'
        alias_tokens = alias.split()
        if len(alias_tokens) >= 2 and set(alias_tokens) <= tokens:
            score, reason = 0.85, f'header contains "{alias}"'
        else:
            ratio = difflib.SequenceMatcher(None, norm, alias).ratio()
            score, reason = ratio * 0.8, f'header resembles "{alias}"'
        if score > best:
            best, why = score, reason
    return best, why


def _content_score(key: str, values: list[str]) -> tuple[float, str]:
    vals = [v.strip() for v in values if v and v.strip()]
    if len(vals) < 3:
        return 0.0, ""

    def frac(test) -> float:
        return sum(1 for v in vals if test(v)) / len(vals)

    if key == "email":
        f = frac(lambda v: bool(EMAIL_RE.match(v)))
        if f >= 0.6:
            return 0.6 + 0.35 * f, f"values look like email addresses ({f:.0%})"
    elif key == "website":
        f = frac(lambda v: bool(URLISH_RE.match(v)) and "@" not in v
                 and not any(s in v.lower() for s in SOCIAL))
        if f >= 0.7:
            return 0.5 + 0.3 * f, f"values look like websites ({f:.0%})"
    elif key == "linkedin_url":
        f = frac(lambda v: "linkedin.com/in/" in v.lower())
        if f >= 0.6:
            return 0.9, f"values look like LinkedIn profiles ({f:.0%})"
    return 0.0, ""


def suggest_mapping(headers: list[str], samples: dict[str, list[str]]) -> dict[str, Suggestion]:
    candidates: list[Suggestion] = []
    for target in TARGETS:
        for header in headers:
            h_score, h_reason = _header_score(target, header)
            c_score, c_reason = _content_score(target.key, samples.get(header, []))
            score, reason = (c_score, c_reason) if c_score > h_score else (h_score, h_reason)
            if score >= MIN_SCORE:
                candidates.append(Suggestion(target.key, header, round(score, 2), reason))

    order = {"required": 0, "recommended": 1, "optional": 2}
    candidates.sort(key=lambda s: (-s.score, order[TARGET_BY_KEY[s.field].need]))

    chosen: dict[str, Suggestion] = {}
    used: set[str] = set()
    for s in candidates:
        if s.field in chosen or s.header in used:
            continue
        chosen[s.field] = s
        used.add(s.header)
    if "first_name" in chosen and "last_name" in chosen:
        chosen.pop("full_name", None)
    return chosen