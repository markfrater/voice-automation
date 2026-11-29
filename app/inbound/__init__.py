"""Deterministic classification of inbound mail. No database access here."""
import re
from email.utils import parseaddr
from typing import Any

from bs4 import BeautifulSoup

MAX_TEXT = 20000

BOUNCE_SENDER_PREFIXES = ("mailer-daemon", "postmaster")
BOUNCE_SUBJECT_HINTS = (
    "delivery status notification", "undeliverable", "undelivered mail",
    "mail delivery failed", "mail delivery system", "returned mail",
    "delivery failure", "failure notice", "delivery has failed",
)
AUTO_SUBJECT_HINTS = (
    "automatic reply", "auto-reply", "autoreply", "auto reply", "auto response",
    "out of office", "out-of-office", "away from the office", "on annual leave",
)

UNSUB = re.compile(
    r"\b(unsubscribe|remove me|remove my (e-?mail|address|name)|take me off|opt[- ]?out|"
    r"stop (e-?mailing|contacting|sending|messaging)|do not (contact|e-?mail)|"
    r"don't (contact|e-?mail)|no more e-?mails?)\b"
)
WRONG = re.compile(
    r"\b(wrong person|not the (right|correct) (person|contact)|no longer (with|at|works?|employed)|"
    r"(has|have) left( the company| us)?|left the company|"
    r"(i|we) (don't|do not) (handle|look after|deal with|manage)|"
    r"not (my|our) (area|department|responsibility)|not responsible for)\b"
)
NOT_INT = re.compile(
    r"\b(not interested|no thanks|no thank you|not relevant|not looking|(don't|do not) need)\b"
)
PRICE = re.compile(
    r"\b(rates?|pric(e|es|ing)|quote|per[- ]min(ute)?|how much|rate ?(card|sheet)|cost)\b"
)

# Everything from the first of these markers onwards is quoted history, not the reply.
_QUOTE_MARKERS = [
    re.compile(r"^\s*on\b.{5,250}?\bwrote:\s*$", re.I | re.M | re.S),
    re.compile(r"^\s*-{2,}\s*original message\s*-{2,}", re.I | re.M),
    re.compile(r"^\s*_{5,}\s*$", re.M),
    re.compile(r"^\s*from:\s.{1,300}?\b(sent|date):", re.I | re.M | re.S),
    re.compile(r"^\s*>", re.M),
]


def header_value(headers: dict, name: str) -> str:
    for key, value in (headers or {}).items():
        if str(key).lower() == name:
            text = str(value).strip().lower()
            prefix = name + ":"
            return text[len(prefix):].strip() if text.startswith(prefix) else text
    return ""


def html_to_text(html: Any) -> str:
    if not html or not isinstance(html, str):
        return ""
    return BeautifulSoup(html, "html.parser").get_text("\n")


def strip_quoted(text: str) -> str:
    cut = len(text)
    for pattern in _QUOTE_MARKERS:
        match = pattern.search(text)
        if match:
            cut = min(cut, match.start())
    return text[:cut].strip()


def _norm(text: str) -> str:
    text = text.replace("\u2019", "'").replace("\u2018", "'").lower()
    return re.sub(r"\s+", " ", text)


def extract_message(msg: dict[str, Any]) -> dict[str, Any]:
    """Normalise the item n8n's IMAP node produces (shapes vary by format and server)."""
    headers = msg.get("headers")
    if not isinstance(headers, dict):
        headers = {}

    from_address, from_name = "", ""
    raw_from = msg.get("from")
    if isinstance(raw_from, dict):
        value = raw_from.get("value")
        if isinstance(value, list) and value and isinstance(value[0], dict):
            from_address = (value[0].get("address") or "").strip().lower()
            from_name = (value[0].get("name") or "").strip()
        else:
            raw_from = raw_from.get("text") or ""
    if not from_address and isinstance(raw_from, str):
        from_name, from_address = parseaddr(raw_from)
        from_address = from_address.strip().lower()
        from_name = from_name.strip()

    text = msg.get("text") or msg.get("textPlain") or ""
    if not isinstance(text, str):
        text = ""
    if not text.strip():
        text = html_to_text(msg.get("html")) or html_to_text(msg.get("textAsHtml"))

    message_id = msg.get("messageId") or header_value(headers, "message-id") or ""
    return {
        "message_id": str(message_id).strip(),
        "from_address": from_address,
        "from_name": from_name,
        "subject": str(msg.get("subject") or ""),
        "text": text[:MAX_TEXT],
        "headers": headers,
    }


def is_bounce(from_address: str, subject: str, headers: dict) -> bool:
    local = from_address.split("@")[0]
    if any(local.startswith(p) for p in BOUNCE_SENDER_PREFIXES):
        return True
    if any(h in subject.lower() for h in BOUNCE_SUBJECT_HINTS):
        return True
    content_type = header_value(headers, "content-type")
    return "multipart/report" in content_type and "delivery-status" in content_type


def is_auto_reply(subject: str, headers: dict) -> bool:
    if any(h in subject.lower() for h in AUTO_SUBJECT_HINTS):
        return True
    auto_submitted = header_value(headers, "auto-submitted")
    if auto_submitted and auto_submitted != "no":
        return True
    if header_value(headers, "x-autoreply") or header_value(headers, "x-autorespond"):
        return True
    if header_value(headers, "precedence") in {"bulk", "junk", "auto_reply", "list"}:
        return True
    return bool(header_value(headers, "list-unsubscribe"))


def classify_message(parsed: dict[str, Any]) -> dict[str, Any]:
    if is_bounce(parsed["from_address"], parsed["subject"], parsed["headers"]):
        return {"kind": "bounce", "intent": None, "reply_text": ""}
    if is_auto_reply(parsed["subject"], parsed["headers"]):
        return {"kind": "auto_reply", "intent": None, "reply_text": ""}

    reply_text = strip_quoted(parsed["text"])
    norm = _norm(reply_text)
    if UNSUB.search(norm):
        intent = "UNSUBSCRIBE"
    elif WRONG.search(norm):
        intent = "WRONG_PERSON"
    elif NOT_INT.search(norm):
        intent = "NOT_INTERESTED"
    elif PRICE.search(norm):
        intent = "PRICE_REQUEST"
    else:
        intent = "REPLY"
    return {"kind": "reply", "intent": intent, "reply_text": reply_text}