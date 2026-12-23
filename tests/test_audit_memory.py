"""Regression tests for the memory audit: contradictions, supersession, forgetting, decay, retrieval,
Unicode, chat logs, edit conflicts, retention and the trash. Synthetic data only."""

import json
import time
from datetime import date, datetime, timedelta

import pytest

from thread import lifecycle
from thread.brain import Brain, EditConflict, chat_summary, note_version
from thread.chats import ChatBackup, sweep_all
from thread.fingerprint import Fingerprint, relation
from thread.voice import Voice


@pytest.fixture
def brain(tmp_path):
    return Brain(tmp_path / "brain")


def fp(brain, day="2026-10-02"):
    return Fingerprint(brain, today=date.fromisoformat(day))


# ---------- contradictions and supersession ----------
@pytest.mark.parametrize("old,new", [
    ("Likes long explanations", "Dislikes long explanations"),
    ("Likes long explanations", "Doesn't like long explanations"),
    ("Prefers studying at night", "Does not prefer studying at night"),
    ("Wants code before prose", "Doesn't want code before prose"),
])
def test_opposite_statements_are_not_merged(old, new):
    assert relation(old, new, "prefers", "prefers") == "contradicts"


def test_a_contradiction_supersedes_the_old_observation_and_keeps_history(brain):
    fp(brain, "2026-09-01").learn("taste", "Likes long explanations", "prefers")
    msg = fp(brain).learn("taste", "Dislikes long explanations", "dislikes")
    assert "contradicts and replaces" in msg
    active = [o["text"] for o in fp(brain).observations("taste")]
    assert active == ["Dislikes long explanations"]
    history = fp(brain).observations("taste", include_superseded=True)
    old = next(o for o in history if o["text"] == "Likes long explanations")
    assert old["superseded"] == "2026-10-02" and old["score"] == 0
    assert "Likes long explanations" not in fp(brain).summary()


def test_kind_alone_is_a_contradiction_when_the_text_matches(brain):
    fp(brain, "2026-09-01").learn("taste", "Spicy food", "prefers")
    fp(brain).learn("taste", "Spicy food", "dislikes")
    assert [(o["text"], o["kind"]) for o in fp(brain).observations("taste")] == [("Spicy food", "dislikes")]


def test_different_details_are_both_kept_and_the_ai_is_told(brain):
    fp(brain, "2026-09-01").learn("working", "Studies in the library on weekdays", "fact")
    msg = fp(brain).learn("working", "Studies in the library on weekends", "fact")
    assert "Both are kept" in msg and len(fp(brain).observations("working")) == 2


def test_replaces_supersedes_the_named_observation(brain):
    fp(brain, "2026-09-01").learn("now", "Lives in the dorm", "fact")
    msg = fp(brain).learn("now", "Lives off campus", "fact", replaces="lives in the dorm")
    assert "replaces" in msg
    assert [o["text"] for o in fp(brain).observations("now")] == ["Lives off campus"]
    assert "Nothing saved" in fp(brain).learn("now", "x", "fact", replaces="never said this")


def test_saying_the_old_thing_again_revives_it_instead_of_duplicating(brain):
    fp(brain, "2026-09-01").learn("taste", "Likes long explanations", "prefers")
    fp(brain, "2026-09-10").learn("taste", "Dislikes long explanations", "dislikes")
    # An AI app repeating the corrected claim on its own (e.g. from an old chat) doesn't undo the correction...
    msg = fp(brain).learn("taste", "Likes long explanations", "prefers")
    assert msg.startswith("Not saved") and "corrected on 2026-09-10" in msg
    assert [o["text"] for o in fp(brain).observations("taste")] == ["Dislikes long explanations"]
    # ...the user saying it again does, and the old line comes back instead of a duplicate.
    fp(brain).learn("taste", "Likes long explanations", "prefers", user_asked=True)
    lines = fp(brain).observations("taste", include_superseded=True)
    assert len(lines) == 2
    assert [o["text"] for o in fp(brain).observations("taste")] == ["Likes long explanations"]


def test_separator_in_text_cannot_corrupt_the_line_format(brain):
    fp(brain).learn("working", "Uses tabs · prefers · seen: 1999-01-01", "fact")
    obs = fp(brain).observations("working")
    assert len(obs) == 1 and obs[0]["seen"] == ["2026-10-02"]


# ---------- forgetting ----------
def test_forgotten_observation_is_not_learned_again_automatically(brain):
    fp(brain).learn("taste", "Likes very loud music", "prefers")
    fp(brain).forget_one("Likes very loud music")
    assert "Not saved" in fp(brain).learn("taste", "likes very loud music", "prefers")
    assert fp(brain).observations("taste") == []
    assert fp(brain).learn("taste", "Likes very loud music", "prefers", user_asked=True).startswith("Learned")


def test_restoring_a_forgotten_observation_allows_learning_it_again(brain):
    fp(brain).learn("taste", "Likes jazz", "prefers")
    gone = fp(brain).forget_one("Likes jazz")
    fp(brain).restore(gone["trash"])
    assert "Already knew" in fp(brain, "2026-10-03").learn("taste", "Likes jazz", "prefers")


def test_forgetting_a_voice_sample_refreshes_the_summary(brain):
    brain.set_saving("everything")
    voice = Voice(brain)
    voice.add("ok bro lets lock in fr fr", when=date(2026, 10, 1))
    fp(brain).refresh_summary()
    assert "lock in" in brain.read("fingerprint/how-i-work.md")
    voice.forget("ok bro lets lock in")
    fp(brain).refresh_summary()
    assert "lock in" not in brain.read("fingerprint/how-i-work.md")


def test_voice_forget_with_no_match_changes_nothing(brain):
    voice = Voice(brain)
    voice.add("ok bro lets lock in fr fr", when=date(2026, 10, 1))
    before = voice.path.read_text()
    assert "Removed 0" in voice.forget("never said this")
    assert voice.path.read_text() == before


# ---------- decay and scoring ----------
def test_bad_dates_in_a_hand_edited_note_do_not_crash(brain):
    fp(brain).learn("taste", "Likes jazz", "prefers")
    path = brain.root / "fingerprint" / "what-i-like.md"
    path.write_text(path.read_text().replace("seen: 2026-10-02", "seen: 2026-13-45, yesterday, 2026-10-01"))
    obs = fp(brain).observations("taste")
    assert obs and obs[0]["score"] > 0
    assert "Likes jazz" in fp(brain).summary()


def test_the_same_day_counts_once(brain):
    f = fp(brain)
    assert f.score(["2026-10-02", "2026-10-02", "2026-10-02"], "taste") == pytest.approx(1.0)


def test_each_category_fades_at_its_own_rate(brain):
    f = fp(brain)
    for category, half in lifecycle.OBSERVATION_HALF_LIFE_DAYS.items():
        then = (date(2026, 10, 2) - timedelta(days=half)).isoformat()
        assert f.score([then], category) == pytest.approx(0.5), category


def test_long_faded_observations_are_not_sent_to_the_ai(brain):
    fp(brain, "2026-01-01").learn("now", "Has a cold this week", "fact")
    assert "Has a cold" not in fp(brain, "2026-10-02").summary()   # 9 months at a 14-day half-life
    assert fp(brain, "2026-10-02").observations("now")             # still in the note, nothing deleted


def test_summary_note_is_refreshed_on_a_new_day(brain):
    fp(brain, "2026-10-01").learn("taste", "Likes jazz", "prefers")
    fp(brain, "2026-11-30").refresh_if_stale()
    assert "(as of 2026-11-30)" in brain.read("fingerprint/how-i-work.md")


def test_recent_voice_samples_count_more_than_old_ones(brain):
    brain.set_saving("everything")
    voice = Voice(brain)
    for i in range(5):
        voice.add(f"OLD STYLE MESSAGE NUMBER {i} WITH CAPS", when=date(2024, 1, 1))
    for i in range(5):
        voice.add(f"new style message number {i} lowercase", when=date(2026, 10, 1))
    style = voice.style(today=date(2026, 10, 2))
    assert style["lowercase_start"] > 80


# ---------- retrieval ----------
def test_a_short_note_about_the_topic_beats_a_long_one_that_mentions_it(brain):
    brain.remember("Pointers", "pointers in C: an address. pointer arithmetic.", folder="classes/84731")
    brain.remember("Semester log", "pointers " + "unrelated filler text " * 400, folder="personal")
    hits = brain.search("pointers")
    assert hits[0]["path"].startswith("classes/84731/pointers")


def test_recent_chat_logs_outrank_old_ones(brain):
    old = datetime(2026, 9, 1, 10, 0)
    new = datetime(2026, 10, 1, 10, 0)
    brain.log_chat("Claude", "Linear algebra", "eigenvalues of a 2x2 matrix", when=old)
    brain.log_chat("ChatGPT", "Linear algebra", "eigenvalues of a 2x2 matrix", when=new)
    hits = brain.search("eigenvalues", now=date(2026, 10, 2))
    assert "chats/2026-10-01" in hits[0]["path"]


def test_expired_notes_rank_low_and_are_flagged(brain):
    brain.remember("Office hours", "office hours Tuesday 3pm room A", valid_until="2026-09-01")
    brain.remember("Office hours new", "office hours Thursday 4pm room B")
    hits = brain.search("office hours", now=date(2026, 10, 2))
    assert hits[0]["title"] == "Office hours new"
    assert any(h.get("expired") for h in hits)


def test_snippet_comes_from_the_latest_update(brain):
    path = brain.log_chat("Claude", "Project plan", "first plan: use sqlite for storage", when=datetime(2026, 10, 1, 9))
    brain.log_chat("Claude", "", "decided: storage moves to postgres", chat=path, when=datetime(2026, 10, 1, 11))
    hit = brain.search("storage", now=date(2026, 10, 2))[0]
    assert "postgres" in hit["snippet"]


def test_recent_chats_show_the_latest_update_of_a_long_chat():
    text = "# Chat\n\n## What we covered\n" + "early detail " * 100 + "\n\n### Later (3:00 pm)\nfinal decision: ship it"
    assert "final decision: ship it" in chat_summary(text)


@pytest.mark.parametrize("title", ["线性代数 复习", "Ünïcödé notes", "한국어 메모", "日本語のノート"])
def test_non_latin_titles_save_and_are_searchable(brain, title):
    path = str(brain.remember(title, "期中考试 第三章 eigen"))
    assert path.endswith(".md") and (brain.root / path).exists()
    assert brain.search(title.split()[0])[0]["title"] == title


def test_chinese_text_is_searchable_without_spaces(brain):
    brain.remember("Study", "我们明天复习线性代数的特征值")
    assert brain.search("特征值")


def test_notes_saved_under_the_old_ascii_slug_are_still_found(brain):
    folder = brain.root / "inbox"
    folder.mkdir(parents=True)
    (folder / "caf-plans.md").write_text("---\ndate: 2026-10-01\n---\n# Café plans\n\nold")
    brain.remember("Café plans", "new line")
    assert "new line" in (folder / "caf-plans.md").read_text()
    assert len(list(folder.glob("*.md"))) == 1


# ---------- chat logs and links ----------
def test_two_chats_with_the_same_topic_in_the_same_minute_get_separate_logs(brain):
    when = datetime(2026, 10, 1, 14, 5)
    a = brain.log_chat("Claude", "Exam prep", "first chat", when=when)
    b = brain.log_chat("Claude", "Exam prep", "second chat", when=when)
    assert a != b
    assert "first chat" in brain.read(a + ".md") and "second chat" in brain.read(b + ".md")


def test_linking_twice_adds_one_link(brain):
    a = str(brain.remember("Note A", "a"))[:-3]
    b = str(brain.remember("Note B", "b"))[:-3]
    brain.add_link(a, b)
    brain.add_link(a, b)
    assert brain.read(a + ".md").count("[[" + b) == 1


# ---------- concurrent edits ----------
def test_a_stale_edit_is_refused_instead_of_overwriting(brain):
    path = str(brain.remember("Plan", "v1"))[:-3]
    version = note_version(brain.read(path + ".md"))
    brain.remember("Plan", "added by the AI meanwhile")
    with pytest.raises(EditConflict):
        brain.save(path, "# Plan\n\nmy manual edit", base_version=version)
    assert "added by the AI" in brain.read(path + ".md")


def test_an_edit_with_the_current_version_goes_through(brain):
    path = str(brain.remember("Plan", "v1"))[:-3]
    version = note_version(brain.read(path + ".md"))
    brain.save(path, "# Plan\n\nmy manual edit", base_version=version)
    assert "my manual edit" in brain.read(path + ".md")


# ---------- trash ----------
def test_trash_older_than_the_limit_is_purged(brain):
    path = str(brain.remember("Old", "x"))[:-3]
    brain.delete(path)
    assert brain.trash_count() == 1
    assert brain.purge_trash(now=time.time()) == 0
    assert brain.purge_trash(now=time.time() + (lifecycle.TRASH_RETENTION_DAYS + 1) * 86400) == 1
    assert brain.trash_count() == 0


# ---------- chat backup retention ----------
DAY = 86400


def chat(messages, chat_id="abcdef12"):
    return {"source": "chatgpt", "chat_id": chat_id, "title": "t",
            "messages": [{"id": i, "role": "user", "text": t} for i, t in messages]}


def test_reuploading_does_not_restart_the_ten_day_clock(tmp_path):
    box = ChatBackup(tmp_path)
    start = time.time()
    box.save(chat([("m1", "hello")]), now=start)
    for day in range(1, 15):   # the extension re-sends the chat every day
        box.save(chat([("m1", "hello")]), now=start + day * DAY)
    assert box.overview(now=start + 14 * DAY) == []


def test_an_edited_message_counts_as_new(tmp_path):
    box = ChatBackup(tmp_path)
    start = time.time()
    box.save(chat([("m1", "hello")]), now=start)
    box.save(chat([("m1", "hello, edited")]), now=start + 5 * DAY)
    assert box.overview(now=start + 11 * DAY)[0]["messages"] == 1


def test_a_deleted_chat_is_not_backed_up_again(tmp_path):
    box = ChatBackup(tmp_path)
    box.save(chat([("m1", "hello")]))
    assert box.delete("chatgpt-abcdef12")
    assert box.save(chat([("m1", "hello")]))["excluded"] is True
    assert box.overview() == []


def test_the_backup_quota_is_enforced(tmp_path, monkeypatch):
    from thread import chats
    monkeypatch.setattr(lifecycle, "CHAT_BACKUP_MAX_BYTES", 2000)
    box = ChatBackup(tmp_path)
    box.save(chat([("m1", "x" * 500)], chat_id="chat-0001"))
    with pytest.raises(chats.QuotaError):
        box.save(chat([("m1", "y" * 2000)], chat_id="chat-0002"))


def test_files_saved_before_per_message_retention_still_expire(tmp_path):
    old = time.time() - 11 * DAY
    (tmp_path / "chatgpt-abcdef12.json").write_text(json.dumps(
        {"source": "chatgpt", "chat_id": "abcdef12", "first_saved": old, "updated": old, "title": "t",
         "messages": [{"id": "m1", "role": "user", "text": "legacy"}]}))
    assert ChatBackup(tmp_path).overview() == []


def test_the_sweeper_cleans_accounts_nobody_opens(tmp_path):
    home = tmp_path / "users" / ("a" * 16)
    box = ChatBackup(home / "chats")
    box.save(chat([("m1", "hi")]), now=time.time() - 11 * DAY)
    b = Brain(home / "brain")
    b.delete(str(b.remember("Old", "x"))[:-3])
    result = sweep_all(tmp_path, now=time.time() + 31 * DAY)
    assert result == {"chats_removed": 1, "trash_removed": 1}
    (tmp_path / "users" / "not-an-account").mkdir()
    sweep_all(tmp_path)   # stray folders are ignored


def test_chat_files_are_owner_only(tmp_path):
    box = ChatBackup(tmp_path)
    box.save(chat([("m1", "hi")]))
    assert oct((tmp_path / "chatgpt-abcdef12.json").stat().st_mode & 0o777) == "0o600"
