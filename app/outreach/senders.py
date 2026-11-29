"""Sender profiles. Fill in every TODO before enabling sending."""

SENDERS = {
    "interconnex": {
        "label": "mark@interconnex.nz",
        "from_address": "mark@interconnex.nz",
        "from_name": "Mark Frater",
        "business": "Interconnex NZ",
        "address": "15 Wright Road, Point Chevalier, Auckland 1022, New Zealand",
        "mailer": "smtp",  # which n8n send node handles it: "smtp" or "outlook"
    },
    "devoli": {
        "label": "mark@devoli.com",
        "from_address": "mark@devoli.com",
        "from_name": "Mark Frater",
        "business": "Devoli Limited",
        "mailer": "outlook",
    },
}

DEFAULT_SENDER = "interconnex"


def profile_problems(key: str) -> list[str]:
    profile = SENDERS.get(key)
    if profile is None:
        return [f"unknown sender '{key}'"]
    return [
        f"{field} still says TODO"
        for field, value in profile.items()
        if "TODO" in str(value)
    ]