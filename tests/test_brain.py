import pytest

from thread.brain import Brain


@pytest.fixture
def brain(tmp_path):
    return Brain(tmp_path)


def test_new_brain_gets_a_blank_profile_with_no_one_else_s_rules(brain):
    assert "# Who I am" in brain.profile() and "privacy: strict" in brain.profile()
    assert "Save anything important" not in brain.profile()   # no built-in personal rules


def test_remember_then_search(brain):
    brain.remember("84-731 exam", "Midterm 1 is Oct 14 in Room B204", folder="classes/84-731")
    hits = brain.search("when is my 84-731 midterm")
    assert hits[0]["path"] == "classes/84-731/84-731-exam.md"
    assert "Oct 14" in hits[0]["snippet"]


def test_remember_same_title_appends(brain):
    brain.remember("Goals", "Finish a sample project")
    brain.remember("Goals", "Review three sample reports")
    text = brain.read("inbox/goals.md")
    assert "Finish a sample project" in text and "Review three sample reports" in text


def test_folder_cannot_escape_brain(brain, tmp_path):
    path = brain.remember("x", "y", folder="../../etc")
    assert (tmp_path / path).resolve().is_relative_to(tmp_path)


def test_read_rejects_outside_paths(brain):
    with pytest.raises(ValueError):
        brain.read("../../../etc/passwd")


def test_saving_mode_defaults_to_unasked_and_can_be_set(tmp_path):
    import pytest
    brain = Brain(tmp_path)
    assert brain.saving() is None                 # never asked yet
    assert brain.set_saving("Important") == "important" and brain.saving() == "important"
    assert brain.privacy() == "strict"            # the privacy line is untouched
    brain.set_privacy("light")
    assert brain.saving() == "important" and brain.privacy() == "light"
    with pytest.raises(ValueError):
        brain.set_saving("sometimes")


def test_new_chats_get_the_saving_rule_that_matches_the_users_choice(tmp_path):
    from thread.server import build_server
    brain = Brain(tmp_path)
    live = lambda: build_server(brain)._lowlevel_server.instructions
    first = live()
    assert "FIRST, before anything else" in first and "Save as you go" in first   # ask once, save everything meanwhile
    brain.set_saving("everything")
    assert "FIRST, before anything else" not in live() and "Save as you go" in live()
    brain.set_saving("ask")
    assert "Save only when the user asks" in live() and "Save as you go" not in live()


def test_a_class_never_splits_into_two_folders_whichever_name_comes_first(tmp_path):
    brain = Brain(tmp_path)
    brain.remember("Office hours", "Thu 3pm", folder="classes/83-624")   # short name first
    brain.write("Upcoming deadlines", "- HW 7", folder="classes/83-624 Applied Probability")   # full Canvas name later
    classes = sorted(p.name for p in (tmp_path / "classes").iterdir() if p.is_dir())
    assert classes == ["83-624"]
    brain2 = Brain(tmp_path / "b2")
    brain2.write("Upcoming deadlines", "- Exam 2", folder="classes/82516 Matrix Methods")
    brain2.remember("Exam 2 plan", "ch 3-4", folder="classes/82-516")
    assert sorted(p.name for p in (tmp_path / "b2" / "classes").iterdir() if p.is_dir()) == ["82516-matrix-methods"]
    assert brain2.class_slug("82-516 Matrix Methods") == "82516-matrix-methods"
