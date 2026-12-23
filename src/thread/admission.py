"""The one place that decides what may enter memory, so the rules don't depend on the AI following instructions.

Every write path from an AI (remember, log_chat, learn_about_user, note_user_voice, report_bug) asks
`admit()` first. The user's settings are enforced here:

Saving mode (me.md `saving:`; unset means "everything" until the user picks):
                    everything   important   ask
    notes (remember)    auto        auto     only when the user asked
    chat logs           auto        auto     only when the user asked
    observations        auto        auto     only when the user asked
    voice samples       auto        asked    only when the user asked

  Voice samples are verbatim copies of the user's messages, the most invasive thing Thread collects, so
  "only important things" stops collecting them automatically.

Privacy (me.md `privacy:`):
    strict: health, money, family and relationships, personal grades and ID numbers are refused unless
            the user asked for that save. light: allowed.

Credentials are never stored: in notes, chat logs and bug reports they are replaced with
"[removed: <kind>]"; an observation or voice sample containing one is refused. Metadata that is stored
alongside (a note's folder, tags and related links, an observation's source, a chat log's app name) is
passed as `fields`: a credential there is refused, since a name or label can't be redacted into sense, and
strict privacy reads it along with the text. Links and "saved to" lists only ever point at notes that exist,
so they can't carry text of their own.

`user_asked` comes from the AI ("the user asked me to save this"). Thread can't see the conversation,
so it can't prove that claim; it is still the line between collecting on its own and doing what the
user said, and the saving rules make the AI state it explicitly for every save in "ask" mode.
"""

import re
from dataclasses import dataclass, field

from thread import secretscan

KINDS = ("note", "chat_log", "observation", "voice", "bug_report")

# Strict privacy, for notes, chat logs and observations. Narrower than the voice filter (which also drops
# links and numbers) so ordinary class notes aren't refused. A heuristic: it can miss things and flag a few.
STRICT_PERSONAL = re.compile(
    r"\b(?:therapy|therapist|psychiatr\w*|depress(?:ion|ed)|anxiety disorder|diagnos(?:ed|is)|medication|"
    r"prescription|my (?:doctor|medical|health)|"
    r"salary|my debt|in debt|student loans?|bank account|credit card|my income|"
    r"girlfriend|boyfriend|divorce|my (?:mom|dad|mother|father|parents|brother|sister)\b|"
    r"\bgpa\b|my grades?|got an? [a-f][+-]?(?= on| in)|scored \d+(?:\.\d+)? (?:on|in)|"
    r"got \d+(?:\.\d+)?\s?(?:/|out of)\s?\d+|academic probation|"
    r"social security|\bssn\b|home address|my address)",
    re.IGNORECASE)


# Observations go into every future conversation, so they must be what they claim to be: one plain sentence
# about the user. Text that reads like orders to an AI, or carries a link, is refused. Pattern-based, so a
# reworded injection can get through; the data fence around learned text (server.as_data) is the other layer.
MAX_OBSERVATION_CHARS = 300
INSTRUCTION_LIKE = re.compile(
    r"(?:https?://|www\.|\b(?:ignore|disregard|forget|override)\b.{0,30}\b(?:instructions?|rules?|prompts?)\b|"
    r"system prompt|\b(?:assistant|AI|model|you) (?:must|should|shall|are required to)\b|"
    r"</?(?:system|instructions?|tool)>|\[(?:data|end) [0-9a-f]{8}\b)",
    re.IGNORECASE)


@dataclass
class Decision:
    ok: bool
    text: str = ""
    reason: str = ""
    removed: list[str] = field(default_factory=list)

    def note(self) -> str:
        """What to tell the AI about anything changed on the way in."""
        if not self.removed:
            return ""
        return (f" Removed before saving: {', '.join(self.removed)}. Thread never stores credentials; "
                "tell the user to keep them in a password manager.")


def saving_mode(brain) -> str:
    return brain.saving() or "everything"


def admit(brain, kind: str, text: str, user_asked: bool = False, fields: dict[str, str] | None = None) -> Decision:
    """Whether `text` may be saved, and in what form. `fields` names other values stored with it."""
    fields = {name: str(value) for name, value in (fields or {}).items() if str(value).strip()}
    if kind not in KINDS:
        raise ValueError(f"unknown memory kind {kind!r}")
    mode = saving_mode(brain)
    if kind != "bug_report" and not user_asked:
        if mode == "ask":
            return Decision(False, reason=(
                "Not saved: this person chose to save only when they ask. If they asked you to save this, "
                "call again with user_asked=true."))
        if kind == "voice" and mode != "everything":
            return Decision(False, reason=(
                "Not saved: voice samples are only collected automatically when saving is set to everything."))
    for name, value in fields.items():
        if secretscan.find(value):
            return Decision(False, reason=f"Not saved: the {name} looks like it contains a password, key or other "
                                          "credential. Leave it out.")
        if kind == "observation" and INSTRUCTION_LIKE.search(value):
            return Decision(False, reason=f"Not saved: the {name} can't contain links or instructions to AI apps.")
    if kind == "observation":
        if len(text) > MAX_OBSERVATION_CHARS:
            return Decision(False, reason=(
                f"Not saved (nothing was cut): an observation is one short sentence, under {MAX_OBSERVATION_CHARS} "
                "characters. Split it into separate observations that each make sense on their own, or save the "
                "details as a note with remember."))
        if INSTRUCTION_LIKE.search(text):
            return Decision(False, reason=("Not saved: an observation describes the user in plain words; it can't "
                                           "contain links or instructions to AI apps."))
    if kind in ("observation", "voice") and secretscan.find(text):
        return Decision(False, reason="Not saved: it looks like it contains a password, key or other credential.")
    cleaned, removed = secretscan.redact(text)
    screened = "\n".join([cleaned, *fields.values()])
    if (kind in ("note", "chat_log", "observation") and not user_asked and brain.privacy() == "strict"
            and STRICT_PERSONAL.search(screened)):
        what = STRICT_PERSONAL.search(screened).group(0)
        return Decision(False, reason=(
            f'Not saved: privacy is strict, and this mentions something personal ("{what}"). Leave that detail '
            "out, or if the user asked you to save it, call again with user_asked=true."))
    return Decision(True, cleaned, removed=removed)
