STEPS = {
    1: {
        "subject": "NZ/AU voice routing",
        "body": (
            "Hi {first_name},\n\n"
            "Quick question: are you the person who looks after NZ/Australia voice "
            "routing and carrier selection at {company}?\n\n"
            "If not, a pointer to the right person would be much appreciated.\n\n"
            "Thanks,\n{from_name}"
        ),
    },
    2: {
        "subject": "NZ/AU termination benchmark",
        "body": (
            "Hi {first_name},\n\n"
            "Following up on my earlier note. I work with international carriers to "
            "benchmark their current NZ/Australia termination against a direct routing "
            "alternative. There's no obligation, and if there's no commercial advantage "
            "I'll say so.\n\n"
            "Would a quick comparison be useful?\n\n"
            "{from_name}"
        ),
    },
    3: {
        "subject": "Closing the loop on NZ/AU routing",
        "body": (
            "Hi {first_name},\n\n"
            "Last note from me on this. If NZ/AU routing isn't something you look "
            "after, I'd be grateful if you could point me to the right person. "
            "Otherwise I'll leave it here.\n\n"
            "Thanks either way,\n{from_name}"
        ),
    },
}

FOOTER = (
    "\n\n--\n{from_name}\n{business}\n{address}\n\n"
    "I'm contacting you because of your role at {company} in carrier/voice services. "
    "If you'd rather not hear from me, reply \"unsubscribe\" and I'll stop straight away."
)


def render(step: int, contact, company_name: str | None, sender: dict) -> tuple[str, str]:
    ctx = {
        "first_name": (contact.first_name or "").strip() or "there",
        "company": company_name or "your company",
        "from_name": sender["from_name"],
        "business": sender["business"],
        "address": sender["address"],
    }
    tpl = STEPS[step]
    return tpl["subject"].format(**ctx), (tpl["body"] + FOOTER).format(**ctx)