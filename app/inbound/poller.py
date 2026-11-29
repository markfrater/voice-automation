"""Fetch unread mail from the Gmail label over IMAP (standard library only)."""
import email
import imaplib
from email import policy
from typing import Any, Callable

from app.config import settings


def _content(part) -> str:
    try:
        return part.get_content()
    except Exception:  # odd charsets etc.
        payload = part.get_payload(decode=True) or b""
        return payload.decode(part.get_content_charset() or "utf-8", "replace")


def _to_payload(msg) -> dict[str, Any]:
    plain = msg.get_body(preferencelist=("plain",))
    html = msg.get_body(preferencelist=("html",))
    text = _content(plain) if plain is not None else ""
    html_text = _content(html) if html is not None else ""

    headers: dict[str, str] = {}
    for key, value in msg.items():
        headers.setdefault(key.lower(), str(value))

    return {
        "from": str(msg.get("From", "")),
        "subject": str(msg.get("Subject", "")),
        "messageId": str(msg.get("Message-ID", "")).strip(),
        "text": text,
        "html": html_text,
        "headers": headers,
    }


def process_unseen(handler: Callable[[dict], dict], limit: int = 25) -> dict:
    """Run handler on each unread message, marking it read only after it succeeds."""
    if not settings.imap_user or not settings.imap_password:
        raise RuntimeError("IMAP_USER / IMAP_PASSWORD are not set")

    results: list[dict] = []
    errors: list[str] = []
    uids: list[bytes] = []

    imap = imaplib.IMAP4_SSL(settings.imap_host, timeout=30)
    try:
        imap.login(settings.imap_user, settings.imap_password)
        status, _ = imap.select(f'"{settings.imap_mailbox}"')
        if status != "OK":
            raise RuntimeError(f"Could not open mailbox '{settings.imap_mailbox}'")

        status, data = imap.uid("SEARCH", None, "UNSEEN")
        if status == "OK" and data and data[0]:
            uids = data[0].split()[:limit]

        for uid in uids:
            try:
                status, parts = imap.uid("FETCH", uid, "(BODY.PEEK[])")  # PEEK: doesn't mark read
                raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                if raw is None:
                    raise RuntimeError("empty fetch")
                msg = email.message_from_bytes(raw, policy=policy.default)
                results.append(handler(_to_payload(msg)))
                imap.uid("STORE", uid, "+FLAGS", "(\\Seen)")
            except Exception as exc:  # left unread, so the next poll retries it
                errors.append(f"uid {uid.decode()}: {exc}")
    finally:
        try:
            imap.logout()
        except Exception:
            pass

    return {"checked": len(uids), "results": results, "errors": errors}