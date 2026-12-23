import pytest

from thread.brain import Brain


@pytest.fixture
def brain(tmp_path):
    b = Brain(tmp_path)
    b.remember("Contingency tables", "joint / marginal", folder="classes/83624 Applied Probability")
    b.remember("Exam 1 weak spots", "see below", folder="classes/83624 Applied Probability",
               related=["Contingency tables"])
    b.remember("Study plan", "start with [[Contingency tables]] then practice")   # plain title link
    return b


def edges(brain):
    return {(e["source"], e["target"]) for e in brain.graph()["edges"]}


def unresolved(brain):
    return [n["id"] for n in brain.graph()["nodes"] if n["unresolved"]]


def test_rename_note_updates_file_title_and_every_link(brain):
    new_id = brain.rename_note("classes/83624-applied-probability/contingency-tables", "Two-way tables")
    assert new_id == "classes/83624-applied-probability/two-way-tables"
    assert "# Two-way tables" in brain.read(new_id + ".md")
    weak = brain.read("classes/83624-applied-probability/exam-1-weak-spots.md")
    assert "[[classes/83624-applied-probability/two-way-tables|Two-way tables]]" in weak
    plan = brain.read("inbox/study-plan.md")
    assert "[[classes/83624-applied-probability/two-way-tables|Two-way tables]]" in plan
    assert unresolved(brain) == []


def test_rename_folder_moves_everything_and_keeps_links(brain):
    new_path = brain.rename_folder("classes/83624-applied-probability", "83-624 Stats")
    assert new_path == "classes/83-624-stats"
    hub = "classes/83-624-stats/83-624-stats"
    assert "# 83-624 Stats" in brain.read(hub + ".md")
    assert ("classes/83-624-stats/exam-1-weak-spots", "classes/83-624-stats/contingency-tables") in edges(brain)
    assert ("classes/83-624-stats/exam-1-weak-spots", hub) in edges(brain)
    assert "|83-624 Stats]]" in brain.read("classes/83-624-stats/exam-1-weak-spots.md")
    assert unresolved(brain) == []


def test_rename_refuses_collisions_and_protected_notes(brain):
    with pytest.raises(FileExistsError):
        brain.rename_note("classes/83624-applied-probability/contingency-tables", "Exam 1 weak spots")
    with pytest.raises(ValueError):
        brain.rename_note("me", "Someone else")
    with pytest.raises(ValueError):
        brain.rename_note("classes/83624-applied-probability/83624-applied-probability", "x")


def test_delete_note_goes_to_trash_and_undo_restores_it(brain):
    note = "classes/83624-applied-probability/contingency-tables"
    result = brain.delete(note)
    assert result["notes"] == 1
    ids = {n["id"] for n in brain.graph()["nodes"] if not n["unresolved"]}
    assert note not in ids                                   # gone from the map
    assert note not in [r["path"] for r in brain.search("contingency")]  # and from search
    brain.restore(result["trash"])
    assert "joint / marginal" in brain.read(note + ".md")
    assert unresolved(brain) == []


def test_delete_folder_and_undo(brain):
    result = brain.delete("classes/83624-applied-probability/")
    assert result["notes"] == 3                               # 2 notes + the folder note
    assert not (brain.root / "classes" / "83624-applied-probability").exists()
    brain.restore(result["trash"])
    assert (brain.root / "classes" / "83624-applied-probability" / "exam-1-weak-spots.md").exists()


def test_delete_refuses_me_hub_notes_and_escapes(brain):
    for target in ["me", "classes/83624-applied-probability/83624-applied-probability", "../../etc"]:
        with pytest.raises(ValueError):
            brain.delete(target)


def test_trash_is_invisible_to_link_backfill(brain):
    brain.delete("classes/83624-applied-probability/contingency-tables")
    assert brain.link_all() == 0
