"""The gray box: a folder of Markdown notes that Thread reads and writes.

Kept separate from the MCP server so the storage logic can be tested on its own.
"""

import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import threading
import time
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

from thread import lifecycle

PROFILE_NAME = "me.md"
# Above this many notes, list_memory returns a per-folder summary.
TREE_FULL_LIMIT = 300

# Stop words ignored when ranking search results.
STOPWORDS = {"the", "is", "my", "me", "and", "or", "of", "to", "in", "on", "at", "for",
             "what", "when", "where", "who", "how", "do", "did", "does", "an", "it", "i", "a"}
# Chinese, Japanese and Korean are written without spaces, so their words are matched as overlapping
# two-character pieces ("线性代数" -> 线性, 性代, 代数).
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]+")
# "## Update 2026-12-01" (an addition to a note) and "### Later (2026-12-01, 3:04 pm)" (a resumed chat; logs
# written before the date was added say only "### Later (3:04 pm)").
UPDATE_RE = re.compile(r"^#{2,3} (?:Update (\d{4}-\d{2}-\d{2})|Later \((?:(\d{4}-\d{2}-\d{2}), )?)", re.M)
# An addition that corrects the note: what came before it is kept as history, not presented as current.
REPLACED_MARK = "(replaces the earlier text)"
REPLACES_RE = re.compile(r"^## Update (\d{4}-\d{2}-\d{2}) \(replaces the earlier text\)[ \t]*$", re.M)


def query_terms(query: str) -> list[str]:
    """Search words: lowercased, stop words dropped, CJK runs split into two-character pieces."""
    terms = []
    for word in re.findall(r"\w+", unicodedata.normalize("NFKC", query).lower()):
        if word in STOPWORDS:
            continue
        for part in CJK.split(word):
            if part and part not in STOPWORDS:
                terms.append(part)
        for run in CJK.findall(word):
            terms += [run] if len(run) < 2 else [run[i:i + 2] for i in range(len(run) - 1)]
    return list(dict.fromkeys(terms))


def _body(text: str) -> str:
    """A note's own words: without front matter and heading lines."""
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        text = text[end + 4:] if end != -1 else text
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _matched(text: str, terms: list[str]) -> set[str]:
    return {t for t, n in term_counts(text.lower(), terms).items() if n}


def term_counts(lower: str, terms: list[str]) -> dict[str, int]:
    """How often each term appears. Other words match at the start of a word, so "exam" finds "exams" (and,
    as a known cost of prefix matching, "example"); CJK pieces match anywhere."""
    out = {}
    for t in terms:
        if CJK.fullmatch(t):
            out[t] = lower.count(t)
        else:
            out[t] = len(re.findall(rf"(?<!\w){re.escape(t)}", lower))
    return out


def front_matter(text: str) -> dict[str, str]:
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    out = {}
    for line in text[4:end].splitlines():
        key, sep, value = line.partition(":")
        if sep:
            out[key.strip().lower()] = value.strip()
    return out


def note_type(front: dict) -> str:
    """The note's memory type (lifecycle.NOTE_TYPE_HALF_LIFE_DAYS); unknown or missing means "note"."""
    kind = str(front.get("memory_type", "")).strip().lower()
    return kind if kind in lifecycle.NOTE_TYPE_HALF_LIFE_DAYS else lifecycle.DEFAULT_NOTE_TYPE


# Note types that make a claim about the user's own life, so a user_asked save is marked `stated: true`.
# Reference material (and an untyped note) is something to look up, not a claim, and is never marked.
CLAIM_TYPES = ("fact", "preference", "goal", "project", "deadline", "episode")
INFERRED_MARK = "(added by an AI app; not confirmed by the user)"


def is_stated(front: dict) -> bool:
    """True if the note was saved because the user said so (`stated: true`, set only with user_asked)."""
    return str(front.get("stated", "")).strip().lower() == "true"


def note_half_life(rel: str, front: dict) -> float | None:
    """How fast a note's relevance fades in search, in days (None = never)."""
    if str(front.get("decay", "")).lower() in lifecycle.NO_DECAY_VALUES or rel.startswith("fingerprint/"):
        return None
    if rel.startswith("chats/"):
        return lifecycle.CHAT_LOG_HALF_LIFE_DAYS
    kind = note_type(front)
    if kind == "preference" and not is_stated(front):
        # A preference an AI inferred fades like an ordinary note; only one the user stated holds until changed.
        kind = lifecycle.DEFAULT_NOTE_TYPE
    return lifecycle.NOTE_TYPE_HALF_LIFE_DAYS[kind]


def latest_date(text: str, today: date | None = None) -> date | None:
    """The newest dated addition in a note ("## Update YYYY-MM-DD" or a resumed chat's "### Later (YYYY-MM-DD, ...)").
    With `today`, dates after it are ignored, so a note can't make itself look new by carrying a future date."""
    found = [parse_date(m.group(1) or m.group(2)) for m in UPDATE_RE.finditer(text) if m.group(1) or m.group(2)]
    found = [d for d in found if d and (today is None or d <= today)]
    return max(found) if found else None


def best_snippet(text: str, terms: list[str], width: int = 240) -> str:
    """Text around a match, from the newest section (update) that has one."""
    sections = [0] + [m.start() for m in UPDATE_RE.finditer(text)]
    lower = text.lower()
    for start in reversed(sections):
        part = lower[start:]
        hits = [part.find(t) for t in terms if part.find(t) >= 0]
        if hits:
            at = start + min(hits)
            begin = max(start, at - 80)
            return " ".join(text[begin:begin + width].split())
    return " ".join(text[:width].split())


def chat_summary(text: str, head: int = 260, tail: int = 340) -> str:
    """A chat log in brief: the start of what was covered plus its most recent update, so a long chat's
    latest turn isn't cut off."""
    body = text.split("---", 2)[-1] if text.startswith("---") else text
    later = list(re.finditer(r"^### Later \(", body, re.M))
    first = body[:later[0].start()] if later else body
    flat = " ".join(first.replace("#", "").split())
    out = flat[:head] + ("…" if len(flat) > head else "")
    if later:
        last = " ".join(body[later[-1].start():].replace("#", "").split())
        out += " … " + last[:tail] + ("…" if len(last) > tail else "")
    return out

PRIVACY_LEVELS = ("strict", "light")
# Saving mode. A missing `saving:` line means the user hasn't chosen: save everything and ask once.
SAVING_MODES = ("everything", "important", "ask")

PROFILE_TEMPLATE = """---
date: {today}
tags: [profile]
privacy: strict
---

# Who I am
- Name:
"""


def _dash_words(text: str) -> str:
    """Lowercase letters and digits from any script, everything else collapsed to single dashes."""
    text = unicodedata.normalize("NFKC", text).lower()
    return re.sub(r"-+", "-", "".join(c if c.isalnum() else "-" for c in text)).strip("-")


def loose(text: str) -> str:
    """Compare titles ignoring case and punctuation: 'Exam 1: Weak spots' == 'exam-1-weak-spots'."""
    return _dash_words(text)


def default_root() -> Path:
    return Path(os.environ.get("THREAD_BRAIN_DIR", Path.home() / "thread-brain"))


# [[path]], [[path|label]], [[path#heading]] (Obsidian syntax).
LINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
LINK_PARTS_RE = re.compile(r"\[\[([^\]|#]+)(#[^\]|]*)?(?:\|([^\]]*))?\]\]")
TRASH = ".trash"   # deleted notes, kept for undo (TRASH_RETENTION_DAYS)
INTERNAL = ".thread"   # Thread's own bookkeeping (lock file, forget lists); never shown to the AI
MAX_SLUG_BYTES = 180   # file names are capped at 255 bytes; leave room for suffixes and ".md"
MAX_NAME_BYTES = 255   # what the file system allows for one name
# Display names for Thread's own folders.
FRIENDLY_FOLDERS = {"fingerprint": "What my AI learned"}
# Top-level folders Thread writes itself, each through its own tool: fingerprint/ (learn_about_user,
# note_user_voice, the generated summary) and chats/ (log_chat). remember and link_notes never write there;
# the user edits them on their Thread page.
RESERVED_FOLDERS = ("fingerprint", "chats")
MAX_TAGS, MAX_TAG_CHARS = 12, 40


def slugify(text: str, reserve: int = 0) -> str:
    """Turn a title like 'CS 84-731: Week 3!' into a safe name like 'cs-84-731-week-3'.
    Letters from any script are kept ('线性代数' stays '线性代数'); '/', '.', and other punctuation can't
    survive, so a slug can never be a path. `reserve` leaves that many bytes free for a suffix ("-2")."""
    slug = _dash_words(text)
    while len(slug.encode()) > MAX_SLUG_BYTES - reserve:
        slug = slug[:-1].rstrip("-")
    if not slug:
        raise ValueError(f"Can't make a file name out of {text!r}")
    return slug


def clean_tags(tags) -> list[str]:
    """Tags as plain words ('Exam prep' -> 'exam-prep'), so a tag can't break out of the front matter's
    `tags: [...]` line or carry anything but words. Empty ones are dropped; at most MAX_TAGS are kept."""
    out = []
    for tag in tags or []:
        word = _dash_words(str(tag))[:MAX_TAG_CHARS].strip("-")
        if word and word not in out:
            out.append(word)
    return out[:MAX_TAGS]


def one_line(text: str) -> str:
    """A title or label on one line, so it can't add headings or front matter to a note."""
    return " ".join(str(text).split())


def legacy_slug(text: str) -> str:
    """The ASCII-only slug older versions used ('Café' -> 'caf'), so existing notes are still found. Empty when
    that name would be too long to exist as a file (older versions couldn't have made it)."""
    old = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return old if len(old.encode()) + len(".md") <= MAX_NAME_BYTES else ""


# One lock per brain folder, shared by every Brain object in this process; a file lock covers the other
# processes on a laptop (the MCP server and the home screen both write ~/thread-brain).
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()
_DEPTH = threading.local()


def _check_valid_until(value: str | None) -> str | None:
    """When something stops applying: a date (YYYY-MM-DD, through the end of that day in the user's time zone)
    or an exact moment with its UTC offset (2026-12-01T14:00-05:00). None if empty; anything else is refused."""
    if not value or not str(value).strip():
        return None
    raw = str(value).strip()
    if len(raw) <= 10:
        return _check_date(raw)
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{value!r} isn't a date like 2026-12-01 or a time like 2026-12-01T14:00-05:00") from None
    if moment.tzinfo is None:
        raise ValueError("A valid_until time needs its UTC offset, like 2026-12-01T14:00-05:00 (or give just the date).")
    return moment.isoformat(timespec="minutes")


def parse_valid_until(value: str | None) -> date | datetime | None:
    """The `valid_until` front matter as a date or an aware datetime; unreadable values are ignored."""
    if not value:
        return None
    raw = str(value).strip()
    if len(raw) <= 10:
        return parse_date(raw)
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return parse_date(raw)
    return moment if moment.tzinfo else moment.date()


def has_expired(valid_until: date | datetime | None, now: datetime | date) -> bool:
    """A date lasts through the end of that day in the user's zone; a moment lasts until it arrives."""
    if valid_until is None:
        return False
    if isinstance(valid_until, datetime):
        return valid_until <= now if isinstance(now, datetime) else valid_until.date() < now
    return valid_until < (now.date() if isinstance(now, datetime) else now)


def _check_date(value: str | None) -> str | None:
    """A YYYY-MM-DD string, or None; anything else is refused with a clear message."""
    if not value or not str(value).strip():
        return None
    try:
        return date.fromisoformat(str(value).strip()[:10]).isoformat()
    except ValueError:
        raise ValueError(f"{value!r} isn't a date like 2026-12-01") from None


def _check_type(value: str | None) -> str | None:
    """A memory type from lifecycle.NOTE_TYPE_HALF_LIFE_DAYS, or None; anything else is refused."""
    if not value or not str(value).strip():
        return None
    kind = str(value).strip().lower()
    if kind not in lifecycle.NOTE_TYPE_HALF_LIFE_DAYS:
        raise ValueError(f"memory_type must be one of: {', '.join(lifecycle.NOTE_TYPE_HALF_LIFE_DAYS)}")
    return kind


def parse_date(value: str | None) -> date | None:
    """Lenient reader for dates in hand-edited notes: a bad date is ignored, never a crash."""
    try:
        return date.fromisoformat(str(value).strip()[:10]) if value else None
    except ValueError:
        return None


def note_version(text: str) -> str:
    """Short hash of a note's text, so the editor can tell if someone else changed it meanwhile."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _locked(method):
    """Run a Brain method while holding the brain's write lock."""
    import functools

    @functools.wraps(method)
    def run(self, *args, **kwargs):
        with self.lock():
            return method(self, *args, **kwargs)
    return run


class EditConflict(Exception):
    """The note changed since the editor opened it (an AI saved to it, or another tab)."""


class Brain:
    def __init__(self, root: Path, tz=None):
        """`tz`: a zone, or a function returning one, for the user's own "today" (dates on notes and
        observations). None means this computer's zone."""
        self._meta: dict[str, tuple] = {}   # rel path -> (mtime_ns, size, title, date, links); see _scan
        self._graph_cache: tuple | None = None   # (signature, graph)
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.tz = tz
        profile = self.root / PROFILE_NAME
        if not profile.exists():
            profile.write_text(PROFILE_TEMPLATE.format(today=date.today().isoformat()))

    # ---- the user's clock ----
    def zone(self):
        if not callable(self.tz):
            return self.tz
        if getattr(self, "_reading_zone", False):   # reading the zone may write me.md, which asks for today
            return None
        try:
            st = (self.root / PROFILE_NAME).stat()
            key = (st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        cached = getattr(self, "_zone_cache", None)
        if cached and cached[0] == key and key is not None:
            return cached[1]
        self._reading_zone = True
        try:
            zone = self.tz()
        except Exception:   # a broken profile must never stop a save
            zone = None
        finally:
            self._reading_zone = False
        self._zone_cache = (key, zone)
        return zone

    def now(self) -> datetime:
        return datetime.now(self.zone()) if self.zone() else datetime.now().astimezone()

    def today(self) -> date:
        return self.now().date()

    # ---- one writer at a time ----
    @contextlib.contextmanager
    def lock(self):
        """Serialise changes to this brain: across threads here, and across processes via a lock file."""
        key = str(self.root)
        with _LOCKS_GUARD:
            rlock = _LOCKS.setdefault(key, threading.RLock())
        with rlock:
            depth = getattr(_DEPTH, key, 0)
            setattr(_DEPTH, key, depth + 1)
            handle = None
            try:
                if depth == 0:
                    (self.root / INTERNAL).mkdir(exist_ok=True)
                    handle = open(self.root / INTERNAL / "lock", "a")
                    fcntl.flock(handle, fcntl.LOCK_EX)
                yield
            finally:
                setattr(_DEPTH, key, depth)
                if handle is not None:
                    fcntl.flock(handle, fcntl.LOCK_UN)
                    handle.close()

    def _notes(self) -> list[Path]:
        """Every note in the brain, skipping hidden folders (like the trash)."""
        return [self.root / rel for rel in self._note_rels()]

    def _note_rels(self) -> list[str]:
        """Sorted relative posix paths of every note, pruning hidden folders."""
        out, root = [], str(self.root)
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith(".")]   # os.walk doesn't follow folder links
            base = os.path.relpath(folder, root)
            prefix = "" if base == "." else base.replace(os.sep, "/") + "/"
            for f in files:
                if not f.endswith(".md") or f.startswith("."):
                    continue
                full = os.path.join(folder, f)
                # A linked file counts only if it points inside this brain (never at another account) and not
                # into a hidden folder (the trash, Thread's bookkeeping).
                if os.path.islink(full) and not self._visible(Path(os.path.realpath(full))):
                    continue
                out.append(prefix + f)
        return sorted(out, key=lambda r: Path(r).parts)

    def _parts(self, folder: str) -> list[tuple[str, str]]:
        """'classes/83624 Applied Probability' -> [('classes', 'classes'), ('83624 Applied Probability', '83624-...')].
        Each part is slugified, so '..' or '/etc' can't escape the brain."""
        parts = [(p.strip(), slugify(p)) for p in folder.split("/") if any(c.isalnum() for c in p)]
        return self._reuse_existing(parts) or [("inbox", "inbox")]

    def _reuse_existing(self, parts: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """If 'classes/82-516' doesn't exist but 'classes/82516-matrices-...' does, use that one,
        so the same class never ends up split across two folders."""
        def compact(text: str) -> str:
            return "".join(c for c in text if c.isalnum())

        current, result = self.root, []
        for label, slug in parts:
            if not (current / slug).is_dir() and current.is_dir() and (old := legacy_slug(label)) \
                    and old != slug and (current / old).is_dir():
                slug = old   # folder made before non-English names were kept
            elif not (current / slug).is_dir() and current.is_dir() and compact(slug):
                # Folders match on course number, whichever name is longer ("83-624" vs "83-624 Applied Probability").
                want = compact(slug)
                # Hidden folders (.thread, .trash) are never a match: "thread" must not become ".thread".
                matches = [d.name for d in current.iterdir() if d.is_dir() and not d.name.startswith(".") and (
                    compact(d.name).startswith(want)
                    or (want.startswith(compact(d.name)) and re.match(r"\d{5}", compact(d.name))))]
                if len(matches) == 1:
                    slug = matches[0]
            result.append((label, slug))
            current = current / slug
        return result

    def class_slug(self, course: str) -> str:
        """Existing classes/ slug for this course (matched by course number), else its own slug."""
        parts = self._parts(f"classes/{course.replace('/', ' ')}")
        return parts[1][1] if len(parts) > 1 else slugify(course)

    def _visible(self, resolved: Path) -> bool:
        """True if a fully resolved path is inside this brain and not inside a hidden folder."""
        if not resolved.is_relative_to(self.root):
            return False
        return not any(part.startswith(".") for part in resolved.relative_to(self.root).parts)

    def _contained(self, path: Path) -> Path:
        """`path` unchanged if, with every link followed, it is still inside this brain and outside its hidden
        folders. Writes go through here so a folder or note that is a link to somewhere else (another account,
        the server's files, the trash, Thread's bookkeeping) is refused instead of written through."""
        if not self._visible(path.resolve()):
            raise ValueError("That folder is outside the brain")
        return path

    def _folder(self, folder: str) -> Path:
        return self._contained(self.root.joinpath(*(slug for _, slug in self._parts(folder))))

    def _note_path(self, folder: str, title: str) -> Path:
        """Where a note with this title lives: its slug, or the older ASCII slug if a note already has it."""
        base = self._folder(folder)
        path = base / f"{slugify(title)}.md"
        old = legacy_slug(title)
        if not path.exists() and old and (base / f"{old}.md").exists():
            return self._contained(base / f"{old}.md")
        return self._contained(path)

    def _inside(self, path, allow_hidden: bool = False) -> Path:
        """The one gate for any path that came from outside (an AI tool, the web page, a link).

        Refuses absolute paths, `..` that climbs out, links that resolve outside this brain (another account's
        folder, the server's files), and, unless `allow_hidden`, Thread's hidden folders: the trash and its own
        bookkeeping are never readable through ordinary memory tools."""
        raw = str(path)
        if raw.startswith(("/", "~", "\\")) or Path(raw).is_absolute() or "\x00" in raw:
            raise ValueError("That path is outside the brain")
        full = (self.root / raw).resolve()
        if not full.is_relative_to(self.root):
            raise ValueError("That path is outside the brain")
        rel = full.relative_to(self.root)
        if not allow_hidden and any(part.startswith(".") for part in rel.parts):
            raise ValueError("That path is outside the brain")
        return full

    def profile(self) -> str:
        return (self.root / PROFILE_NAME).read_text()

    def privacy(self) -> str:
        """'strict' (default) or 'light', from the `privacy:` line in me.md."""
        m = re.search(r"^privacy:\s*(\w+)", self.profile(), re.MULTILINE)
        level = m.group(1).lower() if m else "strict"
        return level if level in PRIVACY_LEVELS else "strict"

    def set_privacy(self, level: str) -> str:
        level = level.strip().lower()
        if level not in PRIVACY_LEVELS:
            raise ValueError(f"privacy must be one of: {', '.join(PRIVACY_LEVELS)}")
        self._set_front("privacy", level)
        return level

    def saving(self) -> str | None:
        """'everything', 'important' or 'ask', from the `saving:` line in me.md; None if never chosen."""
        m = re.search(r"^saving:\s*(\w+)", self.profile(), re.MULTILINE)
        mode = m.group(1).lower() if m else None
        return mode if mode in SAVING_MODES else None

    def set_saving(self, mode: str) -> str:
        mode = mode.strip().lower()
        if mode not in SAVING_MODES:
            raise ValueError(f"saving must be one of: {', '.join(SAVING_MODES)}")
        self._set_front("saving", mode)
        return mode

    def _set_front(self, key: str, value: str) -> None:
        """Set one `key: value` line in me.md's front matter, adding the front matter if it's missing."""
        path = self.root / PROFILE_NAME
        text = path.read_text()
        if re.search(rf"^{key}:", text, re.MULTILINE):
            text = re.sub(rf"^{key}:.*$", f"{key}: {value}", text, count=1, flags=re.MULTILINE)
        elif text.startswith("---\n"):
            text = "---\n" + f"{key}: {value}\n" + text[4:]
        else:
            text = f"---\n{key}: {value}\n---\n\n" + text
        path.write_text(text)

    def title(self, rel: Path) -> str:
        if rel == Path(PROFILE_NAME):
            return "Me"
        for line in (self.root / rel).read_text().splitlines():
            if line.startswith("# "):
                return line[2:].strip()
        return rel.stem

    def display_title(self, rel: Path) -> str:
        """Title shown in the UI. Built-in folders get display names; paths on disk are unchanged."""
        title = self.title(rel)
        parts = rel.with_suffix("").parts
        if len(parts) == 2 and parts[0] == parts[1] and title == parts[0]:   # folder hub with its default name
            return FRIENDLY_FOLDERS.get(title, title)
        return title

    def link(self, rel: Path) -> str:
        return f"[[{rel.with_suffix('').as_posix()}|{self.title(rel)}]]"

    def _hub(self, parts: list[tuple[str, str]]) -> Path:
        """Every folder has a hub note named after it that links up to its parent folder's hub,
        and the top-level hubs link to me.md, so every note connects back to the user."""
        if not parts:
            return Path(PROFILE_NAME)
        parent = self._hub(parts[:-1])
        label, slug = parts[-1]
        folder = self._contained(self.root.joinpath(*(s for _, s in parts)))
        hub = self._contained(folder / f"{slug}.md")
        if not hub.exists():
            folder.mkdir(parents=True, exist_ok=True)
            hub.write_text(f"---\ndate: {self.today().isoformat()}\ntags: [folder]\n---\n\n"
                           f"# {label}\n\nPart of {self.link(parent)}\n")
        return hub.relative_to(self.root)

    def resolve(self, ref: str) -> Path | None:
        """Find a note from a path ('classes/x/note' or '.md') or a title ('Exam 1 weak spots')."""
        ref = ref.strip().removesuffix(".md")
        try:
            path = self._inside(Path(ref + ".md"))
            if path.exists():
                return path.relative_to(self.root)
        except ValueError:
            return None
        # Title or filename lookup via the cached index.
        found = self._resolver(self._scan())(ref)
        return Path(found + ".md") if found else None

    def existing_notes(self, refs: list[str] | None) -> tuple[list[Path], list[str]]:
        """(notes that exist, refs that matched none). Thread's own bookkeeping is never a match."""
        found, missing = [], []
        for ref in refs or []:
            rel = self.resolve(str(ref)) if str(ref).strip() else None
            (found if rel else missing).append(rel if rel else str(ref))
        return found, missing

    def _related_lines(self, related: list[str] | None) -> str:
        """'Related:' links to notes that exist. A ref that matches no note is dropped, never written as raw
        text: a link is a pointer to a note, not a place to store words."""
        links = [self.link(rel) for rel in dict.fromkeys(self.existing_notes(related)[0])]
        return f"\nRelated: {', '.join(links)}" if links else ""

    def _check_reserved(self, path: Path) -> None:
        """Refuse an ordinary write into Thread's own notes (me.md, fingerprint/, chats/)."""
        rel = path.resolve().relative_to(self.root)
        if rel == Path(PROFILE_NAME):
            raise ValueError("me.md is edited only by the user, on their Thread page.")
        if rel.parts and rel.parts[0] in RESERVED_FOLDERS:
            what = {"fingerprint": "learn_about_user (observations) or note_user_voice (voice samples)",
                    "chats": "log_chat"}[rel.parts[0]]
            raise ValueError(f"{rel.parts[0]}/ is written by Thread itself, through {what}; the user edits it on "
                             "their Thread page. Save this to another folder.")

    def remember(self, title: str, content: str, folder: str = "inbox",
                 tags: list[str] | None = None, related: list[str] | None = None,
                 valid_until: str | None = None, memory_type: str | None = None,
                 user_asked: bool = False, replaces_earlier: bool = False) -> Path:
        """Save a note. If a note with this title already exists, add to it instead of overwriting.
        `valid_until` (YYYY-MM-DD, or a time with its UTC offset) marks when it stops applying (a deadline, an
        appointment). `memory_type` (fact, preference, reference, deadline, project, goal, episode, note) sets
        how fast it fades in search; adding to a note without one keeps the note's type.
        `user_asked`: the AI app reports the user asked for this save. A claim about the user (CLAIM_TYPES) saved
        that way is marked `stated: true`. Without user_asked, nothing can replace a stated note's text
        (`replaces_earlier`) and nothing can be added to a stated preference; an addition to another stated note
        is kept but marked as not confirmed by the user, so it never reads as what the user said.
        `replaces_earlier`: this addition corrects the note; the earlier text stays as history and stops
        counting as current."""
        valid_until = _check_valid_until(valid_until)
        memory_type = _check_type(memory_type)
        title = one_line(title)
        if memory_type == "deadline" and not valid_until:
            raise ValueError("A deadline needs valid_until (YYYY-MM-DD), so it stops counting as upcoming once it passes.")
        with self.lock():
            path = self._note_path(folder, title)
            self._check_reserved(path)
            if not path.exists():
                if replaces_earlier:
                    raise ValueError(f"There's no note called {title!r} to correct. Save it without replaces_earlier.")
                new = self.write(title, content, folder, tags, related, valid_until=valid_until,
                                 memory_type=memory_type)
                if user_asked and memory_type in CLAIM_TYPES:
                    self._set_note_front(self.root / new, "stated", "true")
                return new
            front = front_matter(path.read_text())
            kind = memory_type or note_type(front)
            if is_stated(front) and not user_asked and (replaces_earlier or kind == "preference"):
                raise ValueError(f"Not saved: the user stated {title!r} themselves. Only add to or change it if they "
                                 "ask (then user_asked=true); they can also edit it on their Thread page.")
            mark = f" {REPLACED_MARK}" if replaces_earlier else ""
            if is_stated(front) and not user_asked:
                mark += f" {INFERRED_MARK}"
                memory_type = None   # an inference can't change what kind of claim the user made
            with path.open("a") as f:
                f.write(f"\n\n## Update {self.today().isoformat()}{mark}\n{content.strip()}\n{self._related_lines(related)}")
            if valid_until:
                self._set_note_front(path, "valid_until", valid_until)
            if memory_type:
                self._set_note_front(path, "memory_type", memory_type)
            if user_asked and kind in CLAIM_TYPES:
                self._set_note_front(path, "stated", "true")
            return path.relative_to(self.root)

    def exists(self, folder: str, title: str) -> bool:
        return self._note_path(folder, title).exists()

    def write(self, title: str, content: str, folder: str = "inbox",
              tags: list[str] | None = None, related: list[str] | None = None,
              valid_until: str | None = None, new: bool = False, memory_type: str | None = None) -> Path:
        """Create or fully replace a note. Used for generated notes like synced deadlines.
        With `new`, never replace: a taken name gets " (2)", " (3)", ... added to the title (and "-2", "-3"
        to the file name, with room kept for it however long the title is)."""
        title = one_line(title)
        with self.lock():
            hub = self._hub(self._parts(folder))
            path = self._note_path(folder, title)
            if new:
                base_title, base, n = title, self._folder(folder), 2
                while path.exists():
                    if n > 10_000:
                        raise ValueError("Too many notes with this title in one folder.")
                    suffix = f"-{n}"
                    title = f"{base_title} ({n})"
                    path, n = base / f"{slugify(base_title, reserve=len(suffix))}{suffix}.md", n + 1
            tag_list = ", ".join(clean_tags(tags))
            footer = f"\n\nPart of {self.link(hub)}" if path.relative_to(self.root) != hub else ""
            valid = f"valid_until: {_check_valid_until(valid_until)}\n" if valid_until else ""
            if memory_type := _check_type(memory_type):
                valid += f"memory_type: {memory_type}\n"
            path.write_text(
                f"---\ndate: {self.today().isoformat()}\ntags: [{tag_list}]\n{valid}---\n\n# {title}\n\n"
                f"{content.strip()}{footer}{self._related_lines(related)}\n"
            )
            return path.relative_to(self.root)

    def _set_note_front(self, path: Path, key: str, value: str) -> None:
        text = path.read_text()
        if not text.startswith("---\n") or "\n---" not in text[3:]:
            path.write_text(f"---\n{key}: {value}\n---\n\n" + text)
            return
        end = text.index("\n---", 3)
        head, rest = text[4:end], text[end:]
        if re.search(rf"^{key}:", head, re.M):
            head = re.sub(rf"^{key}:.*$", f"{key}: {value}", head, count=1, flags=re.M)
        else:
            head = head + f"\n{key}: {value}"
        path.write_text("---\n" + head + rest)

    def add_link(self, from_ref: str, to_ref: str) -> str:
        """Link two notes that both exist. Calling it again for the same pair changes nothing."""
        with self.lock():
            source = self.resolve(from_ref)
            if source is None:
                raise ValueError(f"No note called {from_ref!r}")
            if source == Path(PROFILE_NAME):
                # me.md is sent to AI apps as the user's own instructions, so AI tools never add to it.
                raise ValueError("me.md is edited only by the user, on their Thread page. Link from the other note instead.")
            self._check_reserved(self.root / source)
            target = self.resolve(to_ref)
            if target is None:
                raise ValueError(f"No note called {to_ref!r}. link_notes connects two notes that already exist.")
            want = target.with_suffix("").as_posix()
            text = (self.root / source).read_text()
            find = self._resolver(self._scan())
            for m in LINK_RE.finditer(text):
                raw = m.group(1).strip()
                if raw == want or find(raw) == want:
                    return str(source)   # already linked
            with (self.root / source).open("a") as f:
                f.write(self._related_lines([to_ref]) + "\n")
            return str(source)

    @_locked
    def link_all(self) -> int:
        """Give any note that isn't linked to its folder's hub a 'Part of' link. Safe to run repeatedly."""
        fixed = 0
        for path in self._notes():
            rel = path.relative_to(self.root)
            if rel == Path(PROFILE_NAME):
                continue
            parts = [(s.replace("-", " ").title(), s) for s in rel.parent.parts]
            hub = self._hub(parts) if parts else Path(PROFILE_NAME)
            if rel == hub:
                continue
            target = hub.with_suffix("").as_posix()
            if any(m.group(1).strip() == target for m in LINK_RE.finditer(path.read_text())):
                continue
            with path.open("a") as f:
                f.write(f"\nPart of {self.link(hub)}\n")
            fixed += 1
        return fixed

    def is_hub(self, rel: Path) -> bool:
        return rel.parent != Path(".") and rel.stem == rel.parent.name

    def tree_data(self) -> dict:
        """Folders and notes for the sidebar. A folder's hub note is the folder itself, so it isn't listed twice."""
        meta = self._scan()   # titles from the index
        def title_of(rel: Path) -> str:
            m = meta.get(rel.as_posix())
            return m[2] if m else self.title(rel)
        def shown_of(rel: Path) -> str:
            title, parts = title_of(rel), rel.with_suffix("").parts
            return FRIENDLY_FOLDERS.get(title, title) if len(parts) == 2 and parts[0] == parts[1] and title == parts[0] else title
        def walk(folder: Path) -> list[dict]:
            folders, notes = [], []
            for path in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
                if path.name.startswith("."):
                    continue
                rel = path.relative_to(self.root)
                if path.is_dir():
                    hub = rel / f"{path.name}.md"
                    title = shown_of(hub) if (self.root / hub).exists() else FRIENDLY_FOLDERS.get(path.name, path.name)
                    folders.append({"type": "folder", "path": rel.as_posix(), "name": title,
                                    "note": hub.with_suffix("").as_posix(), "children": walk(path)})
                elif path.suffix == ".md" and not self.is_hub(rel) and rel != Path(PROFILE_NAME):
                    notes.append({"type": "note", "id": rel.with_suffix("").as_posix(), "name": title_of(rel)})
            return folders + notes
        return {"type": "folder", "path": "", "name": "Thread", "children":
                [{"type": "note", "id": "me", "name": "Me"}] + walk(self.root)}

    @_locked
    def create_folder(self, parent: str, name: str) -> str:
        """Make a folder (with its hub note) inside `parent` ('' = top level). Returns the folder path."""
        label = name.strip()
        base = self._inside(Path(parent)) if parent else self.root
        if not base.is_dir():
            raise FileNotFoundError(f"No folder {parent!r}")
        if (base / slugify(label)).exists():
            raise FileExistsError(f"A folder called {label!r} already exists there")
        parents = [(part, part) for part in base.relative_to(self.root).parts]
        return self._hub(parents + [(label, slugify(label))]).parent.as_posix()

    @_locked
    def create_note(self, folder: str, title: str, content: str = "") -> str:
        """Make a new note inside an existing folder path ('' = inbox). Refuses to overwrite."""
        folder = folder.strip().strip("/")
        base = self._inside(Path(folder)) if folder else self.root / "inbox"
        path = base / f"{slugify(title)}.md"
        if path.exists():
            raise FileExistsError(f"A note called {title!r} already exists there")
        if not folder or folder == "inbox":
            return self.write(title, content, "inbox").with_suffix("").as_posix()
        if not base.is_dir():
            raise ValueError("That folder doesn't exist.")   # never echo a server path back
        hub = base / f"{base.name}.md"
        if not hub.exists():
            self.link_all()   # folder created outside Thread: add its hub first
        hub_rel = hub.relative_to(self.root)
        body = f"{content.strip()}\n\n" if content.strip() else ""
        path.write_text(f"---\ndate: {self.today().isoformat()}\ntags: []\n---\n\n# {title.strip()}\n\n"
                        f"{body}Part of {self.link(hub_rel)}\n")
        return path.relative_to(self.root).with_suffix("").as_posix()

    def save(self, note_id: str, text: str, base_version: str | None = None) -> str:
        """Replace a note's full text (from the editor). Keeps it connected if the 'Part of' link was removed.
        With `base_version` (from when the editor loaded it), refuses if the note changed in between, so an
        AI's save and a hand edit never silently overwrite each other. Returns the new version."""
        with self.lock():
            path = self._inside(Path(note_id + ".md"))
            if not path.is_file():
                raise FileNotFoundError(note_id)
            if base_version and note_version(path.read_text()) != base_version:
                raise EditConflict("This note changed while you were editing it.")
            text = text if text.endswith("\n") else text + "\n"
            path.write_text(text)
            self.link_all()
            return note_version(path.read_text())

    # ---------- rename ----------
    def _rewrite_links(self, moves: dict[str, str], titles: dict[str, tuple[str, str]]) -> None:
        """After notes move, point every [[link]] at the new place. `moves` maps old id -> new id;
        `titles` maps new id -> (old title, new title) so display text that showed the old title updates too."""
        old_titles = {loose(t[0]): new for new, t in titles.items()}

        def fix(match: re.Match) -> str:
            target, heading, shown = match.group(1).strip(), match.group(2) or "", match.group(3)
            new = moves.get(target.removesuffix(".md"))
            if new is None and loose(target) in old_titles:   # plain [[Old Title]] link
                new = old_titles[loose(target)]
            if new is None:
                return match.group(0)
            if new in titles and (shown is None or shown == titles[new][0]):
                shown = titles[new][1]
            return f"[[{new}{heading}|{shown}]]" if shown else f"[[{new}{heading}]]"

        for path in self._notes():
            text = path.read_text()
            new_text = LINK_PARTS_RE.sub(fix, text)
            if new_text != text:
                path.write_text(new_text)

    def _set_heading(self, path: Path, title: str) -> None:
        text = path.read_text()
        new_text, n = re.subn(r"^# .*$", f"# {title}", text, count=1, flags=re.MULTILINE)
        path.write_text(new_text if n else text)

    @_locked
    def rename_note(self, note_id: str, new_title: str) -> str:
        """Rename a note (title and file) and update every link to it. Returns the new id."""
        old = self._inside(Path(note_id + ".md"))
        rel = old.relative_to(self.root)
        if not old.exists() or rel == Path(PROFILE_NAME) or self.is_hub(rel):
            raise ValueError("That note can't be renamed here")
        new = old.with_name(f"{slugify(new_title)}.md")
        if new != old and new.exists():
            raise FileExistsError(f"A note called {new_title.strip()!r} already exists there")
        old_title = self.title(rel)
        self._set_heading(old, new_title.strip())
        old.rename(new)
        new_id = new.relative_to(self.root).with_suffix("").as_posix()
        self._rewrite_links({note_id: new_id}, {new_id: (old_title, new_title.strip())})
        return new_id

    @_locked
    def rename_folder(self, folder: str, new_name: str) -> str:
        """Rename a folder (its name and its folder note) and update every link into it. Returns the new path."""
        old_dir = self._inside(Path(folder))
        if not old_dir.is_dir() or old_dir == self.root:
            raise ValueError("That folder can't be renamed")
        new_dir = old_dir.with_name(slugify(new_name))
        if new_dir != old_dir and new_dir.exists():
            raise FileExistsError(f"A folder called {new_name.strip()!r} already exists there")
        old_hub_rel = old_dir.relative_to(self.root) / f"{old_dir.name}.md"
        old_title = self.title(old_hub_rel) if (self.root / old_hub_rel).exists() else old_dir.name
        old_ids = [p.relative_to(self.root).with_suffix("").as_posix() for p in self._notes() if p.is_relative_to(old_dir)]
        old_dir.rename(new_dir)
        hub = new_dir / f"{old_dir.name}.md"
        if hub.exists():
            hub = hub.rename(new_dir / f"{new_dir.name}.md")
            self._set_heading(hub, new_name.strip())
        old_prefix, new_prefix = folder.strip("/"), new_dir.relative_to(self.root).as_posix()
        moves = {}
        for old_id in old_ids:
            new_id = new_prefix + old_id[len(old_prefix):]
            if old_id == f"{old_prefix}/{old_dir.name}":   # the folder's hub note
                new_id = f"{new_prefix}/{new_dir.name}"
            moves[old_id] = new_id
        hub_id = f"{new_prefix}/{new_dir.name}"
        self._rewrite_links(moves, {hub_id: (old_title, new_name.strip())})
        return new_prefix

    # ---------- delete / undo ----------
    @_locked
    def delete(self, target: str) -> dict:
        """Move a note or a whole folder into the trash. Returns what Undo needs."""
        as_note = None if target.endswith("/") else self._inside(Path(target + ".md"))
        path = as_note if as_note is not None and as_note.exists() else self._inside(Path(target.strip("/")))
        rel = path.relative_to(self.root)
        if not path.exists() or path == self.root or rel == Path(PROFILE_NAME):
            raise ValueError("That can't be deleted")
        if path.is_file() and self.is_hub(rel):
            raise ValueError("Delete the folder instead of its folder note")
        count = sum(1 for _ in path.rglob("*.md")) if path.is_dir() else 1
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        dest = self.root / TRASH / stamp / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(dest))
        return {"trash": stamp, "notes": count}

    @_locked
    def restore(self, stamp: str) -> list[str]:
        """Undo a delete: put everything from that trash entry back where it was."""
        if not re.fullmatch(r"[\d-]+", stamp):
            raise ValueError("Unknown trash entry")
        base = self.root / TRASH / stamp
        if not base.is_dir():
            raise FileNotFoundError("Nothing to restore")
        restored = []
        for item in sorted(base.rglob("*")):
            self._contained(self.root / item.relative_to(base))   # never restore through a link out of the brain
            if item.is_file():
                original = self.root / item.relative_to(base)
                if original.exists():
                    raise FileExistsError(f"{original.relative_to(self.root)} already exists again")
        for top in base.iterdir():
            original = self.root / top.relative_to(base)
            original.parent.mkdir(parents=True, exist_ok=True)
            if original.exists() and original.is_dir():   # merge into an existing folder
                for item in top.rglob("*"):
                    dest = original / item.relative_to(top)
                    if item.is_dir():
                        dest.mkdir(parents=True, exist_ok=True)
                    else:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(item), str(dest))
            else:
                shutil.move(str(top), str(original))
            restored.append(top.relative_to(base).as_posix())
        shutil.rmtree(base)
        return restored

    # ---- trash: undo for a while, then gone ----
    @staticmethod
    def _trash_age_days(stamp: str, now: float) -> float | None:
        m = re.fullmatch(r"(?:obs-)?(\d{8})-(\d{6})-\d+", stamp)
        if not m:
            return None
        made = datetime.strptime(m[1] + m[2], "%Y%m%d%H%M%S").timestamp()
        return (now - made) / 86400

    def purge_trash(self, older_than_days: float = lifecycle.TRASH_RETENTION_DAYS, now: float | None = None) -> int:
        """Permanently delete trash entries older than `older_than_days` (0 = empty the trash). Returns how many."""
        base = self.root / TRASH
        if not base.is_dir():
            return 0
        now, gone = now or time.time(), 0
        with self.lock():
            for entry in list(base.iterdir()):
                age = self._trash_age_days(entry.name, now)
                if entry.is_dir() and not entry.is_symlink() and age is not None and age >= older_than_days:
                    shutil.rmtree(entry)
                    gone += 1
        return gone

    def trash_count(self) -> int:
        base = self.root / TRASH
        return sum(1 for e in base.iterdir() if e.is_dir()) if base.is_dir() else 0

    # ---- per-note index (title, date, links), refreshed by mtime/size ----
    def _scan(self) -> dict[str, tuple]:
        """Every note's (title, date, link targets), reading only the files that changed since last time."""
        fresh, root = {}, str(self.root)
        for rel in self._note_rels():
            full = os.path.join(root, rel)
            try:
                st = os.stat(full)
            except FileNotFoundError:
                continue
            old = self._meta.get(rel)
            if old and old[0] == st.st_mtime_ns and old[1] == st.st_size:
                fresh[rel] = old
                continue
            with open(full, encoding="utf-8") as f:
                text = f.read()
            stem = rel.rsplit("/", 1)[-1][:-3]
            heading = next((line[2:].strip() for line in text.splitlines() if line.startswith("# ")), None)
            title = "Me" if rel == PROFILE_NAME else (heading or stem)
            created = re.search(r"^date:\s*(\d{4}-\d{2}-\d{2})", text, re.MULTILINE)
            links = tuple(m.group(1) for m in LINK_RE.finditer(text))
            fresh[rel] = (st.st_mtime_ns, st.st_size, title, created.group(1) if created else None, links)
        self._meta = fresh
        return fresh

    def _signature(self) -> tuple:
        """Changes whenever any note is added, removed or edited (a stat walk; no file is read)."""
        total, newest, count, root = 0, 0, 0, str(self.root)
        for rel in self._note_rels():
            try:
                st = os.stat(os.path.join(root, rel))
            except FileNotFoundError:
                continue
            total += st.st_size; newest = max(newest, st.st_mtime_ns); count += 1
        return count, newest, total

    def _resolver(self, meta: dict[str, tuple]):
        """resolve for many links at once: same answers, one lookup each instead of a scan of every note."""
        exact = {rel[:-3]: rel[:-3] for rel in meta}   # 'classes/x/note' -> itself
        loose_index: dict[str, str] = {}
        for rel in meta:   # same order as resolve(): first match wins
            loose_index.setdefault(rel.rsplit("/", 1)[-1][:-3], rel[:-3])
            loose_index.setdefault(loose(meta[rel][2]), rel[:-3])
        def find(ref: str) -> str | None:
            ref = ref.strip().removesuffix(".md")
            if ref in exact:
                return exact[ref]
            try:
                path = self._inside(Path(ref + ".md"))
            except ValueError:
                return None
            if path.exists():   # e.g. inside a hidden folder
                return path.relative_to(self.root).with_suffix("").as_posix()
            want = loose(ref)
            return loose_index.get(want) if want else None
        return find

    def graph_version(self) -> str:
        """A short tag for the current graph (from the last graph call), for HTTP ETags."""
        sig = self._graph_cache[0] if self._graph_cache else self._signature()
        return "-".join(str(x) for x in sig)

    def graph(self) -> dict:
        """Dots and lines for the home screen. One edge per pair, direction kept, unknown links faded."""
        signature = self._signature()
        if self._graph_cache and self._graph_cache[0] == signature:
            return self._graph_cache[1]
        meta = self._scan()
        find = self._resolver(meta)
        nodes, edges = {}, set()
        # Chat logs are excluded from the graph (they'd add ~1,000 nodes a year); they're still searchable.
        meta = {rel: v for rel, v in meta.items() if not rel.startswith("chats/")}
        for rel, (_, _, title, created, _) in meta.items():
            node_id = rel[:-3]
            parts = node_id.split("/")
            shown = (FRIENDLY_FOLDERS.get(title, title)
                     if len(parts) == 2 and parts[0] == parts[1] and title == parts[0] else title)
            nodes[node_id] = {"id": node_id, "title": shown, "folder": "/".join(parts[:-1]) or ".",
                              "unresolved": False, "date": created}
        for rel, (_, _, _, _, targets) in meta.items():
            source = rel[:-3]
            for raw in targets:
                target = find(raw) or raw.strip()
                if target.startswith("chats/"):
                    continue
                if target not in nodes:
                    nodes[target] = {"id": target, "title": target, "folder": "", "unresolved": True, "date": None}
                if target != source:
                    edges.add((source, target))
        degree = {n: 0 for n in nodes}
        for a, b in edges:
            degree[a] += 1
            degree[b] += 1
        for n in nodes.values():
            n["degree"] = degree[n["id"]]
        result = {"nodes": list(nodes.values()),
                  "edges": [{"source": a, "target": b} for a, b in sorted(edges)]}
        self._graph_cache = (signature, result)
        return result

    # ---- chat logs: one note per conversation under chats/<day>/ ----
    def log_chat(self, app: str, topic: str, summary: str, small: list[str] | None = None,
                 saved: list[str] | None = None, chat: str = "", when: datetime | None = None) -> str:
        """Start (or, with `chat`, add to) the log of one conversation. Returns its path.
        `saved` lists notes saved during the chat; only notes that exist are linked."""
        when = when or self.now()
        # The app's name goes into the title and a tag: letters, digits and a few joiners only.
        app = re.sub(r"[^\w .+-]", "", one_line(app or "AI"), flags=re.UNICODE).strip()[:30] or "AI"
        topic = one_line(topic or "Chat")[:80]
        small = [one_line(x) for x in (small or []) if str(x).strip()]
        found = []
        for t in saved or []:
            t = str(t).strip()
            try:
                full = self._inside(Path(t if t.endswith(".md") else t + ".md"))   # never outside this brain
                if full.is_file():
                    found.append(full.relative_to(self.root))
            except (ValueError, OSError):
                continue   # a path that isn't a note is dropped, never stored as text
        links = "".join(f"\n- {self.link(rel)}" for rel in dict.fromkeys(found))
        clock = when.strftime("%-I:%M %p").lower()
        if chat:
            rel = chat if chat.endswith(".md") else chat + ".md"
            path = self._inside(Path(rel))
            if not str(path.relative_to(self.root)).startswith("chats/") or not path.exists():
                raise ValueError("That isn't a chat log. Start a new one without `chat`.")
            text = f"\n\n### Later ({when:%Y-%m-%d}, {clock})\n{summary.strip()}"
            if small:
                text += "\n\n**Small things**\n" + "\n".join(f"- {x}" for x in small)
            if links:
                text += "\n\n**Saved to other notes**" + links
            with self.lock():
                with path.open("a") as f:
                    f.write(text)
                self._note_activity(path.relative_to(self.root), when)
            return str(path.relative_to(self.root))[:-3]
        title = f"{when:%H%M} {app} · {topic}"
        body = (f"**{app}** · {when.strftime('%a %b %-d')}, {clock}\n\n## What we covered\n{summary.strip()}")
        if small:
            body += "\n\n## Small things\n" + "\n".join(f"- {x}" for x in small)
        if links:
            body += "\n\n## Saved to other notes" + links
        with self.lock():
            # new=True: two chats with the same topic in the same minute get separate logs.
            rel = Path(self.write(title, body, f"chats/{when:%Y-%m-%d}", tags=["chat", app], new=True))
            full = self.root / rel   # dated by the chat's day
            full.write_text(re.sub(r"^date: .*$", f"date: {when:%Y-%m-%d}", full.read_text(), count=1, flags=re.M))
            self._note_activity(rel, when)
        return str(rel)[:-3]

    # A chat log stays filed under the day it started; this index records when each one last had activity,
    # so a conversation resumed today counts as recent without reading every old log.
    @property
    def _activity_file(self) -> Path:
        return self.root / INTERNAL / "chat-activity.json"

    def _activity(self) -> dict[str, str]:
        try:
            data = json.loads(self._activity_file.read_text())
            return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}   # missing or damaged: chats fall back to their start day

    def _note_activity(self, rel: Path, when: datetime) -> None:
        data = self._activity()
        cutoff = (when.date() - timedelta(days=lifecycle.CATCH_UP_MAX_DAYS)).isoformat()
        data = {k: v for k, v in data.items() if v[:10] >= cutoff and (self.root / (k + ".md")).exists()}
        data[rel.with_suffix("").as_posix()] = when.date().isoformat()
        self._activity_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._activity_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, sort_keys=True))
        tmp.replace(self._activity_file)

    def recent_chats(self, days: int = 3, now: datetime | None = None, limit: int = 12) -> list[dict]:
        """The chat logs with activity in the last `days` days, from any AI, most recently active first, with
        the start of each summary and its latest update. `day` is when the chat started; `active` is when it
        last had something added."""
        now = now or self.now()
        base = self.root / "chats"
        if not base.is_dir():
            return []
        cutoff = date.fromordinal(now.date().toordinal() - days).isoformat()
        active: dict[str, str] = {}
        for day in (d for d in base.iterdir() if d.is_dir() and not d.name.startswith(".")):
            if parse_date(day.name) and day.name >= cutoff:
                for note in day.glob("*.md"):
                    if note.stem != day.name:   # skip the day's hub note
                        active[note.relative_to(self.root).with_suffix("").as_posix()] = day.name
        for rel, last in self._activity().items():   # older chats resumed since the cutoff
            if last[:10] >= cutoff and rel.startswith("chats/"):
                active[rel] = max(last[:10], active.get(rel, ""))
        found = []
        for rel, last in sorted(active.items(), key=lambda kv: (kv[1], kv[0]), reverse=True):
            try:
                full = self._inside(Path(rel + ".md"))
                text = full.read_text()
            except (ValueError, OSError, UnicodeDecodeError):
                continue
            found.append({"path": rel, "day": rel.split("/")[1], "active": last,
                          "title": (re.search(r"^# (.+)$", text, re.M) or [None, full.stem])[1],
                          "summary": chat_summary(text)})
            if len(found) >= limit:
                break
        return found

    def search(self, query: str, limit: int = 5, now: date | datetime | None = None,
               current: bool = False) -> list[dict]:
        """Best-matching notes, best first.

        Lexical BM25 (so a long note that repeats a word doesn't beat a short note that is about it), a
        title bonus, then a recency weight by note type (lifecycle.py): chat logs fade in weeks, notes in
        months, `decay: none` notes and lasting types never. The snippet comes from the newest matching part.

        Two policies (docs/MEMORY.md):
        - history (default, search_memory): everything stays findable. Notes past their `valid_until`, notes
          that have faded (an adaptive type, untouched for three half-lives), text a correction replaced, and
          superseded or faded observations count at EXPIRED_WEIGHT and are labelled.
        - current (catch_up): only what applies now. All of the above is left out, before the limit is applied.
        """
        terms = query_terms(query)
        if not terms:
            return []
        moment = now if now is not None else self.now()
        today = moment.date() if isinstance(moment, datetime) else moment
        docs = []
        for rel in self._note_rels():
            if rel == PROFILE_NAME:
                continue   # already sent as server instructions
            try:
                text = (self.root / rel).read_text()
            except (OSError, UnicodeDecodeError):
                continue
            live, past, why = self._split_history(rel, text, today)
            docs.append((rel, text, live, past, why))
        if not docs:
            return []
        stats = []
        for rel, text, live, past, why in docs:
            lc, pc = term_counts(live.lower(), terms), term_counts(past.lower(), terms) if past else {}
            stats.append((rel, text, live, past, why, lc, pc))
        lengths = [max(1, len(text.split())) for _, text, *_ in docs]
        avg = sum(lengths) / len(lengths)
        n = len(docs)
        df = {t: sum(1 for *_, lc, pc in stats if lc.get(t) or pc.get(t)) for t in terms}
        k1, b = 1.2, 0.75

        def bm25(counts: dict, title: str, length: int) -> float:
            score = 0.0
            for t in terms:
                tf = counts.get(t, 0)
                if not tf:
                    continue
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * length / avg))
                if t in title:
                    score += idf   # a word in the title is worth a lot
            return score

        results = []
        for (rel, text, live, past, why, lc, pc), length in zip(stats, lengths):
            in_live, in_past = any(lc.values()), any(pc.values())
            if not in_live and not in_past:
                continue
            labels = {}
            title = self._scan_title(rel, text)
            # History search: when the older text matches words of the query the current text doesn't ("Exam 2
            # Nov 3" after a correction to Nov 10), that older part is the answer, shown as history. Counted on
            # the words people wrote, not front matter or update headings, whose dates would match anything.
            if in_live and in_past and not current:
                in_live = len(_matched(_body(live), terms)) >= len(_matched(_body(past), terms))
            if in_live:
                score, snippet_from = bm25(lc, title.lower(), length), live
            else:   # matches only text that is no longer current
                if current:
                    continue
                score, snippet_from = bm25(pc, title.lower(), length) * lifecycle.EXPIRED_WEIGHT, past
                labels["history"] = why
            front = front_matter(text)
            updated = latest_date(text, today) or parse_date(front.get("date"))
            age = (today - updated).days if updated else 0
            half_life = note_half_life(rel, front)
            score *= lifecycle.recency_weight(age, half_life)
            if half_life is not None and lifecycle.decay(age, half_life) < lifecycle.CONTEXT_MIN_SCORE:
                if current:
                    continue   # faded: not part of what applies now
                labels["faded"] = f"last changed {updated.isoformat() if updated else 'long ago'}; may be out of date"
            valid_until = parse_valid_until(front.get("valid_until"))
            if has_expired(valid_until, moment):
                if current:
                    continue
                score *= lifecycle.EXPIRED_WEIGHT
                labels["expired"] = f"valid until {valid_until.isoformat()}; it may no longer apply"
            hit = {"path": rel, "title": title, "score": round(score, 3),
                   "updated": updated.isoformat() if updated else None,
                   "snippet": best_snippet(snippet_from, terms), **labels}
            results.append(hit)
        results.sort(key=lambda r: r["score"], reverse=True)
        return results[:limit]

    def _split_history(self, rel: str, text: str, today: date) -> tuple[str, str, str]:
        """(current text, text kept only as history, why it is history). Observation notes keep superseded and
        faded lines as history; a note with a correction keeps what came before the latest correction."""
        if rel.startswith("fingerprint/"):
            from thread.fingerprint import split_for_search   # fingerprint builds on this module
            split = split_for_search(rel, text, today)
            if split:
                return split
        marks = list(REPLACES_RE.finditer(text))
        if marks:
            last = marks[-1]
            head = next((line for line in text.splitlines() if line.startswith("# ")), "")
            return (head + "\n" + text[last.start():], text[:last.start()],
                    f"older text, replaced on {last.group(1)}")
        return text, "", ""

    @staticmethod
    def _scan_title(rel: str, text: str) -> str:
        return next((line[2:].strip() for line in text.splitlines() if line.startswith("# ")), rel.rsplit("/", 1)[-1][:-3])

    def read(self, path: str) -> str:
        """A note's text. Only notes: not folders, not the trash or Thread's own files, nothing outside."""
        full = self._inside(Path(path))
        if full.suffix != ".md":
            raise ValueError("Only notes can be read")
        return full.read_text()

    def tree(self, folder: str = "") -> str:
        """Indented folder/note listing for the AI.

        Above TREE_FULL_LIMIT notes, returns per-folder counts and the newest notes instead. Pass `folder`
        to list one folder in full.
        """
        base = self._inside(Path(folder)) if folder else self.root
        if folder and not base.is_dir():
            raise ValueError(f"No folder called {folder!r}")
        rels = [r for r in self._note_rels() if not folder or r.startswith(folder.strip("/") + "/")]
        if len(rels) <= TREE_FULL_LIMIT:
            lines = []
            for path in sorted(base.rglob("*")):
                if any(part.startswith(".") for part in path.relative_to(self.root).parts):
                    continue
                if path.is_symlink() and not self._visible(path.resolve()):
                    continue   # a link out of the brain, or into its hidden folders, isn't part of it
                rel = path.relative_to(base)
                indent = "  " * (len(rel.parts) - 1)
                lines.append(f"{indent}{rel.name}{'/' if path.is_dir() else ''}")
            return "\n".join(lines) or "(empty)"
        meta = self._scan()
        by_folder: dict[str, list[str]] = {}
        depth = (folder.strip("/").count("/") + 2) if folder else 2   # summarise two levels below `folder`
        for rel in rels:
            parts = rel.split("/")
            key = "/".join(parts[:min(len(parts) - 1, depth)]) or "(top level)"
            by_folder.setdefault(key, []).append(rel)
        lines = [f"{len(rels)} notes in {len(by_folder)} folders. Too many to list one by one, so here is each folder "
                 "with its newest notes. Call list_memory with folder=\"<folder>\" to see one folder in full, or "
                 "search_memory to find something specific.", ""]
        for key in sorted(by_folder):
            notes = sorted(by_folder[key], key=lambda r: meta.get(r, (0, 0, "", ""))[3] or "", reverse=True)
            real = [r for r in notes if r in meta and not self.is_hub(Path(r))]   # skip the folder's hub
            newest = ", ".join(meta[r][2] for r in real[:3])
            count = f"{len(notes)} note{'' if len(notes) == 1 else 's'}"
            lines.append(f"{key}/  ({count})" + (f"  newest: {newest}" if newest else ""))
        return "\n".join(lines)
