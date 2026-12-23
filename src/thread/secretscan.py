"""Credential detection for everything that enters memory.

Patterns catch the common, recognisable formats (provider key prefixes, JWTs, private keys, URLs with a
password, `password: ...` lines, card numbers that pass the Luhn check). They are a safety net, not a
guarantee: a password typed in plain words ("my password is hunter2") is caught by the keyword rule, but a
secret with no recognisable shape can't be told apart from ordinary text.
"""

import re

# "password is X": any value except ordinary words that follow "password is" in normal talk.
_PASSWORD_WORDS = r"(?:password|passwd|passcode|pwd|pw|pin)"
_NOT_A_VALUE = (r"(?!(?:wrong|correct|incorrect|right|required|invalid|expired|too|not|the|a|an|set|missing|"
                r"empty|case|changed|reset|weak|strong|saved|stored|hidden|long|short|same|different|new|old|"
                r"for|on|in|of|and|or|to|still|now)(?:[\s.,;:!?)]|$))")   # the whole value, not "Correct-Horse-9"
# "api key: X", "auth token is X": the value must look machine-made (a digit or symbol, 8+ characters), so
# "the access token is expired" isn't caught.
_KEY_WORDS = (r"(?:api[_ -]?key|access[_ -]?key|auth[_ -]?token|access[_ -]?token|refresh[_ -]?token|"
              r"client[_ -]?secret|private[_ -]?key|secret[_ -]?key)")
# A bare "token" or "secret" is everyday language ("the token is <eos>", "token is 8k-context"), so it only
# counts as "token: X" / "secret = X" with a value of 12+ characters that has a digit in it.
_BARE_KEY_WORDS = r"(?:token|secret)"

PATTERNS: list[tuple[str, re.Pattern]] = [
    ("private key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)")),
    ("Anthropic key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("OpenAI key", re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("AWS secret", re.compile(r"(?i)aws[_ -]?secret[_ -]?access[_ -]?key\s*[:=]\s*\S+")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("Google OAuth secret", re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}")),
    ("Google OAuth token", re.compile(r"\bya29\.[A-Za-z0-9_-]{20,}|\b1//0[A-Za-z0-9_-]{30,}")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}")),
    ("Hugging Face token", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("npm token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("Stripe key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}")),
    ("Thread backup key", re.compile(r"\bthr_[A-Za-z0-9_-]{20,}")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("authorization header", re.compile(r"(?i)\bauthorization\s*:\s*(?:bearer|basic|token)\s+\S+|\bbearer\s+[A-Za-z0-9._~+/-]{20,}=*")),
    ("URL with a password", re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@/]+@[^\s]+", re.I)),
    ("password", re.compile(rf"(?i)\b{_PASSWORD_WORDS}\b\s*(?:is|=|:)\s*['\"]?{_NOT_A_VALUE}[^\s'\"]{{4,}}")),
    ("passphrase", re.compile(r"(?i)\bpass ?phrase\b\s*(?:is|=|:)\s*[^\n]{4,}")),
    ("key or token", re.compile(rf"(?i)\b{_KEY_WORDS}\b\s*(?:is|=|:)\s*['\"]?(?=[^\s'\"]*[\d_./+=-])[^\s'\"]{{8,}}")),
    ("key or token", re.compile(rf"(?i)\b{_BARE_KEY_WORDS}\b\s*[=:]\s*['\"]?(?=[^\s'\"]*\d)[^\s'\"]{{12,}}")),
    # Environment-variable style: OPENAI_API_KEY=..., THREAD_SECRET_KEY=..., DB_PASSWORD=...
    ("key or token", re.compile(r"\b[A-Z][A-Z0-9_]*(?:SECRET|TOKEN|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY)[A-Z0-9_]*"
                                r"\s*=\s*['\"]?[^\s'\"]{8,}")),
    ("recovery codes", re.compile(r"(?i)(?:recovery|backup)\s+codes?\b[^\n]{0,40}?(?:[a-z0-9]{4,5}-[a-z0-9]{4,5}\b.*){2,}")),
    ("social security number", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
]
REMOVED = re.compile(r"\[removed: [^\]]+\]")   # the marker redact() leaves
_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def _luhn(digits: str) -> bool:
    total, odd = 0, True
    for ch in reversed(digits):
        n = int(ch)
        if not odd:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
        odd = not odd
    return total % 10 == 0


def find(text: str) -> list[tuple[str, int, int]]:
    """(kind, start, end) for every credential-looking span, without overlaps, in order."""
    spans = []
    for kind, pattern in PATTERNS:
        spans += [(kind, m.start(), m.end()) for m in pattern.finditer(text)]
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            spans.append(("card number", m.start(), m.end()))
    spans.sort(key=lambda s: (s[1], -s[2]))
    out, end = [], -1
    for s in spans:
        if s[1] >= end:
            out.append(s)
            end = s[2]
    return out


def kinds(text: str) -> list[str]:
    return list(dict.fromkeys(k for k, _, _ in find(text)))


def redact(text: str) -> tuple[str, list[str]]:
    """The text with every credential replaced by "[removed: <kind>]", and the kinds removed."""
    found = find(text)
    if not found:
        return text, []
    parts, at = [], 0
    for kind, start, end in found:
        parts += [text[at:start], f"[removed: {kind}]"]
        at = end
    parts.append(text[at:])
    return "".join(parts), list(dict.fromkeys(k for k, _, _ in found))


def redact_parts(parts: list[str], sep: str = "\n") -> tuple[list[str], list[str]]:
    """Redact values that are stored separately but read together (a title and its text, a chat log's
    fields), so a credential split across two of them ("password:" in one, the value in the next) is found
    the same way the joined text is screened, and removed from every part it touches."""
    parts = [str(p) for p in parts]
    joined = sep.join(parts)
    found = find(joined)
    if not found:
        return parts, []
    out, at = [], 0
    for part in parts:
        start, end = at, at + len(part)
        pieces, pos = [], start
        for kind, s_, e_ in found:
            if e_ <= start or s_ >= end:
                continue
            lo, hi = max(s_, start), min(e_, end)
            pieces.append(joined[pos:lo])
            if s_ >= start:   # the marker goes where the credential starts; later parts just lose their share
                pieces.append(f"[removed: {kind}]")
            pos = hi
        pieces.append(joined[pos:end])
        out.append("".join(pieces))
        at = end + len(sep)
    return out, list(dict.fromkeys(k for k, _, _ in found))
