"""Chat backup uploaded by the browser extension: one JSON file per chat.

Retention is per message version: each version of a message (its text, as a hash) is kept for
CHAT_BACKUP_RETENTION_DAYS from the moment Thread first received that version, and then deleted.
Re-uploading a chat (the extension sends the whole conversation each time) can't restart that clock:
- every version received in the last CHAT_BACKUP_RETENTION_DAYS keeps its first-received time in the state
  file, so editing a message and then going back to the old wording restores the old clock, not a new one;
- when a version expires, its hash (never its text) is kept as a tombstone for TOMBSTONE_RETENTION_DAYS, and
  an upload carrying a tombstoned version drops it.
A message dropped by the MAX_MESSAGES cap keeps its clock the same way.

A chat the user deletes is excluded: later uploads of it are refused, so it never comes back.

Everything stored is screened: message text and titles have credentials replaced with "[removed: <kind>]"
(adjacent messages are screened together too, so a credential split between two of them is caught),
a URL is kept only if it is the chat's own page on ChatGPT or Claude (no query string), and an id that
isn't a plain id is replaced by a hash of itself. Files written before screening existed are cleaned the
first time they are touched.

The state file (tombstones, exclusions, version clocks) is written with a backup copy. A copy counts only if it
has the shape Thread writes (an empty or partial object doesn't); exclusions and tombstones from both valid
copies are kept. If neither copy is valid, or both are missing after chats were already backed up with
bookkeeping, uploads are refused rather than risk accepting a chat the user deleted; expired messages are still
removed. Excluding a chat Thread doesn't hold counts toward the quota; deleting one it holds never does.
Bookkeeping counts toward the account's CHAT_BACKUP_MAX_BYTES: an upload is checked against what the account
would hold afterwards (both state copies included) before anything is written.

Expired messages are removed whenever the account's chats are touched, and by `sweep_all`, which the
online server runs on a timer so accounts nobody signs in to are cleaned up too.
"""

import contextlib
import fcntl
import hashlib
import json
import math
import re
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from thread import lifecycle, secretscan

RETENTION_DAYS = lifecycle.CHAT_BACKUP_RETENTION_DAYS
SOURCES = {"chatgpt": "ChatGPT", "claude": "Claude"}
# The only pages a backed-up chat's link may point at.
CHAT_HOSTS = {"chatgpt": {"chatgpt.com", "chat.openai.com"}, "claude": {"claude.ai"}}
ROLES = {"user", "assistant"}
CHAT_ID = re.compile(r"^[A-Za-z0-9-]{6,80}$")
CHAT_PATH = re.compile(r"^/[A-Za-z0-9/_-]{0,300}$")   # a chat's own page: no encoded characters, no dots
MESSAGE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")
MAX_MESSAGES = 2000   # per chat; guards against runaway uploads
STATE = ".state.json"   # tombstones, excluded chats, version clocks
STATE_HASH = re.compile(r"^[0-9a-f]{32}$")
SCREENED = 2   # files marked with this were screened for credentials (2: across adjacent messages too)


class QuotaError(ValueError):
    """The account's chat backups would go over CHAT_BACKUP_MAX_BYTES."""


class StateError(ValueError):
    """The state file and its backup are both unreadable."""


def _message_hash(source: str, chat_id: str, mid: str, text: str) -> str:
    return hashlib.sha256(f"{source}\0{chat_id}\0{mid}\0{text}".encode()).hexdigest()[:32]


def _chat_hash(source: str, chat_id: str) -> str:
    return hashlib.sha256(f"{source}\0{chat_id}".encode()).hexdigest()[:32]


def _valid_state(data) -> dict | None:
    """The state if it has the shape Thread writes, else None. `expired` and `excluded` have been in every
    version of the file; `seen` came later and may be missing. Each maps a 32-character hash to a time."""
    if not isinstance(data, dict) or not isinstance(data.get("expired"), dict) or not isinstance(data.get("excluded"), dict):
        return None
    out = {"expired": data["expired"], "excluded": data["excluded"], "seen": data.get("seen", {})}
    for table in out.values():
        if not isinstance(table, dict):
            return None
        for h, t in table.items():
            if not (isinstance(h, str) and STATE_HASH.match(h) and isinstance(t, (int, float))
                    and not isinstance(t, bool) and math.isfinite(t)):
                return None
    return {k: dict(v) for k, v in out.items()}


def _clean_id(raw: str) -> str:
    """A message id as stored: itself if it is a plain id, otherwise a hash of it (same input, same id)."""
    raw = str(raw)
    if MESSAGE_ID.match(raw) and not secretscan.find(raw):
        return raw
    return "h-" + hashlib.sha256(raw.encode()).hexdigest()[:24]


def _clean_url(source: str, url: str) -> str:
    """The chat's own https page on its app, without query or fragment; anything else is dropped."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    if parts.scheme != "https" or (parts.hostname or "") not in CHAT_HOSTS.get(source, set()) or parts.username:
        return ""
    path = parts.path
    if not CHAT_PATH.match(path) or secretscan.find(path) or secretscan.find(unquote(path)):
        return ""
    return f"https://{parts.hostname}{path}"


def _redact(text: str) -> str:
    return secretscan.redact(text)[0]


def _screen_across(messages: list[dict]) -> None:
    """Remove a credential split across adjacent messages ("password:" in one, the value in the next), the way
    a note's title and text are screened together. Only the stored text changes: ids, hashes (taken from the
    text as uploaded) and clocks stay, so deduplication and retention work as before."""
    cleaned, _ = secretscan.redact_parts([m["text"] for m in messages])
    for m, text in zip(messages, cleaned):
        m["text"] = text


def _title(text: str) -> str:
    """Screened before it is cut (cutting first can hide a credential's shape), and again after."""
    return _redact(_redact(str(text))[:200])


class ChatBackup:
    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def _path(self, key: str) -> Path:
        source, _, chat_id = key.partition("-")
        if source not in SOURCES or not CHAT_ID.match(chat_id) or secretscan.find(chat_id):
            raise ValueError("Unknown chat")
        return self.folder / f"{source}-{chat_id}.json"

    @contextlib.contextmanager
    def _locked(self):
        """One writer at a time for this account's backups (two tabs uploading at once can't lose messages)."""
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.folder / ".lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    # ---- tombstones, exclusions and version clocks ----
    def _state(self) -> dict:
        """The state, merged from the main file and its backup (each must pass `_valid_state`). Exclusions and
        tombstones from either copy are kept, so one copy emptied or rolled back can't let a deleted chat back
        in. No copy yet and no chat written since bookkeeping began: a fresh state. Otherwise, if no copy is
        valid: StateError, so nothing proceeds as if the user's exclusions didn't exist."""
        found_any, good = False, []
        for name in (STATE, STATE + ".bak"):
            try:
                data = json.loads((self.folder / name).read_text())
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                found_any = True
                continue
            found_any = True
            valid = _valid_state(data)
            if valid is not None:
                good.append(valid)
        if good:
            merged = {"expired": {}, "excluded": {}, "seen": {}}
            for data in good:
                for h, t in data["excluded"].items():   # chat hash -> when the user deleted it
                    merged["excluded"][h] = min(t, merged["excluded"].get(h, t))
                for h, t in data["expired"].items():    # version hash -> drop the tombstone after (unix time)
                    merged["expired"][h] = max(t, merged["expired"].get(h, t))
                for h, t in data["seen"].items():       # version hash -> when Thread first received it
                    merged["seen"][h] = min(t, merged["seen"].get(h, t))
            return merged
        if found_any or self._written_since_bookkeeping():
            raise StateError("Chat backup is paused: its bookkeeping file is damaged. Report it from Thread's "
                             "Settings so it can be repaired; nothing you backed up is lost.")
        return {"expired": {}, "excluded": {}, "seen": {}}

    def _written_since_bookkeeping(self) -> bool:
        """True if a chat file was written by a version that keeps the state file (it carries `screened`), so a
        missing state means it was lost, not that it never existed (backups from before it have no marker)."""
        for path in self._files():
            try:
                if "screened" in json.loads(path.read_text()):
                    return True
            except (OSError, ValueError, TypeError):
                continue
        return False

    @staticmethod
    def _state_body(data: dict, now: float) -> str:
        data["expired"] = {h: t for h, t in data["expired"].items() if t > now}
        return json.dumps(data)

    def _save_state(self, data: dict, now: float) -> None:
        body = self._state_body(data, now)
        for name in (STATE, STATE + ".bak"):   # the backup lets a torn write be recovered
            tmp = self.folder / (name + ".tmp")
            tmp.write_text(body)
            tmp.chmod(0o600)
            tmp.replace(self.folder / name)

    @staticmethod
    def _write(path: Path, chat: dict) -> None:
        chat = {k: v for k, v in chat.items() if k != "key"}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(chat))
        tmp.chmod(0o600)
        tmp.replace(path)

    def _used_bytes(self, skip: Path | None = None) -> int:
        """Chats plus Thread's own bookkeeping for them: both are stored for this account."""
        own = [self.folder / STATE, self.folder / (STATE + ".bak")]
        return (sum(p.stat().st_size for p in self._files() if p != skip)
                + sum(p.stat().st_size for p in own if p.exists()))

    def _files(self) -> list[Path]:
        """The chat files (not the hidden state file, which glob("*.json") would also match)."""
        return sorted(p for p in self.folder.glob("*.json") if not p.name.startswith("."))

    def save(self, chat: dict, now: float | None = None) -> dict:
        """Insert or merge a chat; messages are deduplicated by id. Credentials in messages are replaced
        with "[removed: <kind>]" before anything is written."""
        now = now or time.time()
        source, chat_id = str(chat.get("source", "")), str(chat.get("chat_id", ""))
        path = self._path(f"{source}-{chat_id}")
        cutoff = now - RETENTION_DAYS * 86400
        with self._locked():
            self._cleanup(now)
            state = self._state()
            if _chat_hash(source, chat_id) in state["excluded"]:
                return {"key": path.stem, "messages": 0, "excluded": True}
            try:
                saved = json.loads(path.read_text())
            except (FileNotFoundError, json.JSONDecodeError):
                saved = {"source": source, "chat_id": chat_id, "first_saved": now, "messages": [], "screened": SCREENED}
            saved["title"] = _title(chat.get("title") or saved.get("title") or "Untitled chat")
            saved["url"] = _clean_url(source, chat.get("url") or "") or saved.get("url", "")
            saved["updated"] = now
            seen, expired = state["seen"], state["expired"]
            for m in saved["messages"]:   # files from before the version clocks
                seen.setdefault(m["hash"], m["first_seen"])
            by_id = {m["id"]: m for m in saved["messages"]}
            incoming = []
            for m in chat.get("messages") or []:
                if not isinstance(m, dict):
                    continue
                mid, role, text = _clean_id(str(m.get("id", ""))[:200]), m.get("role"), str(m.get("text", ""))
                if not str(m.get("id", "")) or role not in ROLES or not text.strip():
                    continue
                digest = _message_hash(source, chat_id, mid, text)
                if expired.get(digest, 0) > now:
                    continue   # its days are over; a re-upload doesn't bring it back
                first = seen.setdefault(digest, now)
                if first < cutoff:   # a version received too long ago (e.g. the wording before an edit)
                    expired[digest] = now + lifecycle.TOMBSTONE_RETENTION_DAYS * 86400
                    del seen[digest]
                    continue
                old = by_id.get(mid)
                if old is None or old["hash"] != digest:
                    by_id[mid] = {"id": mid, "role": role, "text": _redact(text), "hash": digest, "first_seen": first}
                if mid not in incoming:
                    incoming.append(mid)
            # The upload's own order wins, so the MAX_MESSAGES cap drops the same (oldest) messages every time.
            order = [m["id"] for m in saved["messages"] if m["id"] not in incoming] + incoming
            kept = [by_id[i] for i in order if i in by_id]
            _screen_across(kept)   # before the cap, so half of a split credential can't be left at the edge
            saved["messages"] = kept[-MAX_MESSAGES:]
            saved["screened"] = SCREENED
            if not saved["messages"]:
                self._save_state(state, now)
                return {"key": path.stem, "messages": 0}
            body = json.dumps(saved)
            # What the account would hold after this upload: the other chats, this chat as it would be written,
            # and both copies of the state as they would be written. Nothing is written if that is too much,
            # so a refused upload changes nothing (exclusions and clocks already stored stay as they were).
            projected = (sum(p.stat().st_size for p in self._files() if p != path) + len(body.encode())
                         + 2 * len(self._state_body(state, now).encode()))
            if projected > lifecycle.CHAT_BACKUP_MAX_BYTES:
                raise QuotaError("Your chat backup is full. Delete some backed-up chats in Thread → Me → Chats.")
            self._write(path, saved)
            self._save_state(state, now)
        return {"key": path.stem, "messages": len(saved["messages"])}

    def _each(self):
        """Yield saved chats one at a time to bound memory use."""
        for path in self._files():
            try:
                chat = json.loads(path.read_text())
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(chat, dict) or chat.get("source") not in SOURCES:
                continue
            chat["key"] = path.stem
            yield chat

    def cleanup(self, now: float | None = None) -> int:
        """Delete every message version received more than RETENTION_DAYS ago, and chats left empty. Returns
        how many chats were removed entirely."""
        if not self.folder.is_dir():
            return 0
        with self._locked():
            return self._cleanup(now or time.time())

    def _upgrade(self, chat: dict, moves: dict[str, str]) -> bool:
        """Bring a file from an earlier version up to date, the way `save` would store it now: each message id
        cleaned and its hash computed from the cleaned id and the text as uploaded (so a re-upload matches it
        instead of adding a copy), its clock kept, then credentials removed. A hash that changes is recorded
        in `moves` (old -> new) so the state's clocks and tombstones follow it. True if changed."""
        if chat.get("screened") == SCREENED:
            return False
        if chat.get("screened") == 1:   # screened one message at a time: hashes already final, only screen across
            msgs = [m for m in chat.get("messages", []) if isinstance(m, dict) and isinstance(m.get("text"), str)]
            _screen_across(msgs)
            chat["messages"] = msgs
            chat["screened"] = SCREENED
            return True
        source, chat_id = chat["source"], str(chat.get("chat_id", ""))
        good, ids = [], set()
        for m in chat.get("messages", []):
            if not isinstance(m, dict) or not isinstance(m.get("text"), str) or not m.get("id"):
                continue   # unreadable: dropped
            mid = _clean_id(str(m["id"])[:200])
            digest = _message_hash(source, chat_id, mid, m["text"])
            if m.get("hash") and m["hash"] != digest:
                moves[m["hash"]] = digest
            if mid in ids:
                continue
            ids.add(mid)
            good.append({**m, "id": mid, "hash": digest, "text": _redact(m["text"]),
                         "first_seen": m.get("first_seen", chat.get("first_saved", 0))})
        _screen_across(good)
        chat["messages"] = good
        chat["title"] = _title(chat.get("title", ""))
        chat["url"] = _clean_url(source, chat.get("url", ""))
        chat["screened"] = SCREENED
        return True

    def _cleanup(self, now: float) -> int:
        cutoff = now - RETENTION_DAYS * 86400
        try:
            state = self._state()
        except StateError:
            state = None   # still delete what is due; tombstones wait until the state is repaired
        gone, changed = 0, False
        for chat in self._each():   # one chat in memory at a time
            moves: dict[str, str] = {}
            upgraded = self._upgrade(chat, moves)
            if state is not None:
                for old, new in moves.items():   # a migrated id keeps its version's clock and tombstone
                    if old in state["seen"]:
                        state["seen"][new] = min(state["seen"].pop(old), state["seen"].get(new, float("inf")))
                    if old in state["expired"]:
                        state["expired"][new] = max(state["expired"][old], state["expired"].get(new, 0))
                    changed = True
            keep = []
            for m in chat.get("messages", []):
                if m.get("first_seen", 0) < cutoff:
                    if state is not None:
                        state["expired"][m["hash"]] = now + lifecycle.TOMBSTONE_RETENTION_DAYS * 86400
                        state["seen"].pop(m["hash"], None)
                    changed = True
                else:
                    keep.append(m)
                    if state is not None and m["hash"] not in state["seen"]:
                        state["seen"][m["hash"]] = m["first_seen"]
                        changed = True
            path = self.folder / f"{chat['key']}.json"
            if not keep:
                path.unlink(missing_ok=True)
                gone += 1
            elif upgraded or len(keep) != len(chat["messages"]):
                chat["messages"] = keep
                self._write(path, chat)
        if state is None:
            return gone
        for digest, first in list(state["seen"].items()):   # versions no file holds any more (edited, capped)
            if first < cutoff:
                state["expired"][digest] = now + lifecycle.TOMBSTONE_RETENTION_DAYS * 86400
                del state["seen"][digest]
                changed = True
        if changed or any(t <= now for t in state["expired"].values()):   # also drop tombstones past their year
            self._save_state(state, now)
        return gone

    def delete(self, key: str, now: float | None = None) -> bool:
        """Delete a backed-up chat now and refuse later uploads of it. If the state file is damaged the chat
        is still deleted, and uploads stay refused until it's repaired (StateError is raised to say so).
        Deleting a chat Thread holds is never refused for space. Excluding a chat it doesn't hold (already
        gone, or never uploaded) adds a record too, but only while the account is under
        CHAT_BACKUP_MAX_BYTES (QuotaError otherwise), so made-up keys can't grow the bookkeeping without
        limit. Existing exclusions are never dropped to make room."""
        path = self._path(key)
        source, _, chat_id = key.partition("-")
        now = now or time.time()
        with self._locked():
            existed = path.exists()
            path.unlink(missing_ok=True)
            state = self._state()
            digest = _chat_hash(source, chat_id)
            if digest in state["excluded"]:
                return existed
            state["excluded"][digest] = int(now)
            if not existed:
                projected = (sum(p.stat().st_size for p in self._files())
                             + 2 * len(self._state_body(state, now).encode()))
                if projected > lifecycle.CHAT_BACKUP_MAX_BYTES:
                    raise QuotaError("Your chat backup is full, so Thread can't record more chats to skip. "
                                     "Delete some backed-up chats in Thread → Me → Chats.")
            self._save_state(state, now)
        return existed

    @staticmethod
    def _oldest_message(chat: dict) -> float:
        return min((m.get("first_seen", chat.get("first_saved", 0)) for m in chat["messages"]),
                   default=chat.get("first_saved", 0))

    def overview(self, now: float | None = None) -> list[dict]:
        now = now or time.time()
        self.cleanup(now)
        out = []
        for c in self._each():   # stream: one chat in memory at a time
            first_user = next((m["text"] for m in c["messages"] if m["role"] == "user"), "")
            out.append({"key": c["key"], "source": SOURCES[c["source"]], "title": c.get("title", ""),
                        "url": c.get("url", ""), "messages": len(c["messages"]), "updated": c.get("updated"),
                        # when the oldest message goes; newer messages stay longer
                        "deletes_in_days": max(0, round(RETENTION_DAYS - (now - self._oldest_message(c)) / 86400, 1)),
                        "preview": " ".join(first_user.split())[:140]})
        return sorted(out, key=lambda c: c["updated"] or 0, reverse=True)

    def export(self):
        """Every backed-up chat, one at a time (for the memory download)."""
        self.cleanup()
        for c in self._each():
            c["source_name"] = SOURCES[c["source"]]
            yield c

    def get(self, key: str) -> dict:
        self.cleanup()
        path = self._path(key)
        if not path.exists():
            raise FileNotFoundError("That chat isn't backed up (or its 10 days are up).")
        chat = json.loads(path.read_text())
        chat["key"] = key
        chat["source_name"] = SOURCES[chat["source"]]
        return chat

    def search(self, query: str, limit: int = 8) -> list[dict]:
        """Chats whose messages mention the query's words, best first, with the newest matching lines."""
        self.cleanup()
        words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2 or not w.isascii()] or [query.lower().strip()]
        hits = []
        for c in self._each():
            matches = [m for m in c["messages"] if any(w in m["text"].lower() for w in words)]
            title_hit = any(w in c.get("title", "").lower() for w in words)
            if not matches and not title_hit:
                continue
            score = sum(sum(m["text"].lower().count(w) for w in words) for m in matches) + 3 * title_hit
            snippets = [f'{m["role"]}: {" ".join(m["text"].split())[:200]}' for m in matches[-3:]]
            hits.append({"chat": c["key"], "title": c.get("title", ""), "app": SOURCES[c["source"]],
                         "score": score, "matches": snippets})
        return sorted(hits, key=lambda h: h["score"], reverse=True)[:limit]


def sweep_all(data_root: Path, now: float | None = None) -> dict:
    """Retention for every account: expired chat messages and old trash. Safe to run at any time. One
    account's damaged files never stop the others from being cleaned."""
    from thread.brain import Brain
    now = now or time.time()
    chats = trash = 0
    for home in sorted((Path(data_root) / "users").glob("*")):
        if not re.fullmatch(r"[0-9a-f]{16}", home.name):
            continue
        try:
            if (home / "chats").is_dir():
                chats += ChatBackup(home / "chats").cleanup(now)
            if (home / "brain").is_dir():
                trash += Brain(home / "brain").purge_trash(now=now)
        except Exception as e:   # noqa: BLE001 - keep going for every other account
            print(f"Thread retention sweep: one account failed ({type(e).__name__}); the rest continue.")
    return {"chats_removed": chats, "trash_removed": trash}


def start_sweeper(data_root: Path, interval: float = lifecycle.SWEEP_INTERVAL_SECONDS):
    """Run sweep_all now and then every `interval` seconds in a background thread. Returns an Event that
    stops it."""
    import threading

    stop = threading.Event()

    def loop():
        while True:
            try:
                sweep_all(data_root)
            except Exception as e:   # never take the server down, but say what went wrong
                print(f"Thread retention sweep failed: {type(e).__name__}: {e}")
            if stop.wait(interval):
                return
    threading.Thread(target=loop, name="thread-retention", daemon=True).start()
    return stop


def as_markdown(chat: dict) -> str:
    """Render a chat as Markdown."""
    lines = [f"# {chat.get('title', 'Chat')}", "", f"{chat['source_name']} chat, backed up by Thread. {chat.get('url', '')}", ""]
    for m in chat["messages"]:
        lines += [f"**{'You' if m['role'] == 'user' else chat['source_name']}:**", "", m["text"].strip(), ""]
    return "\n".join(lines)
