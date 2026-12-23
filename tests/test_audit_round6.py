"""Regression tests for the sixth review: chat backup bookkeeping that is valid JSON but not valid state,
exclusion records for chats Thread doesn't hold, and credentials split across adjacent chat messages.
Synthetic data only; credentials are built at runtime."""

import json

import pytest

from thread import chats as chats_mod
from thread import lifecycle
from thread.chats import ChatBackup, QuotaError, StateError

DAY = 86400
T0 = 1_800_000_000
PW = "Zq-" + "8817" + "-vxk"   # synthetic password
KEY = "chatgpt-abcdef12"


def chat(*texts, chat_id="abcdef12"):
    return {"source": "chatgpt", "chat_id": chat_id,
            "messages": [{"id": f"m{i}", "role": "user" if i % 2 == 0 else "assistant", "text": t}
                         for i, t in enumerate(texts)]}


def stored(folder, key=KEY):
    path = folder / f"{key}.json"
    return json.loads(path.read_text()) if path.exists() else None


def deleted_chat(tmp_path):
    """An account where the user backed up a chat and then deleted it."""
    folder = tmp_path / "chats"
    backup = ChatBackup(folder)
    backup.save(chat("hello"), now=T0)
    backup.save(chat("another one", chat_id="ffffff99"), now=T0)
    backup.delete(KEY, now=T0 + 1)
    return folder, backup


def try_reupload(backup):
    try:
        return backup.save(chat("hello"), now=T0 + 2)
    except (StateError, ValueError) as e:
        return e


# ---------- 1. state that parses but isn't valid ----------
@pytest.mark.parametrize("bad", [
    {},
    {"expired": {}},                                          # incomplete: no exclusions at all
    {"excluded": {}},                                         # incomplete
    {"expired": {}, "excluded": []},                          # wrong type
    {"expired": [], "excluded": {}},
    {"expired": {}, "excluded": {}, "seen": []},
    {"expired": {}, "excluded": {"not-a-hash": T0}},          # wrong key shape
    {"expired": {}, "excluded": {"0" * 32: "yesterday"}},     # wrong value type
    {"expired": {}, "excluded": {"0" * 32: True}},
    [],
    "state",
    None,
])
def test_invalid_primary_state_falls_back_to_the_backup(tmp_path, bad):
    folder, backup = deleted_chat(tmp_path)
    (folder / ".state.json").write_text(json.dumps(bad))
    out = try_reupload(backup)
    assert stored(folder) is None
    assert isinstance(out, dict) and out.get("excluded") is True


@pytest.mark.parametrize("bad", [{}, {"expired": {}}, {"expired": {}, "excluded": []}, []])
def test_invalid_primary_and_backup_fail_closed(tmp_path, bad):
    folder, backup = deleted_chat(tmp_path)
    (folder / ".state.json").write_text(json.dumps(bad))
    (folder / ".state.json.bak").write_text(json.dumps(bad))
    assert isinstance(try_reupload(backup), StateError)
    assert stored(folder) is None


def test_a_valid_but_emptied_primary_does_not_drop_the_backups_exclusions(tmp_path):
    folder, backup = deleted_chat(tmp_path)
    (folder / ".state.json").write_text(json.dumps({"expired": {}, "excluded": {}, "seen": {}}))
    assert try_reupload(backup)["excluded"] is True
    assert stored(folder) is None


def test_both_state_files_removed_after_bookkeeping_began_fail_closed(tmp_path):
    folder, backup = deleted_chat(tmp_path)
    (folder / ".state.json").unlink()
    (folder / ".state.json.bak").unlink()
    assert isinstance(try_reupload(backup), StateError)
    assert stored(folder) is None


def test_a_damaged_state_is_repaired_from_the_backup_on_the_next_write(tmp_path):
    folder, backup = deleted_chat(tmp_path)
    (folder / ".state.json").write_text("{}")
    backup.save(chat("new chat", chat_id="eeeeee77"), now=T0 + 3)
    assert chats_mod._valid_state(json.loads((folder / ".state.json").read_text())) is not None
    (folder / ".state.json.bak").write_text("{}")   # now the other copy is damaged
    assert try_reupload(backup)["excluded"] is True


def test_legacy_state_without_version_clocks_is_still_accepted(tmp_path):
    folder, backup = deleted_chat(tmp_path)
    state = json.loads((folder / ".state.json").read_text())
    legacy = {"expired": state["expired"], "excluded": state["excluded"]}   # the first format had no "seen"
    (folder / ".state.json").write_text(json.dumps(legacy))
    (folder / ".state.json.bak").unlink()
    assert try_reupload(backup)["excluded"] is True
    backup.save(chat("still works", chat_id="dddddd55"), now=T0 + 3)
    assert stored(folder, "chatgpt-dddddd55")["messages"][0]["text"] == "still works"


def test_backups_from_before_bookkeeping_still_load(tmp_path):
    """Chat files from before the state file existed (no `screened` marker, no state) are a fresh start."""
    folder = tmp_path / "chats"
    folder.mkdir()
    (folder / f"{KEY}.json").write_text(json.dumps({
        "source": "chatgpt", "chat_id": "abcdef12", "title": "Old", "first_saved": T0,
        "messages": [{"id": "m0", "role": "user", "text": "hello"}]}))
    backup = ChatBackup(folder)
    assert backup.save(chat("hello", "more"), now=T0 + DAY)["messages"] == 2


# ---------- 2. exclusions for chats Thread doesn't hold ----------
def test_made_up_chat_ids_cannot_grow_the_bookkeeping_without_limit(tmp_path, monkeypatch):
    folder = tmp_path / "chats"
    backup = ChatBackup(folder)
    backup.save(chat("hello"), now=T0)
    backup.delete(KEY, now=T0 + 1)
    real = json.loads((folder / ".state.json").read_text())["excluded"]
    monkeypatch.setattr(lifecycle, "CHAT_BACKUP_MAX_BYTES", 4000)
    refused = 0
    for i in range(200):
        try:
            backup.delete(f"chatgpt-fake{i:06d}", now=T0 + 2)
        except QuotaError:
            refused += 1
    assert refused > 0
    on_disk = sum(p.stat().st_size for p in folder.iterdir() if p.name.startswith(".state"))
    assert on_disk <= 4000
    excluded = json.loads((folder / ".state.json").read_text())["excluded"]
    assert real.items() <= excluded.items()   # nothing already recorded was dropped to make room


def test_deleting_a_chat_thread_holds_always_succeeds_when_full(tmp_path, monkeypatch):
    folder = tmp_path / "chats"
    backup = ChatBackup(folder)
    backup.save(chat("hello " * 50), now=T0)
    monkeypatch.setattr(lifecycle, "CHAT_BACKUP_MAX_BYTES", 10)   # far over
    assert backup.delete(KEY, now=T0 + 1) is True
    assert stored(folder) is None
    assert backup.save(chat("hello " * 50), now=T0 + 2)["excluded"] is True


def test_deleting_the_same_chat_twice_adds_no_record(tmp_path, monkeypatch):
    folder = tmp_path / "chats"
    backup = ChatBackup(folder)
    backup.delete("chatgpt-gone0001", now=T0)
    before = (folder / ".state.json").read_bytes()
    monkeypatch.setattr(lifecycle, "CHAT_BACKUP_MAX_BYTES", 10)
    assert backup.delete("chatgpt-gone0001", now=T0 + 5) is False   # already excluded: no error, no growth
    assert (folder / ".state.json").read_bytes() == before


# ---------- 3. a credential split across adjacent messages ----------
def test_a_password_split_across_adjacent_messages_is_not_stored(tmp_path):
    folder = tmp_path / "chats"
    backup = ChatBackup(folder)
    upload = chat("what's the lab login?", "the password is", f"{PW} for the shared box", "thanks")
    backup.save(upload, now=T0)
    text = (folder / f"{KEY}.json").read_text()
    assert PW not in text
    msgs = stored(folder)["messages"]
    assert [m["id"] for m in msgs] == ["m0", "m1", "m2", "m3"]
    assert "for the shared box" in msgs[2]["text"] and msgs[3]["text"] == "thanks"


def test_cross_message_screening_keeps_ids_clocks_and_deduplication(tmp_path):
    folder = tmp_path / "chats"
    backup = ChatBackup(folder)
    upload = chat("the password is", PW)
    backup.save(upload, now=T0)
    first = stored(folder)["messages"]
    assert first[1]["hash"] == chats_mod._message_hash("chatgpt", "abcdef12", "m1", PW)   # from the upload
    backup.save(upload, now=T0 + 5 * DAY)   # the extension resends the whole chat
    again = stored(folder)["messages"]
    assert [(m["id"], m["hash"], m["first_seen"]) for m in again] == [(m["id"], m["hash"], T0) for m in first]
    backup.save(upload, now=T0 + 11 * DAY)   # past retention: gone, and a resend doesn't bring it back
    assert stored(folder) is None
    backup.save(upload, now=T0 + 12 * DAY)
    assert stored(folder) is None


def test_a_split_password_at_the_message_cap_edge_is_not_stored(tmp_path, monkeypatch):
    monkeypatch.setattr(chats_mod, "MAX_MESSAGES", 2)
    folder = tmp_path / "chats"
    ChatBackup(folder).save(chat("hi", "the password is", PW), now=T0)
    assert PW not in (folder / f"{KEY}.json").read_text()


def test_files_screened_one_message_at_a_time_are_screened_across_without_new_hashes(tmp_path):
    folder = tmp_path / "chats"
    folder.mkdir()
    msgs = [{"id": f"m{i}", "role": "user", "text": t, "first_seen": T0,
             "hash": chats_mod._message_hash("chatgpt", "abcdef12", f"m{i}", t)}
            for i, t in enumerate(["the password is", PW])]
    (folder / f"{KEY}.json").write_text(json.dumps({"source": "chatgpt", "chat_id": "abcdef12", "title": "t",
                                                     "first_saved": T0, "messages": msgs, "screened": 1}))
    state = {"expired": {}, "excluded": {}, "seen": {m["hash"]: T0 for m in msgs}}
    for name in (".state.json", ".state.json.bak"):
        (folder / name).write_text(json.dumps(state))
    ChatBackup(folder).cleanup(now=T0 + DAY)
    after = stored(folder)
    assert PW not in json.dumps(after)
    assert [(m["id"], m["hash"], m["first_seen"]) for m in after["messages"]] == \
           [(m["id"], m["hash"], T0) for m in msgs]


def test_ordinary_adjacent_messages_are_left_alone(tmp_path):
    folder = tmp_path / "chats"
    texts = ["what is a pointer", "an address in memory", "what's my password policy for the lab?", "use a manager"]
    ChatBackup(folder).save(chat(*texts), now=T0)
    assert [m["text"] for m in stored(folder)["messages"]] == texts
