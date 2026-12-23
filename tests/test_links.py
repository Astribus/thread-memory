import pytest

from thread.brain import Brain


@pytest.fixture
def brain(tmp_path):
    return Brain(tmp_path)


def edges(brain):
    return {(e["source"], e["target"]) for e in brain.graph()["edges"]}


def test_every_note_connects_up_to_me_through_folder_hubs(brain):
    brain.remember("Exam 1 weak spots", "contingency tables", folder="classes/83624 Applied Probability")
    hub = "classes/83624-applied-probability/83624-applied-probability"
    assert edges(brain) == {
        ("classes/83624-applied-probability/exam-1-weak-spots", hub),
        (hub, "classes/classes"),
        ("classes/classes", "me"),
    }
    assert "# 83624 Applied Probability" in brain.read(hub + ".md")


def test_related_links_resolve_by_title_and_unknowns_stay_faded(brain):
    brain.remember("Contingency tables", "joint / marginal / conditional", folder="classes/83624")
    path = brain.remember("Exam 1 weak spots", "got these wrong", folder="classes/83624",
                          related=["Contingency tables", "Statistic vs parameter"])
    assert ("classes/83624/exam-1-weak-spots", "classes/83624/contingency-tables") in edges(brain)
    # A related name that matches no note isn't written: links only point at notes that exist.
    assert "Statistic vs parameter" not in (brain.root / path).read_text()
    # A link the user types by hand to a note that doesn't exist yet still shows, faded.
    brain.save(path.with_suffix("").as_posix(), (brain.root / path).read_text() + "\nSee [[Statistic vs parameter]]\n")
    faded = [n for n in brain.graph()["nodes"] if n["unresolved"]]
    assert [n["id"] for n in faded] == ["Statistic vs parameter"]


def test_degree_counts_both_directions_once_per_pair(brain):
    brain.remember("A", "x", related=["B"])
    brain.remember("B", "y", related=["A"])
    brain.remember("A", "again", related=["B"])  # repeat link, still one edge each way
    degree = {n["id"]: n["degree"] for n in brain.graph()["nodes"]}
    assert degree["inbox/a"] == 3  # -> B, <- B, -> inbox hub


def test_link_all_backfills_old_notes_and_is_idempotent(brain, tmp_path):
    old = tmp_path / "classes" / "81403-concepts" / "quiz-notes.md"
    old.parent.mkdir(parents=True)
    old.write_text("# Quiz notes\n\nno links yet\n")
    assert brain.link_all() == 1
    assert brain.link_all() == 0
    assert ("classes/81403-concepts/quiz-notes", "classes/81403-concepts/81403-concepts") in edges(brain)


def test_add_link_between_existing_notes(brain):
    brain.remember("Goals", "ship Thread")
    brain.remember("Thread V1", "MCP server", folder="projects")
    brain.add_link("Goals", "Thread V1")
    assert ("inbox/goals", "projects/thread-v1") in edges(brain)


def test_course_number_reuses_existing_class_folder(brain):
    brain.write("Upcoming deadlines", "quiz", folder="classes/82516 Matrix Methods")
    path = brain.remember("Exam 2", "Oct 28", folder="classes/82-516")
    assert str(path) == "classes/82516-matrix-methods/exam-2.md"
    assert not (brain.root / "classes" / "82-516").exists()
