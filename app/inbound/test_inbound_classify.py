from app.inbound.classify import classify_message, extract_message

QUOTED = (
    "On Mon, 23 Nov 2026 at 09:31, Mark Frater <mark@interconnex.nz> wrote:\n"
    "> Hi Test,\n"
    "> If you'd rather not hear from me, reply \"unsubscribe\" and I'll stop straight away.\n"
)


def _classify(**fields):
    base = {"from": "Jane Doe <jane@carrier.example>", "subject": "Re: NZ/AU voice routing",
            "text": "", "headers": {}}
    base.update(fields)
    return classify_message(extract_message(base))


def test_quoted_unsubscribe_footer_is_not_an_unsubscribe():
    r = _classify(text="Yes that's me. What rates can you offer?\n\n" + QUOTED)
    assert (r["kind"], r["intent"]) == ("reply", "PRICE_REQUEST")
    assert "unsubscribe" not in r["reply_text"].lower()


def test_outlook_original_message_is_stripped():
    r = _classify(text="Sounds interesting.\n\n-----Original Message-----\nFrom: Mark\nSent: x\nreply unsubscribe")
    assert r["intent"] == "REPLY"


def test_real_unsubscribe():
    assert _classify(text="Please remove me from your list.")["intent"] == "UNSUBSCRIBE"


def test_wrong_person():
    assert _classify(text="I'm not the right person for this, try Sam.")["intent"] == "WRONG_PERSON"


def test_out_of_office_subject():
    assert _classify(subject="Automatic reply: NZ/AU voice routing")["kind"] == "auto_reply"


def test_auto_submitted_header():
    assert _classify(headers={"auto-submitted": "auto-replied"})["kind"] == "auto_reply"


def test_bounce():
    r = _classify(**{"from": "Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
                     "subject": "Delivery Status Notification (Failure)"})
    assert r["kind"] == "bounce"
    