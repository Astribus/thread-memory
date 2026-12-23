"""Learned observations about how the user thinks, writes and works.

Stored as editable notes under `fingerprint/`, one line per observation:

    - Wants the blunt answer first, no sugar-coating · prefers · seen: 2026-09-20, 2026-10-02 · source: chat (correction)

A corrected observation keeps its line, marked so it no longer counts:

    - Likes long explanations · prefers · seen: 2026-09-20 · source: chat · superseded: 2026-10-02

An observation the user asked Thread to keep for good never fades and is always shown to the AI:

    - Is vegetarian · fact · seen: 2026-09-20 · source: chat · keep: always

Relevance: each day an observation is seen counts 1 then halves every half-life (lifecycle.py). Repeat
sightings on the same day count once, because one conversation repeating itself isn't new evidence.
Observations whose score is very low are kept in the note but left out of what the AI is shown (except
`keep: always` ones). A correction always wins over repetition: once a claim is superseded (by `replaces` or
by a contradiction), the same claim again, in any category, any number of times, doesn't bring it back; only
a call marked user_asked=true does. That flag is the AI app's report that the user said so; Thread can't see
the conversation to check it.

How a new observation relates to the ones already there (`relation`):
- same:        the same claim again (wording aside) -> one more sighting
- contradicts: the same claim with the opposite sense ("likes" vs "dislikes") -> the new one wins and
               the old one is marked superseded
- conflicts:   close wording but different specifics (a different number, place or name), the same words in
               a different order ("Alice mentors Bob" / "Bob mentors Alice"), or a double negation Thread
               can't read reliably ("no longer dislikes") -> saved as new, never merged; the AI is told, and
               passes `replaces` if it's a correction
- different:   unrelated -> saved as new
Text similarity alone never merges two claims: "Exam 2 is Nov 3" and "Exam 2 is Nov 10" are not the same.
When unsure, Thread keeps both rather than merge two claims that may mean different things.
"""

import hashlib
import json
import re
import shutil
from datetime import date, datetime
from difflib import SequenceMatcher
from pathlib import Path

from thread import lifecycle
from thread.brain import INTERNAL, TRASH, Brain, loose, parse_date, slugify
from thread.voice import Voice

FOLDER = "fingerprint"
CATEGORIES = {
    "thinking": ("How I think", "How you reason, decide, and approach problems."),
    "voice": ("How I write", "Your tone, phrasing, and length, so drafts sound like you."),
    "learning": ("How I learn", "What you already know, what's new to you, and the explanations that click."),
    "working": ("Working with me", "How you want help: when to ask vs. act, reply length, corrections, pet peeves."),
    "taste": ("What I like", "Tools, aesthetics, and taste in general."),
    "patterns": ("My patterns", "Where you get stuck, what you forget, what reliably works."),
    "now": ("Right now", "Current goals, deadlines, projects, and people. Fades fast."),
}
HALF_LIVES = lifecycle.OBSERVATION_HALF_LIFE_DAYS
# Legacy category names, still accepted.
ALIASES = {"writing": "voice", "preferences": "taste", "life": "now"}
# Renamed notes: old filename -> current category.
RENAMED = {"my-life-right-now": "now"}
KINDS = {"prefers", "dislikes", "pattern", "struggles", "works", "style", "goal", "fact"}
# Preferences and instructions the user states themselves ("I want the short version") hold until corrected;
# the same kinds inferred from behaviour fade. "now" is about the present, so it fades either way.
STATED_KINDS = {"prefers", "dislikes", "works", "style"}
LINE_RE = re.compile(r"^- (?P<text>.+?) · (?P<kind>[a-z]+) · seen: (?P<seen>[^·]+?) · source: (?P<source>.+?)"
                     r"(?: · keep: (?P<keep>always))?(?: · superseded: (?P<superseded>[0-9-]+))?$")

# ---- meaning, roughly: content words and whether the claim is negated ----
NEGATORS = {"not", "no", "never", "neither", "nor", "without", "stopped", "quit", "longer"}
# Words that carry their own sense: (shared root, negated?)
OPPOSITES = {"like": ("like", False), "likes": ("like", False), "liked": ("like", False), "love": ("like", False),
             "loves": ("like", False), "enjoy": ("like", False), "enjoys": ("like", False),
             "dislike": ("like", True), "dislikes": ("like", True), "disliked": ("like", True),
             "hate": ("like", True), "hates": ("like", True), "hated": ("like", True),
             "prefer": ("prefer", False), "prefers": ("prefer", False), "wants": ("want", False),
             "want": ("want", False), "avoid": ("want", True), "avoids": ("want", True),
             "always": ("always", False), "rarely": ("always", True), "seldom": ("always", True),
             "single": ("single", False), "dating": ("single", True), "married": ("single", True)}
# Helper verbs: they only flip the sense ("doesn't", "can't"), they aren't part of what is claimed.
AUX = {"is", "are", "was", "were", "do", "does", "did", "can", "will", "has", "have", "had", "would", "should"}
NEG_AUX = {"isnt", "arent", "wasnt", "werent", "dont", "doesnt", "didnt", "cant", "cannot", "wont", "hasnt",
           "havent", "hadnt", "wouldnt", "shouldnt"}
# The kind says the sense when the sentence itself doesn't ("Long explanations" + dislikes).
KIND_SENSE = {"prefers": False, "dislikes": True}
FILLER = {"the", "a", "an", "i", "me", "my", "they", "them", "their", "he", "she", "user", "to", "of", "and",
          "or", "for", "with", "in", "on", "at", "be", "really", "very", "much", "more", "so", "it", "that",
          "this", "when", "than", "any", "anymore", "now", "currently"}


def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def _reading(text: str, kind: str | None = None) -> tuple[frozenset, bool, tuple, tuple, int]:
    """(content words, negated, numbers, content words in order, how many words flipped the sense)."""
    low = re.sub(r"n['’]t\b", "nt", text.lower())   # don't -> dont
    low = re.sub(r"\bno longer\b", "not", low)
    words = re.findall(r"\w+", low)
    negated, content, order, sense, flips = False, set(), [], False, 0
    for w in words:
        if w in NEGATORS or w in NEG_AUX:
            negated, flips = not negated, flips + 1
        elif w in AUX:
            continue
        elif w in OPPOSITES:
            root, neg = OPPOSITES[w]
            content.add(root)
            order.append(root)
            negated ^= neg
            flips += neg
            sense = True
        elif w not in FILLER and not w.isdigit():
            content.add(_stem(w))
            order.append(_stem(w))
    if not sense and kind in KIND_SENSE:
        content.add("like")
        negated ^= KIND_SENSE[kind]
        flips += KIND_SENSE[kind]
    numbers = tuple(re.findall(r"\d+", low))
    return frozenset(content), negated, numbers, tuple(dict.fromkeys(order)), flips


def meaning(text: str, kind: str | None = None) -> tuple[frozenset, bool, tuple]:
    """(content words, negated, numbers): a rough reading of what a sentence claims."""
    return _reading(text, kind)[:3]


def _respelled(oc: frozenset, nc: frozenset, old: str, new: str) -> bool:
    """True when the only differing words are spelling variants ("sugar-coating" vs "sugarcoating"): every
    word on one side appears inside the other side's letters run together."""
    squash = lambda t: re.sub(r"\W", "", t.lower())
    old_run, new_run = squash(old), squash(new)
    return all(w in new_run for w in oc - nc) and all(w in old_run for w in nc - oc) and bool(oc & nc)


def relation(old: str, new: str, old_kind: str | None = None, new_kind: str | None = None) -> str:
    """'same', 'contradicts', 'conflicts' or 'different' (see the module docstring)."""
    (oc, on, onum, oord, oflip), (nc, nn, nnum, nord, nflip) = _reading(old, old_kind), _reading(new, new_kind)
    ratio = SequenceMatcher(None, loose(old), loose(new)).ratio()
    if onum == nnum and (oc == nc or _respelled(oc, nc, old, new)):
        # Same words but in another order can be another claim ("Alice mentors Bob" / "Bob mentors Alice",
        # "Python over Java" / "Java over Python"); two negations in one sentence ("no longer dislikes") are
        # too easy to misread. Either way, keep both rather than merge or overturn.
        if (oc == nc and oord != nord) or max(oflip, nflip) > 1:
            return "conflicts"
        return "same" if on == nn else "contradicts"
    overlap = len(oc & nc) / max(1, len(oc | nc))
    if onum != nnum and oc == nc:
        return "conflicts"
    if ratio >= 0.75 or overlap >= 0.6:
        return "conflicts"
    return "different"


def signature(text: str) -> str:
    """Hash of what a sentence claims (not its exact wording), so a reworded copy of something the user
    asked Thread to forget is recognised without keeping the forgotten text."""
    content, negated, numbers = meaning(text)   # wording only: a forgotten claim stays forgotten whatever its kind
    raw = json.dumps([sorted(content), negated, list(numbers)])
    return hashlib.sha256(raw.encode()).hexdigest()


def _clean_field(text: str) -> str:
    return " ".join(str(text).split()).replace(" · ", " - ").replace("·", "-")


def _score(seen: list[str], category: str, keep: bool, today: date) -> float:
    """Each day it was seen counts 1 today and half as much after one half-life (e.g. 14 days for "now").
    Dates that can't be read (a typo in a hand-edited note) count for nothing instead of crashing.
    A `keep: always` observation doesn't fade: each day it was seen counts 1, and it counts at least 1."""
    days = {d for d in map(parse_date, seen) if d}
    if keep:
        return float(max(1, len(days)))
    return sum(lifecycle.decay((today - d).days, HALF_LIVES[category]) for d in days)


def split_for_search(rel: str, text: str, today: date) -> tuple[str, str, str] | None:
    """For brain.search: a note under fingerprint/ split into what is current and what is only history, by
    the same rules the AI-facing tools use:
    - observation notes: superseded or faded lines are history;
    - voice samples: samples whose weight has fallen below CONTEXT_MIN_SCORE are history (Voice.relevant);
    - the generated summary (how-i-work.md): all history. It repeats the observation notes as they were the
      day it was written, so it is never current context itself; how_user_works builds the current one.
    None for anything else."""
    name = rel.rsplit("/", 1)[-1].removesuffix(".md")
    if name == "how-i-work":
        return "", text, "a summary generated earlier; the current picture is in how_user_works"
    if name == "my-voice":
        from thread.voice import LINE_RE as SAMPLE
        live, past = [], []
        for line in text.splitlines():
            m = SAMPLE.match(line.strip())
            day = parse_date(m["date"]) if m else None
            if m and day and lifecycle.decay((today - day).days, lifecycle.VOICE_HALF_LIFE_DAYS) < lifecycle.CONTEXT_MIN_SCORE:
                past.append(line)
            else:
                live.append(line)
        return "\n".join(live), "\n".join(past), "voice examples from over a year ago; they no longer shape the voice guide"
    stems = {slugify(title): cat for cat, (title, _) in CATEGORIES.items()}
    cat = stems.get(name)
    if cat is None:
        return None
    live, past = [], []
    for line in text.splitlines():
        m = LINE_RE.match(line.strip())
        if not m:
            live.append(line)
            continue
        seen = [d.strip() for d in m["seen"].split(",") if d.strip()]
        current = not m["superseded"] and _score(seen, cat, bool(m["keep"]), today) >= lifecycle.CONTEXT_MIN_SCORE
        (live if current else past).append(line)
    return "\n".join(live), "\n".join(past), "superseded or faded observations (the current picture is in how_user_works)"


class Fingerprint:
    def __init__(self, brain: Brain, today: date | None = None):
        self.brain = brain
        self._today = today
        self._migrate()

    @property
    def today(self) -> date:
        return self._today or self.brain.today()   # the user's own day, not the server's

    def _migrate(self) -> None:
        """Bring data from earlier versions up to date. Only adds; never deletes anything the user saved."""
        self._seed_forgotten()
        self._migrate_renamed()

    def _seed_forgotten(self) -> None:
        """Versions before the forgotten list only kept a forgotten observation in the trash, so after an
        upgrade it could be learned again. The first time this version opens a brain, every forgotten
        observation still in the trash is added to the list."""
        if self._forgotten_file.exists():
            return
        with self.brain.lock():
            if self._forgotten_file.exists():
                return
            found = set()
            for saved in sorted((self.brain.root / TRASH).glob("obs-*/forgotten-observation.json")):
                try:
                    m = LINE_RE.match(json.loads(saved.read_text())["line"])
                except (OSError, ValueError, KeyError, TypeError):
                    continue
                if m:
                    found.add(signature(m["text"]))
            self._set_forgotten(found)

    def _migrate_renamed(self) -> None:
        """Move lines from notes whose title changed into the new note, then trash the old one (undoable)."""
        for old, cat in RENAMED.items():
            old_path = self.brain._folder(FOLDER) / f"{old}.md"
            if not old_path.exists():
                continue
            with self.brain.lock():
                lines = [line.strip() for line in old_path.read_text().splitlines() if LINE_RE.match(line.strip())]
                new_path = self._ensure_note(cat)
                current = [self._line(o) for o in self.observations(cat, include_superseded=True)]
                self._rewrite(new_path, current + [line for line in lines if line not in current])
                self.brain.delete(old_path.relative_to(self.brain.root).with_suffix("").as_posix())
                self.refresh_summary()

    @staticmethod
    def category(name: str) -> str:
        """The current category key for a name, accepting the old names too."""
        key = ALIASES.get(name, name)
        if key not in CATEGORIES:
            raise ValueError(f"category must be one of: {', '.join(CATEGORIES)}")
        return key

    # ---------- reading ----------
    def _path(self, category: str) -> Path:
        return self.brain._folder(FOLDER) / f"{slugify(CATEGORIES[category][0])}.md"

    def observations(self, category: str | None = None, include_superseded: bool = False) -> list[dict]:
        found = []
        for cat in ([self.category(category)] if category else CATEGORIES):
            path = self._path(cat)
            if not path.exists():
                continue
            for line in path.read_text().splitlines():
                m = LINE_RE.match(line.strip())
                if not m:
                    continue
                if m["superseded"] and not include_superseded:
                    continue
                seen = sorted(d.strip() for d in m["seen"].split(",") if d.strip())
                valid = sorted(d.isoformat() for d in map(parse_date, seen) if d)
                keep = bool(m["keep"])
                found.append({"category": cat, "text": m["text"], "kind": m["kind"], "seen": seen,
                              "source": m["source"], "superseded": m["superseded"], "keep": keep,
                              "last": valid[-1] if valid else None,
                              "score": 0.0 if m["superseded"] else self.score(seen, cat, keep)})
        return found

    def score(self, seen: list[str], category: str, keep: bool = False) -> float:
        """See _score: relevance today from the days it was seen."""
        return _score(seen, category, keep, self.today)

    # ---------- forgotten: never learned again on its own ----------
    @property
    def _forgotten_file(self) -> Path:
        return self.brain.root / INTERNAL / "forgotten-observations.json"

    def _forgotten(self) -> set[str]:
        try:
            return set(json.loads(self._forgotten_file.read_text()))
        except (FileNotFoundError, json.JSONDecodeError):
            return set()

    def _set_forgotten(self, hashes: set[str]) -> None:
        self._forgotten_file.parent.mkdir(parents=True, exist_ok=True)
        self._forgotten_file.write_text(json.dumps(sorted(hashes)))

    # ---------- writing ----------
    def _ensure_note(self, category: str) -> Path:
        path = self._path(category)
        if not path.exists():
            title, about = CATEGORIES[category]
            self.brain.write(title, f"{about}\n\nThread adds a line whenever it notices something new. "
                             "Edit or delete any line; Thread will respect it.",
                             folder=FOLDER, tags=["fingerprint", category])
        return path

    def _rewrite(self, path: Path, new_lines: list[str]) -> None:
        """Keep the note's header and 'Part of' link; replace the observation lines."""
        kept = [line for line in path.read_text().splitlines() if not LINE_RE.match(line.strip())]
        try:
            at = next(i for i, line in enumerate(kept) if line.startswith("Part of "))
        except StopIteration:
            at = len(kept)
        while at > 0 and kept[at - 1] == "":
            at -= 1
        body = kept[:at] + [""] + new_lines + ([""] if new_lines else []) + kept[at:]
        path.write_text("\n".join(body).rstrip("\n") + "\n")

    @staticmethod
    def _line(obs: dict) -> str:
        line = f"- {obs['text']} · {obs['kind']} · seen: {', '.join(obs['seen'])} · source: {obs['source']}"
        line += " · keep: always" if obs.get("keep") else ""
        return line + (f" · superseded: {obs['superseded']}" if obs.get("superseded") else "")

    def _closest(self, text: str, pool: list[dict]) -> dict | None:
        """The observation `text` most plausibly refers to: exact, then contained, then most similar."""
        target = loose(text)
        best, best_score = None, 0.0
        for o in pool:
            other = loose(o["text"])
            ratio = SequenceMatcher(None, other, target).ratio()
            if other == target:
                ratio = 2.0
            elif not (ratio >= 0.8 or (len(target) >= 12 and target in other)):
                continue
            if ratio > best_score:
                best, best_score = o, ratio
        return best

    def learn(self, category: str, observation: str, kind: str, source: str = "chat",
              replaces: str = "", user_asked: bool = False, keep: bool = False) -> str:
        """Record an observation (see the module docstring for how it meets the existing ones).
        `replaces`: text of an earlier observation this one corrects; that one is marked superseded.
        `user_asked`: the user said this themselves just now, so it may be relearned even if it was forgotten
        or corrected.
        `keep`: the user asked for this to be remembered for good (needs user_asked); it never fades."""
        category = self.category(category)
        if kind not in KINDS:
            raise ValueError(f"kind must be one of: {', '.join(sorted(KINDS))}")
        text = _clean_field(observation)
        source = _clean_field(source or "chat")[:120] or "chat"
        if not text:
            raise ValueError("observation is empty")
        if keep and not user_asked:
            return ("Not saved: keep_always is only for things the user asked you to remember for good. Call "
                    "again without it, or with user_asked=true if they asked.")
        # A preference or instruction the user stated (as the AI app reports it) persists until corrected.
        keep = keep or (user_asked and category != "now" and kind in STATED_KINDS)
        with self.brain.lock():
            forgotten = self._forgotten()
            sig = signature(text)
            if sig in forgotten:
                if not user_asked:
                    return ("Not saved: the user asked Thread to forget this. Only save it again if they tell you "
                            "it now applies (then call with user_asked=true).")
                self._set_forgotten(forgotten - {sig})
            path = self._ensure_note(category)
            current = self.observations(category, include_superseded=True)
            active = [o for o in current if not o["superseded"]]
            today = self.today.isoformat()
            superseded_note = ""
            # A claim that was corrected doesn't come back because an AI app repeats it (say, from an old chat
            # it read again), whatever the category and with or without `replaces`: only a call the AI app
            # marks user_asked overrides the correction.
            if not user_asked:
                everywhere = self.observations(include_superseded=True)
                corrected = next((o for o in everywhere if o.get("superseded")
                                  and relation(o["text"], text, o["kind"], kind) == "same"), None)
                if corrected:
                    newer = next((o for o in everywhere if not o.get("superseded") and o["category"] == corrected["category"]
                                  and relation(corrected["text"], o["text"], corrected["kind"], o["kind"])
                                  in ("contradicts", "conflicts")), None)
                    now_says = f' to "{newer["text"]}"' if newer else ""
                    return (f'Not saved: this was corrected on {corrected["superseded"]}{now_says}. Only save it '
                            "again if the user says it applies again now (then user_asked=true).")
            # Something the user stated or asked to keep isn't overturned by an AI's inference, in any category
            # ("Likes tea" stated under working, "Dislikes tea" inferred under taste).
            if not user_asked:
                stated = next((o for o in self.observations() if o.get("keep")
                               and relation(o["text"], text, o["kind"], kind) == "contradicts"), None)
                if replaces.strip() and not stated:
                    target = self._closest(replaces, active)
                    stated = target if target and target.get("keep") else None
                if stated:
                    return (f'Not saved: the user stated "{stated["text"]}". Only change it if they say so (then '
                            "user_asked=true), or they can edit it on their Thread page.")
            if replaces.strip():
                old = self._closest(replaces, active)
                if old is None:
                    return (f"Nothing saved: no current observation matches {replaces!r}. Call how_user_works to "
                            "see the exact wording.")
                old["superseded"] = today
                superseded_note = f' It replaces "{old["text"]}" (kept in the note\'s history).'
                active = [o for o in active if o is not old]
            replaced_now = {id(o) for o in current if o.get("superseded") == today}
            for obs in active:
                rel = relation(obs["text"], text, obs["kind"], kind)
                if rel == "same":
                    if today not in obs["seen"]:
                        obs["seen"].append(today)
                    obs["keep"] = obs.get("keep") or keep
                    if source not in obs["source"]:
                        obs["source"] = f"{obs['source']}; {source}"
                    self._rewrite(path, [self._line(o) for o in current])
                    self.refresh_summary()
                    days = len({d for d in obs["seen"] if parse_date(d)})
                    return f"Already knew this; seen on {days} day{'s' if days != 1 else ''} now: {obs['text']}"
                if rel == "contradicts":
                    obs["superseded"] = today
                    superseded_note += f' It contradicts and replaces "{obs["text"]}" (kept in the note\'s history).'
            conflicts = [o["text"] for o in active
                         if not o.get("superseded") and relation(o["text"], text, o["kind"], kind) == "conflicts"]
            # A superseded line that says exactly this again comes back to life instead of being duplicated.
            revived = next((o for o in current if o.get("superseded") and id(o) not in replaced_now
                            and relation(o["text"], text, o["kind"], kind) == "same"), None)
            if revived:
                revived["superseded"] = None
                revived["seen"].append(today)
                revived["keep"] = revived.get("keep") or keep
            else:
                current.append({"text": text, "kind": kind, "seen": [today], "source": source, "superseded": None,
                                "keep": keep})
            self._rewrite(path, [self._line(o) for o in current])
            if user_asked:   # what the user says now replaces what contradicts it in the other categories too
                for other in CATEGORIES:
                    if other == category or not self._path(other).exists():
                        continue
                    lines = self.observations(other, include_superseded=True)
                    hit = [o for o in lines if not o.get("superseded")
                           and relation(o["text"], text, o["kind"], kind) == "contradicts"]
                    for o in hit:
                        o["superseded"] = today
                        superseded_note += f' It contradicts and replaces "{o["text"]}" (kept in the note\'s history).'
                    if hit:
                        self._rewrite(self._path(other), [self._line(o) for o in lines])
            self.refresh_summary()
        message = f"Learned ({CATEGORIES[category][0]}): {text}.{superseded_note}"
        if conflicts:
            message += (" Close to existing observations with different details: " + "; ".join(f'"{c}"' for c in conflicts[:3])
                        + ". Both are kept. If the new one corrects one of them, call learn_about_user again with "
                        "replaces=<that text>.")
        return message

    def forget(self, observation: str) -> str:
        """Delete the ONE observation that best matches the given text (it goes to the trash)."""
        gone = self.forget_one(observation)
        return f"Forgot: {gone['text']}" if gone else "Nothing matched, so nothing was forgotten."

    def forget_one(self, observation: str) -> dict | None:
        """Trash the single closest match (substring or ≥0.8 similarity) and stop it being learned again
        automatically. Returns undo info, or None."""
        with self.brain.lock():
            best = self._closest(observation, self.observations(include_superseded=True))
            if best is None:
                return None
            path = self._path(best["category"])
            siblings = self.observations(best["category"], include_superseded=True)
            position = next(i for i, o in enumerate(siblings) if o["text"] == best["text"] and o["seen"] == best["seen"])
            self._rewrite(path, [self._line(o) for i, o in enumerate(siblings) if i != position])
            stamp = "obs-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            entry = self.brain.root / TRASH / stamp
            entry.mkdir(parents=True)
            (entry / "forgotten-observation.json").write_text(json.dumps(
                {"category": best["category"], "line": self._line(best), "position": position}))
            self._set_forgotten(self._forgotten() | {signature(best["text"])})
            self.refresh_summary()
        return {"trash": stamp, "text": best["text"], "category": best["category"]}

    def restore(self, stamp: str) -> str:
        """Undo a forget: put the observation back in its note, exactly as it was."""
        if not re.fullmatch(r"obs-[\d-]+", stamp):
            raise ValueError("Unknown trash entry")
        with self.brain.lock():
            entry = self.brain.root / TRASH / stamp
            try:
                saved = json.loads((entry / "forgotten-observation.json").read_text())
            except FileNotFoundError:
                raise FileNotFoundError("Nothing to restore") from None
            m = LINE_RE.match(saved["line"])
            restored = {"category": saved["category"], "text": m["text"], "kind": m["kind"],
                        "seen": [d.strip() for d in m["seen"].split(",") if d.strip()], "source": m["source"],
                        "superseded": m["superseded"], "keep": bool(m["keep"])}
            path = self._ensure_note(saved["category"])
            current = self.observations(saved["category"], include_superseded=True)
            if not any(o["text"] == restored["text"] for o in current):
                lines = [self._line(o) for o in current]
                lines.insert(min(saved.get("position", len(lines)), len(lines)), self._line(restored))
                self._rewrite(path, lines)
            self._set_forgotten(self._forgotten() - {signature(restored["text"])})
            shutil.rmtree(entry)
            self.refresh_summary()
        return restored["text"]

    # ---------- summary sent to the AI ----------
    def summary(self, per_category: int = 6) -> str:
        sections = []
        for cat, (title, _) in CATEGORIES.items():
            active = self.observations(cat)
            kept = [o for o in active if o["keep"]]
            ranked = sorted((o for o in active if not o["keep"] and o["score"] >= lifecycle.CONTEXT_MIN_SCORE),
                            key=lambda o: o["score"], reverse=True)[:max(0, per_category - len(kept))]
            if not kept and not ranked:
                continue
            lines = []
            for o in kept + ranked:
                strength = ("kept for good" if o["keep"] else "strong" if o["score"] >= lifecycle.STRONG_SCORE
                            else "fading" if o["score"] < lifecycle.FADING_SCORE else "noted")
                days = len({d for d in o["seen"] if parse_date(d)})
                times = f"seen on {days} days" if days > 1 else "seen once"
                line = f"- {o['text']} ({o['kind']}, {strength}, {times}, last {o['last'] or 'unknown'})"
                # Repetition mustn't drown out a newer, different claim about the same thing. What the user
                # stated is only questioned by something else they stated; an inference that differs from
                # it says so instead.
                newer = [n for n in active if n is not o and (n["last"] or "") > (o["last"] or "")
                         and (n["keep"] or not o["keep"])
                         and relation(o["text"], n["text"], o["kind"], n["kind"]) == "conflicts"]
                stated = [k for k in kept if not o["keep"]
                          and relation(k["text"], o["text"], k["kind"], o["kind"]) in ("conflicts", "contradicts")]
                if newer:
                    line += f' (may be out of date: a newer observation says "{newer[-1]["text"]}")'
                elif stated:
                    line += f' (differs from what the user stated: "{stated[0]["text"]}")'
                lines.append(line)
            sections.append(f"## {title}\n" + "\n".join(lines))
        voice = Voice(self.brain).guide(today=self.today)
        if voice:
            sections.insert(0, "## How I talk\n" + voice)
        return "\n\n".join(sections) or "Nothing learned yet."

    def _summary_body(self) -> str:
        voice = Voice(self.brain)
        return ("Thread's current picture of you, ranked by how often and how recently each thing "
                f"came up (as of {self.today.isoformat()}). It updates itself; edit the notes it links to, not this one.\n\n"
                + self.summary()
                + "\n\nFrom: " + ", ".join(self.brain.link(self._path(c).relative_to(self.brain.root))
                                          for c in CATEGORIES if self._path(c).exists())
                + (", " + self.brain.link(voice.path.relative_to(self.brain.root)) if voice.path.exists() else ""))

    def refresh_summary(self) -> None:
        self.brain.write("How I work", self._summary_body(), folder=FOLDER, tags=["fingerprint", "summary"])

    def refresh_if_stale(self) -> None:
        """Rewrite fingerprint/how-i-work.md when it was last written on an earlier day, so the note on disk
        (and in exports) matches what the AI is shown. Scores change daily even when nothing new is learned."""
        path = self.brain._folder(FOLDER) / "how-i-work.md"
        if not path.exists():
            return
        if f"(as of {self.today.isoformat()})" not in path.read_text():
            with self.brain.lock():
                self.refresh_summary()
