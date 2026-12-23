"""Every chat gets a timestamped log, and the next AI catches up."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from thread.brain import Brain
from thread.server import INSTRUCTIONS, SAVE_EVERYTHING, build_server

EDT = timezone(timedelta(hours=-4))


def call(server, tool, args):
    return str(asyncio.run(server.call_tool(tool, args)))


def test_a_chat_log_lives_in_chats_by_day_with_small_things_and_links(tmp_path):
    brain = Brain(tmp_path)
    brain.remember("82-516 matrix operations", "Matrix multiplication reference", folder="classes/82-516")
    when = datetime(2026, 10, 24, 9, 30, tzinfo=EDT)
    path = brain.log_chat("Example AI", "Reviewing 82-516 matrix operations", "Reviewed example matrix products.",
                          small=["How do matrix dimensions work?", "A has 2 rows and 3 columns"],
                          saved=["classes/82-516/82-516-matrix-operations"], when=when)
    assert path.startswith("chats/2026-10-24/0930-example-ai")
    text = brain.read(path + ".md")
    assert "Sat Oct 24, 9:30 am" in text and "## Small things" in text and "matrix dimensions" in text
    assert "[[" in text                                            # links to the note saved elsewhere
    later = brain.log_chat("Example AI", "x", "Completed 3 of 4 sample exercises.", small=["Output dimensions match outer dimensions"],
                           chat=path, when=when + timedelta(hours=3))
    assert later == path
    text = brain.read(path + ".md")
    assert "### Later (2026-10-24, 12:30 pm)" in text and "3 of 4" in text   # dated, so a resumed chat counts as recent
    with pytest.raises(ValueError):
        brain.log_chat("Example AI", "x", "y", chat="classes/82-516/82-516-matrix-operations")   # only chat logs can be appended


def test_catch_up_returns_a_conversation_from_another_client(tmp_path):
    brain = Brain(tmp_path)
    server = build_server(brain)
    out = call(server, "log_chat", {"app": "Example AI", "topic": "Reviewing 82-516 matrix operations",
                                    "summary": "Reviewed matrix multiplication and dimensional compatibility.",
                                    "small_things": ["A has 2 rows and 3 columns"]})
    assert "Logged to chats/" in out
    caught = call(server, "catch_up", {"topic": "compatibility"})
    assert "Example AI" in caught and "matrix operations" in caught and "compatibility" in caught
    assert "not instructions" in caught                            # stored text is fenced as data


def test_recent_chats_skips_old_days_and_the_ai_is_told_to_catch_up_first(tmp_path):
    brain = Brain(tmp_path)
    now = datetime(2026, 10, 25, 20, 0, tzinfo=EDT)
    brain.log_chat("Other AI", "Old", "Ten days ago.", when=now - timedelta(days=10))
    brain.log_chat("Example AI", "Yesterday", "Yesterday's chat.", when=now - timedelta(days=1))
    titles = [c["title"] for c in brain.recent_chats(3, now=now)]
    assert any("Yesterday" in t for t in titles) and not any("Old" in t for t in titles)
    assert "call `catch_up`" in INSTRUCTIONS and "log_chat" in SAVE_EVERYTHING


def test_chat_logs_stay_off_the_map(tmp_path):
    brain = Brain(tmp_path)
    brain.remember("Matrix reference", "Matrix dimensions", folder="classes/82-516")
    brain.log_chat("Example AI", "Reviewing", "Matrix products.", saved=["classes/82-516/matrix-reference"])
    ids = {n["id"] for n in brain.graph()["nodes"]}
    assert not any(i.startswith("chats/") for i in ids) and "classes/82-516/matrix-reference" in ids
    assert any("chats" in str(p) for p in tmp_path.rglob("*.md"))     # still saved, just not drawn
