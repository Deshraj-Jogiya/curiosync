"""A chart has to explain itself: its title states the finding with a number the story holds, and its rows are named in words a
reader knows (owner, 2026-12-22: the media kept "showing something unrelated or not properly understandable")."""

from app.services.post_document import has_own_media
from app.services.story_bank import chart_problems

BASE = {"question": "How many hand shapes do the signs need?", "test": "Clips compared by finger positions.", "decision": "Teach each once.",
        "results": [{"label": "Distinct hand shapes", "value": "18"}, {"label": "Signs", "value": "29"}]}


def groups(*names):
    return {"group": "hand shape", "columns": ["signs using it"], "rows": [{"name": n, "values": {"signs using it": "2"}} for n in names]}


def test_a_topic_title_with_no_finding_is_refused():
    problems = chart_problems({**BASE, "chart_title": "Signs that share each hand shape"})
    assert any("states no finding" in p for p in problems)


def test_a_finding_title_with_the_storys_own_numbers_passes():
    assert chart_problems({**BASE, "chart_title": "29 signs need only 18 hand shapes"}) == []


def test_a_title_number_the_story_does_not_hold_does_not_count():
    assert any("states no finding" in p for p in chart_problems({**BASE, "chart_title": "30 signs need only 12 shapes"}))


def test_the_series_title_is_the_one_checked_because_it_is_the_one_drawn():
    story = {**BASE, "chart_title": "Topic", "series": {"type": "line", "title": "Only 18 shapes for 29 signs", "points": []}}
    assert chart_problems(story) == []


def test_internal_group_names_are_refused():
    story = {**BASE, "chart_title": "29 signs need only 18 hand shapes", "groups": groups("Email shape", "Letter shape")}
    assert any("internal names" in p for p in chart_problems(story))


def test_real_labels_that_end_in_group_or_type_are_kept():
    story = {**BASE, "chart_title": "29 signs need only 18 hand shapes", "groups": groups("Control group", "Blood type", "Placebo")}
    assert chart_problems(story) == []


def test_a_long_title_is_refused():
    title = "Across all of the 29 signs tested in this project only 18 distinct hand shapes appear"
    assert any("words" in p for p in chart_problems({**BASE, "chart_title": title}))


def test_a_story_whose_chart_does_not_explain_itself_is_not_drafted():
    story = {**BASE, "chart_title": "Signs that share each hand shape", "groups": groups("Email shape", "Letter shape", "Machine shape")}
    assert has_own_media(story, {"title": "Extending STEM across ASL"}) is False
