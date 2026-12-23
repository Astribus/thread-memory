"""Regression tests for the fifth review: credentials split across fields, integration-derived names,
legacy chat ids, projected storage, current context for voice samples and the generated summary, stated
facts and cross-category contradictions, and historical matches. Synthetic data only; credentials are
built at runtime."""

import contextlib
import json
from datetime import date, timedelta

import pytest

from thread import chats as chats_mod
from thread import lifecycle
from thread.brain import Brain
from thread.chats import ChatBackup
from thread.fingerprint import Fingerprint
from thread.server import build_server
from thread.voice import Voice

from test_audit_round4 import TOKEN, FakeCanvas, assert_no_token, call, everything_on_disk, fp

DAY = 86400
T0 = 1_800_000_000
PW = "Zq-" + "8817" + "-vxk"   # synthetic password


@pytest.fixture
def brain(tmp_path):
    return Brain(tmp_path / "brain")


# ---------- 1. a credential split across fields ----------
def test_a_password_split_between_title_and_content_is_not_stored(brain):
    out = call(build_server(brain), "remember", {"title": "password:", "content": f"{PW} for the lab server"})
    assert PW.lower() not in everything_on_disk(brain.root)
    assert "lab server" in everything_on_disk(brain.root) or out.startswith("Not saved")


@pytest.mark.parametrize("args", [
    {"topic": "the password is", "summary": f"{PW} and then we studied"},
    {"topic": "Lab setup", "summary": "the password is", "small_things": [PW, "other"]},
    {"topic": "Lab setup", "summary": "notes", "small_things": ["the password is", PW]},
])
def test_a_password_split_across_chat_log_fields_is_not_stored(brain, args):
    out = call(build_server(brain), "log_chat", {"app": "Example AI", **args})
    assert PW.lower() not in everything_on_disk(brain.root)
    if "Removed before saving" in out:
        assert "password" in out


def test_removal_is_only_reported_when_something_was_removed(brain):
    out = call(build_server(brain), "remember", {"title": "Plan", "content": "nothing secret here"})
    assert "Removed" not in out


# ---------- 2. integration-derived names ----------
class LabelCanvas(FakeCanvas):
    def __init__(self, items, label):
        super().__init__(items)
        self.label = label

    def course_labels(self):
        return {1: self.label}


def test_a_canvas_course_name_is_screened_before_it_becomes_a_folder(brain):
    item = {"course_id": 1, "course": "x", "title": f"Quiz {TOKEN}", "type": "quiz", "due": "2099-01-01T12:00:00Z",
            "submitted": False, "url": f"https://canvas.example/{TOKEN}"}
    call(build_server(brain, LabelCanvas([item], f"Logic {TOKEN}")), "sync_canvas", {})
    assert_no_token(brain.root)
    assert list((brain.root / "classes").rglob("upcoming-deadlines.md"))   # the sync still happened


# ---------- 3. legacy chat backups ----------
def test_a_legacy_credential_shaped_message_id_is_migrated_and_still_merges(tmp_path):
    folder = tmp_path / "chats"
    folder.mkdir()
    raw_id = f"m-{TOKEN}"
    (folder / "chatgpt-abcdef12.json").write_text(json.dumps({
        "source": "chatgpt", "chat_id": "abcdef12", "first_saved": T0, "updated": T0, "title": "t", "url": "",
        "messages": [{"id": raw_id, "role": "user", "text": "hello there"}]}))
    backup = ChatBackup(folder)
    backup.cleanup(now=T0 + DAY)
    assert_no_token(folder)
    backup.save({"source": "chatgpt", "chat_id": "abcdef12",
                 "messages": [{"id": raw_id, "role": "user", "text": "hello there"}]}, now=T0 + 2 * DAY)
    msgs = json.loads((folder / "chatgpt-abcdef12.json").read_text())["messages"]
    assert len(msgs) == 1 and msgs[0]["first_seen"] == T0


def test_a_round_one_file_with_an_unclean_id_keeps_its_clock(tmp_path):
    """Files from the first hardening round already carry hashes computed from the raw id."""
    folder = tmp_path / "chats"
    folder.mkdir()
    raw_id = f"m-{TOKEN}"
    old_hash = chats_mod._message_hash("chatgpt", "abcdef12", raw_id, "hello there")
    (folder / "chatgpt-abcdef12.json").write_text(json.dumps({
        "source": "chatgpt", "chat_id": "abcdef12", "first_saved": T0, "updated": T0, "title": "t", "url": "",
        "messages": [{"id": raw_id, "role": "user", "text": "hello there", "hash": old_hash, "first_seen": T0}]}))
    backup = ChatBackup(folder)
    backup.save({"source": "chatgpt", "chat_id": "abcdef12",
                 "messages": [{"id": raw_id, "role": "user", "text": "hello there"}]}, now=T0 + 2 * DAY)
    assert_no_token(folder)
    msgs = json.loads((folder / "chatgpt-abcdef12.json").read_text())["messages"]
    assert len(msgs) == 1 and msgs[0]["first_seen"] == T0


def test_long_titles_are_screened_before_they_are_cut(tmp_path):
    folder = tmp_path / "chats"
    ChatBackup(folder).save({"source": "claude", "chat_id": "abc123def", "title": "x" * 185 + " " + TOKEN,
                             "messages": [{"id": "m1", "role": "user", "text": "hi"}]}, now=T0)
    assert_no_token(folder)


def test_url_encoded_credentials_in_a_chat_link_are_dropped(tmp_path):
    folder = tmp_path / "chats"
    encoded = TOKEN.replace("_", "%5F")
    ChatBackup(folder).save({"source": "claude", "chat_id": "abc123def", "url": f"https://claude.ai/chat/{encoded}",
                             "messages": [{"id": "m1", "role": "user", "text": "hi"}]}, now=T0)
    assert_no_token(folder)


# ---------- 4. projected storage ----------
def stored_bytes(folder):
    return sum(p.stat().st_size for p in folder.iterdir() if p.is_file() and p.name != ".lock")


def test_an_upload_never_takes_the_account_past_its_quota(tmp_path, monkeypatch):
    monkeypatch.setattr(lifecycle, "CHAT_BACKUP_MAX_BYTES", 5000)
    monkeypatch.setattr(chats_mod, "MAX_MESSAGES", 1)
    folder = tmp_path / "chats"
    upload = {"source": "chatgpt", "chat_id": "abcdef12",
              "messages": [{"id": f"m{i}", "role": "user", "text": f"message number {i}"} for i in range(100)]}
    with contextlib.suppress(chats_mod.QuotaError):
        ChatBackup(folder).save(upload, now=T0)
    assert stored_bytes(folder) <= 5000


def test_a_full_backup_still_honours_deletion(tmp_path, monkeypatch):
    folder = tmp_path / "chats"
    backup = ChatBackup(folder)
    chat = {"source": "chatgpt", "chat_id": "abcdef12", "messages": [{"id": "m1", "role": "user", "text": "x" * 400}]}
    backup.save(chat, now=T0)
    monkeypatch.setattr(lifecycle, "CHAT_BACKUP_MAX_BYTES", stored_bytes(folder))   # now exactly full
    assert backup.delete("chatgpt-abcdef12", now=T0 + 1)
    assert backup.save(chat, now=T0 + 2).get("excluded")                             # still refused, not quota
    assert not (folder / "chatgpt-abcdef12.json").exists()


# ---------- 5. current context: voice samples and the generated summary ----------
def test_old_voice_samples_stay_out_of_current_search(brain):
    Voice(brain).add("ok so the heron plan is basically done", when=date(2020, 3, 1))
    assert not [h for h in brain.search("heron plan", current=True) if h["path"].startswith("fingerprint/")]
    history = brain.search("heron plan")
    assert history and history[0].get("history")


def test_a_stale_generated_summary_is_not_current_context(brain):
    fp(brain, brain.today() - timedelta(days=400)).learn("now", "Training for the plover marathon", "goal")
    assert "plover" in (brain.root / "fingerprint" / "how-i-work.md").read_text()   # written back then
    assert brain.search("plover marathon", current=True) == []


# ---------- 6. stated versus inferred ----------
def test_an_inference_cannot_replace_a_stated_fact(brain):
    server = build_server(brain)
    call(server, "remember", {"title": "Major", "content": "falcon major is physics", "memory_type": "fact",
                              "user_asked": True})
    out = call(server, "remember", {"title": "Major", "content": "falcon major is statistics", "replaces_earlier": True})
    assert out.startswith("Not saved") and "statistics" not in brain.read("inbox/major.md")
    call(server, "remember", {"title": "Major", "content": "falcon major is statistics", "replaces_earlier": True,
                              "user_asked": True})
    assert "statistics" in brain.read("inbox/major.md")


def test_reference_material_is_not_a_claim_about_the_user(brain):
    server = build_server(brain)
    call(server, "remember", {"title": "Bayes rule", "content": "posterior is prior times likelihood",
                              "memory_type": "reference", "user_asked": True})
    out = call(server, "remember", {"title": "Bayes rule", "content": "normalise by the evidence"})
    assert out.startswith("Saved")


def test_a_stated_claim_wins_over_a_contradicting_inference_in_another_category(brain):
    f = fp(brain, "2026-12-01")
    f.learn("working", "Likes tea", "prefers", user_asked=True)
    assert f.learn("taste", "Dislikes tea", "dislikes").startswith("Not saved")
    assert "Dislikes tea" not in f.summary()


def test_stating_something_supersedes_an_earlier_contradicting_inference_elsewhere(brain):
    f = fp(brain, "2026-12-01")
    f.learn("taste", "Dislikes tea", "dislikes")
    f.learn("working", "Likes tea", "prefers", user_asked=True)
    summary = f.summary()
    assert "Likes tea" in summary and "Dislikes tea" not in summary


# ---------- 7. historical matches ----------
def test_an_explicit_search_finds_the_replaced_text_of_a_note(brain):
    server = build_server(brain)
    call(server, "remember", {"title": "Exam 2", "content": "Exam 2 is Nov 3", "memory_type": "fact"})
    call(server, "remember", {"title": "Exam 2", "content": "Exam 2 is Nov 10", "replaces_earlier": True})
    out = call(server, "search_memory", {"query": "Exam 2 Nov 3"})
    assert "Exam 2 is Nov 3" in out and "replaced" in out
    assert "Exam 2 is Nov 3" not in call(server, "catch_up", {"topic": "Exam 2 Nov 3"})


def test_an_explicit_search_finds_a_superseded_observation(brain):
    f = Fingerprint(brain)
    f.learn("now", "Exam 2 is Nov 3", "fact")
    f.learn("now", "Exam 2 is Nov 10", "fact", replaces="Exam 2 is Nov 3")
    out = call(build_server(brain), "search_memory", {"query": "Exam 2 Nov 3"})
    assert "Exam 2 is Nov 3" in out and "superseded" in out


# ---------- edge cases around the fixes ----------
def test_redact_parts_keeps_clean_fields_and_reports_what_it_removed():
    from thread import secretscan
    parts, removed = secretscan.redact_parts(["Lab setup", f"key {TOKEN} here", "plain"])
    assert parts == ["Lab setup", "key [removed: GitHub token] here", "plain"] and removed == ["GitHub token"]
    parts, removed = secretscan.redact_parts(["password:", f"{PW} for the lab"])
    assert PW not in "".join(parts) and "for the lab" in parts[1] and removed == ["password"]
    assert secretscan.redact_parts(["a", "b"]) == (["a", "b"], [])


def test_a_credential_inside_one_field_is_still_reported_as_removed(brain):
    out = call(build_server(brain), "remember", {"title": "Lab", "content": f"the token {TOKEN} is old"})
    assert "Removed before saving: GitHub token" in out
    assert_no_token(brain.root)


def test_strict_privacy_applies_to_canvas_items(brain):
    brain.set_privacy("strict")
    soon = (date.today() + timedelta(days=3)).isoformat() + "T12:00:00Z"
    items = [{"course_id": 1, "course": "x", "title": "Upload my medical form", "type": "assignment",
              "due": soon, "submitted": False, "url": ""},
             {"course_id": 1, "course": "x", "title": "Problem set 4", "type": "assignment",
              "due": soon, "submitted": False, "url": ""}]
    out = call(build_server(brain, LabelCanvas(items, "Foundations of Logic")), "sync_canvas", {})
    text = everything_on_disk(brain.root)
    assert "problem set 4" in text and "medical" not in text and "Left out 1 item" in out


def test_an_ai_addition_to_a_stated_fact_is_kept_but_marked_unconfirmed(brain):
    server = build_server(brain)
    call(server, "remember", {"title": "Major", "content": "falcon major is physics", "memory_type": "fact",
                              "user_asked": True})
    call(server, "remember", {"title": "Major", "content": "also takes a heron minor", "memory_type": "reference"})
    text = brain.read("inbox/major.md")
    assert "heron minor" in text and "not confirmed by the user" in text
    assert "memory_type: fact" in text   # an inference can't retype what the user said


def test_the_generated_summary_is_history_and_labelled(brain):
    Fingerprint(brain).learn("working", "Plans the egret project in weekly sprints", "pattern")
    hits = [h for h in brain.search("egret sprints") if h["path"] == "fingerprint/how-i-work.md"]
    assert hits and "summary generated earlier" in hits[0]["history"]
    assert not [h for h in brain.search("egret sprints", current=True) if h["path"] == "fingerprint/how-i-work.md"]
    assert [h for h in brain.search("egret sprints", current=True) if h["path"].startswith("fingerprint/")]


def test_a_query_the_current_text_answers_does_not_turn_into_history(brain):
    server = build_server(brain)
    call(server, "remember", {"title": "Exam 2", "content": "Exam 2 is Nov 3", "memory_type": "fact"})
    call(server, "remember", {"title": "Exam 2", "content": "Exam 2 is Nov 10", "replaces_earlier": True})
    hit = brain.search("Exam 2 Nov 10")[0]
    assert "history" not in hit and "Nov 10" in hit["snippet"]


def test_a_refused_upload_leaves_the_backup_exactly_as_it_was(tmp_path, monkeypatch):
    folder = tmp_path / "chats"
    backup = ChatBackup(folder)
    backup.save({"source": "chatgpt", "chat_id": "abcdef12", "messages": [{"id": "m1", "role": "user", "text": "hi"}]},
                now=T0)
    before = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    monkeypatch.setattr(lifecycle, "CHAT_BACKUP_MAX_BYTES", stored_bytes(folder) + 50)
    with pytest.raises(chats_mod.QuotaError):
        backup.save({"source": "claude", "chat_id": "abc123def",
                     "messages": [{"id": "m1", "role": "user", "text": "y" * 500}]}, now=T0 + 1)
    assert {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()} == before


def test_a_migrated_legacy_id_keeps_its_tombstone(tmp_path):
    """A version that already expired under its old id stays gone under the new one."""
    folder = tmp_path / "chats"
    folder.mkdir()
    raw_id = f"m-{TOKEN}"
    old_hash = chats_mod._message_hash("chatgpt", "abcdef12", raw_id, "old words")
    (folder / ".state.json").write_text(json.dumps({"expired": {old_hash: T0 + 300 * DAY}, "excluded": {}, "seen": {}}))
    (folder / "chatgpt-abcdef12.json").write_text(json.dumps({
        "source": "chatgpt", "chat_id": "abcdef12", "first_saved": T0, "updated": T0, "title": "t", "url": "",
        "messages": [{"id": raw_id, "role": "user", "text": "old words", "hash": old_hash, "first_seen": T0},
                     {"id": "m2", "role": "user", "text": "newer", "first_seen": T0 + 5 * DAY}]}))
    backup = ChatBackup(folder)
    backup.save({"source": "chatgpt", "chat_id": "abcdef12",
                 "messages": [{"id": raw_id, "role": "user", "text": "old words"}]}, now=T0 + 11 * DAY)
    texts = [m["text"] for m in json.loads((folder / "chatgpt-abcdef12.json").read_text())["messages"]]
    assert "old words" not in texts
