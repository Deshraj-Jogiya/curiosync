"""Stories: one measured test per post, every number from the project's own documents, and an image built from the same numbers."""

import json
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from app.services.post_visual import render_story_chart, story_results_in_post
from app.services.story_bank import add_feedback, load_stories, pick_story, refill, unused, verify_story

DOCS = """# Evaluation
We wrote 120 questions and held back 40. Keywords only answered 63% right; with the reranker it reached 83%, and the final
design reached 92.5% at 0.9 s per answer. We shipped the reranker version."""

STORY = {"id": "a-1", "subject": "Project A", "question": "Can it answer without an LLM?", "test": "40 held-out questions",
         "results": [{"label": "Keywords only", "value": "63%"}, {"label": "With reranker", "value": "83%"},
                     {"label": "Final design", "value": "92.5%"}],
         "decision": "Shipped the reranker version", "chart_title": "Final design answers 92.5% of held-out questions", "detail": ""}

ITEMS = [{"kind": "project", "title": "Project A", "org": "", "dates": "2026", "facts": ["x"], "github_url": "https://github.com/o/a"},
         {"kind": "project", "title": "Project B", "org": "", "dates": "2025", "facts": ["y"], "github_url": "https://github.com/o/b"}]


def test_a_story_with_a_number_not_in_the_documents_is_dropped():
    assert verify_story(STORY, DOCS) == []
    bad = {**STORY, "results": STORY["results"] + [{"label": "Users", "value": "5,000"}]}
    assert any("not in the documents" in p for p in verify_story(bad, DOCS))
    assert "fewer than 3 numeric results" in verify_story({**STORY, "results": STORY["results"][:2]}, DOCS)
    same = {**STORY, "results": [{"label": "A", "value": "63%"}, {"label": "B", "value": "63%"}, {"label": "C", "value": "63%"}]}
    assert any("same number" in p for p in verify_story(same, DOCS))


def test_stories_are_used_once_and_dropped_after_two_rejects():
    b = {**STORY, "id": "b-1", "subject": "Project B"}
    assert pick_story(ITEMS, [], [STORY, b], [])[0]["id"] == "a-1"
    # Project A was posted about most recently, so B's story comes first.
    assert pick_story(ITEMS, [{"subject": "Project A"}], [STORY, b], [])[0]["id"] == "b-1"
    assert pick_story(ITEMS, [{"story_id": "a-1"}, {"story_id": "b-1"}], [STORY, b], []) is None
    assert unused([], [STORY], [{"story_id": "a-1"}, {"story_id": "a-1"}]) == []


def test_chart_shows_only_numbers_the_post_states():
    post = "Keywords alone got 63% right. The final design got 92.5% on 40 held-out questions."
    assert [r["value"] for r in story_results_in_post(STORY, post)] == ["63%", "92.5%"]
    path, alt = render_story_chart(STORY, ITEMS[0], post)
    assert Image.open(path).size == (1080, 1350)
    assert "63%" in alt and "92.5%" in alt and "83%" not in alt
    assert render_story_chart(STORY, ITEMS[0], "Only 63% here.") is None


def test_rates_stored_as_decimals_still_chart_when_the_post_writes_percentages():
    # The IoT draft (2026-10-27) wrote 98.13% for a stored 0.9813, so only the two counts matched and the card showed two
    # bare numbers instead of a chart.
    story = {**STORY, "chart_title": "Detection", "results": [
        {"label": "Readings flagged", "value": "232"}, {"label": "Planted spikes caught", "value": "210"},
        {"label": "Precision", "value": "0.9052"}, {"label": "Recall", "value": "0.9813"}]}
    post = "It flagged 232 readings and caught 210 spikes: 98.13% recall at 90.52% precision."
    assert len(story_results_in_post(story, post)) == 4
    path, alt = render_story_chart(story, ITEMS[0], post)
    assert alt.startswith("Bar chart") and "98.13%" in alt and "232" not in alt


@pytest.mark.asyncio
async def test_refill_reads_project_documents_and_keeps_only_verified_stories(tmp_path):
    path = str(tmp_path / "stories.json")
    reply = json.dumps({"stories": [{k: STORY[k] for k in ("question", "test", "results", "decision", "chart_title")},
                                    {**{k: STORY[k] for k in ("question", "test", "decision", "chart_title")},
                                     "results": [{"label": "Invented", "value": "71%"}, {"label": "Also", "value": "12 ms"},
                                                 {"label": "Third", "value": "63%"}]}]})
    with patch("app.services.story_bank.fetch_docs", AsyncMock(return_value=(DOCS * 5, ["https://github.com/o/a/blob/HEAD/README.md"]))), \
         patch("app.services.llm_service.call_llm_with_fallback", AsyncMock(return_value=reply)),          patch("app.services.story_bank.head_sha", AsyncMock(return_value="sha1")):
        status = await refill(ITEMS, [], settings=None, path=path, meta_path=str(tmp_path / "meta.json"))
    stories = load_stories(path)
    assert [s["subject"] for s in stories] == ["Project A", "Project B"]  # one verified story from each project's documents
    assert stories[0]["sources"] == ["https://github.com/o/a/blob/HEAD/README.md"]
    assert "2 new" in status


def test_feedback_is_kept(tmp_path):
    path = str(tmp_path / "feedback.json")
    add_feedback({"story_id": "a-1", "comment": "too many numbers"}, path)
    assert json.load(open(path, encoding="utf-8"))[0]["comment"] == "too many numbers"


def test_skills_not_featured_lately_come_first_within_a_project():
    old = {**STORY, "id": "a-1", "skills": ["Python", "SQL"]}
    fresh = {**STORY, "id": "a-2", "skills": ["Isolation Forest", "Dagster"],
             "results": [{"label": "x", "value": "45"}, {"label": "y", "value": "18"}, {"label": "z", "value": "43"}]}
    history = [{"story_id": "z-9", "subject": "Project B"}]
    stories = [old, fresh, {**STORY, "id": "z-9", "subject": "Project B", "skills": ["Python", "SQL"]}]
    assert pick_story(ITEMS, history, stories, [])[0]["id"] == "a-2"


def test_when_every_story_is_used_the_oldest_comes_back_after_six_months_as_a_repeat():
    from datetime import date

    history = [{"story_id": "a-1", "subject": "Project A", "date": "2026-01-05"}]
    assert pick_story(ITEMS, history, [STORY], [], today=date(2026, 5, 1)) is None
    story, _ = pick_story(ITEMS, history, [STORY], [], today=date(2026, 8, 1))
    assert story["id"] == "a-1" and story["repeat_of"] == "2026-01-05"


@pytest.mark.asyncio
async def test_a_project_is_read_again_when_its_repository_changes_and_repeated_tests_are_skipped(tmp_path):
    path, meta = str(tmp_path / "stories.json"), str(tmp_path / "meta.json")
    reply = json.dumps({"stories": [{k: STORY[k] for k in ("question", "test", "results", "decision", "chart_title")}]})
    llm = AsyncMock(return_value=reply)
    sha = AsyncMock(return_value="sha1")
    with patch("app.services.story_bank.fetch_docs", AsyncMock(return_value=(DOCS * 5, ["src"]))), \
         patch("app.services.llm_service.call_llm_with_fallback", llm), patch("app.services.story_bank.head_sha", sha):
        await refill(ITEMS[:1], [], settings=None, path=path, meta_path=meta)
        assert llm.await_count == 1
        await refill(ITEMS[:1], [], settings=None, path=path, meta_path=meta)  # same commit: not read again
        assert llm.await_count == 1
        sha.return_value = "sha2"
        status = await refill(ITEMS[:1], [], settings=None, path=path, meta_path=meta)  # new commit: read again
        assert llm.await_count == 2 and "0 new" in status  # the same test is not added twice
    assert len(load_stories(path)) == 1


def test_series_are_checked_against_the_documents():
    from app.services.story_bank import verify_series

    docs = "Accuracy on day 1 was 0.9988, on day 40 0.91 and on day 60 0.83. Latency went from 7.5 s to 0.9 s."
    line = {"type": "line", "points": [{"x": "1", "y": "0.9988"}, {"x": "40", "y": "0.91"}, {"x": "60", "y": "0.83"}]}
    assert verify_series(line, docs) == []
    assert verify_series({**line, "points": line["points"][:2]}, docs)  # too short for a line
    invented = {"type": "line", "points": [{"x": "1", "y": "0.9988"}, {"x": "40", "y": "0.95"}, {"x": "60", "y": "0.83"}]}
    assert "not in the documents" in verify_series(invented, docs)[0]
    assert verify_series({"type": "before_after", "points": [{"label": "Latency", "before": "7.5 s", "after": "0.9 s"}]}, docs) == []
    assert verify_series({"type": "pie", "points": []}, docs)


def test_the_image_follows_the_shape_of_the_data():
    from app.services.post_document import story_image

    item = ITEMS[0]
    with_series = {**STORY, "series": {"type": "scatter", "title": "Accuracy against size", "x_label": "MB", "y_label": "%",
                                       "points": [{"label": "A", "x": "0", "y": "63"}, {"label": "B", "x": "46", "y": "83"},
                                                  {"label": "C", "x": "57", "y": "92.5"}]}}
    assert story_image(with_series, item, "")[2] == "scatter"
    grid = {**STORY, "results": [{"label": "Rule precision", "value": "1.0"}, {"label": "Model precision", "value": "0.9474"},
                                 {"label": "Rule recall", "value": "0.9574"}, {"label": "Model recall", "value": "0.383"}]}
    assert story_image(grid, item, "")[2].startswith("table")
    assert story_image(STORY, item, "Keywords 63% and final 92.5%.")[2].startswith("results chart")


@pytest.mark.asyncio
async def test_reading_a_repo_again_adds_chart_data_to_a_story_already_in_the_bank(tmp_path):
    path, meta = str(tmp_path / "stories.json"), str(tmp_path / "meta.json")
    plain = json.dumps({"stories": [{k: STORY[k] for k in ("question", "test", "results", "decision", "chart_title")}]})
    series = {"type": "before_after", "title": "Answers rose from 63% to 92.5%", "points": [{"label": "Final", "before": "63%", "after": "92.5%"}]}
    richer = json.dumps({"stories": [{**{k: STORY[k] for k in ("question", "test", "results", "decision", "chart_title")},
                                      "series": series, "skills": ["reranker"]}]})
    sha = AsyncMock(return_value="sha1")
    llm = AsyncMock(return_value=plain)
    with patch("app.services.story_bank.fetch_docs", AsyncMock(return_value=(DOCS * 5, ["src"]))), \
         patch("app.services.llm_service.call_llm_with_fallback", llm), patch("app.services.story_bank.head_sha", sha):
        await refill(ITEMS[:1], [], settings=None, path=path, meta_path=meta)
        llm.return_value, sha.return_value = richer, "sha2"
        await refill(ITEMS[:1], [], settings=None, path=path, meta_path=meta)
    stories = load_stories(path)
    assert len(stories) == 1 and stories[0]["id"] == "project-a-1"
    assert stories[0]["series"]["type"] == "before_after" and stories[0]["skills"] == ["reranker"]


def test_story_json_is_read_through_fences_and_surrounding_text():
    from app.services.story_bank import parse_stories

    assert parse_stories('Here you go:\n```json\n{"stories": [{"question": "q"}]}\n```') == [{"question": "q"}]
    assert parse_stories("no json at all") is None
    assert parse_stories('{"stories": [') is None


def test_documents_are_read_in_pieces_that_fit_the_free_tier():
    from app.services.story_bank import doc_chunks

    docs = "# FILE: docs/FINDINGS.md\n" + ("Finding paragraph.\n\n" * 900) + "# FILE: README.md\nShort readme."
    chunks = doc_chunks(docs, size=14000)
    assert all(len(c) <= 14000 for c in chunks) and len(chunks) >= 2
    assert chunks[0].startswith("# FILE: docs/FINDINGS.md") and "Short readme." in chunks[-1]


def test_steps_scored_on_one_measure_become_a_stage_flow_not_a_one_row_table():
    from app.services.post_document import comparison_grid, story_image

    steps = {**STORY, "detail": "The one miss asks for a Thursday booking.", "chart_title": "Accuracy",
             "results": [{"label": "Member identification accuracy", "value": "100%"},
                         {"label": "Message retrieval accuracy", "value": "96%"},
                         {"label": "Answer extraction accuracy", "value": "96%"}]}
    assert comparison_grid(steps["results"]) is None
    path, alt, kind = story_image(steps, ITEMS[0], "")
    assert kind == "stage flow" and "Thursday" in alt


def test_signed_changes_are_not_charted_as_shares():
    # A draft (2026-10-27) drew daily returns of -2.58% and -1.2% as near-empty bars on a 0-100% axis.
    from app.services.post_visual import _rate
    assert _rate("-2.58%") is None and _rate("+5%") is None and _rate("2.58%") == 0.0258


def test_mixed_results_chart_the_shared_measure_as_bars():
    story = {**STORY, "chart_title": "Z", "results": [
        {"label": "2026-06-05 return", "value": "-2.58%"}, {"label": "2026-06-05 Z-score", "value": "3.17"},
        {"label": "2026-05-15 return", "value": "-1.2%"}, {"label": "2026-05-15 Z-score", "value": "2.08"}]}
    post = "On 2026-06-05 the return was -2.58% with a Z-score of 3.17; on 2026-05-15 it was -1.2% with a Z-score of 2.08."
    path, alt = render_story_chart(story, ITEMS[0], post)
    assert "3.17" in alt and "2.08" in alt and "-2.58%" not in alt


def test_a_before_after_series_with_no_change_is_rejected():
    # The 2026-10-28 ASL draft drew "76.2 ms -> 76.2 ms" under "before and after reuse": only one timing run exists.
    from app.services.story_bank import verify_series
    docs = "Decode frames 76.2 ms, hand features 997.0 ms. Latency went from 7.5 s to 0.9 s."
    copied = {"type": "before_after", "points": [{"label": "Decode", "before": "76.2 ms", "after": "76.2 ms"},
                                                 {"label": "Hands", "before": "997.0 ms", "after": "997.0 ms"}]}
    assert "no change was measured" in verify_series(copied, docs)[0]
    assert verify_series({"type": "before_after", "points": [{"label": "Latency", "before": "7.5 s", "after": "0.9 s"}]}, docs) == []


def test_the_renderer_refuses_a_no_change_before_after():
    from app.services.post_charts import _before_after
    story = {"subject": "X", "chart_title": "T", "series": {"type": "before_after", "points": [{"label": "A", "before": "1 ms", "after": "1 ms"}]}}
    assert _before_after(story, {"title": "X"}) is None


def test_owner_guidance_keeps_every_written_comment(tmp_path):
    import json

    from app.services.story_bank import owner_guidance

    lessons = tmp_path / "lessons.json"
    lessons.write_text(json.dumps({"covered_through": "2026-11-02", "writing": ["Open with the setting."]}), encoding="utf-8")
    feedback = [{"date": "2026-10-27", "comment": "old, merged"}] + [{"date": "2026-11-05", "comment": ""}] * 12 + [
        {"date": "2026-11-04", "comment": "New: shorter first line."}]
    got = owner_guidance(str(lessons), feedback)
    assert got[0] == "Open with the setting."
    assert any("New: shorter first line." in g for g in got)
    assert not any("old, merged" in g for g in got)


def test_lessons_file_merges_every_written_comment():
    import json

    from app.services.story_bank import load_feedback

    lessons = json.load(open("data/lessons.json", encoding="utf-8"))
    written = [f for f in load_feedback("data/feedback.json") if f.get("comment", "").strip()]
    assert len(written) >= 7
    assert len(lessons["writing"]) >= 5 and lessons["media"]


def test_rule_failures_do_not_count_as_owner_rejections():
    from datetime import date

    from app.services.story_bank import _rejections, unused

    story = {"id": "s1", "subject": "P"}
    fails = [{"date": "2026-11-01", "story_id": "s1", "comment": "", "rules": ["x"]}] * 3
    assert _rejections("s1", fails) == 0
    assert unused([], [story], fails, date(2026, 11, 3)) == []  # resting the day after a failed draft
    assert unused([], [story], fails, date(2026, 11, 6)) == [story]  # back after the rest
    owner = [{"date": "2026-10-01", "story_id": "s1", "comment": "no"}] * 2
    assert unused([], [story], owner, date(2026, 11, 6)) == []


def test_section_for_finds_the_story_in_the_write_up():
    from app.services.story_bank import section_for, section_with_numbers

    docs = ("# FILE: docs/FINDINGS.md\n## Does reordering from the forecast beat last week's sales?\nA weekly reorder was simulated."
            "\n| 51 | 7038.2 |\n## Another question\nother")
    got = section_for(docs, "Does reordering from the forecast beat reordering from last week’s sales?")
    assert "weekly reorder" in got and "Another" not in got
    assert section_for(docs, "Something unrelated entirely here") == ""
    story = {"results": [{"value": "51"}, {"value": "7038.2"}]}
    assert "weekly reorder" in section_with_numbers(docs, story)


def test_story_text_carries_the_excerpt():
    from app.services.story_bank import story_text

    s = {"question": "q", "test": "t", "results": [], "decision": "d", "excerpt": "A weekly reorder was simulated."}
    assert "weekly reorder" in story_text(s)


def test_pick_story_skips_stories_without_their_own_media():
    """A story whose only image would repeat its numbers is not drafted (owner, 2026-11-21)."""
    from app.services.story_bank import pick_story

    items = [{"title": "P", "notes": ["why"]}]
    stories = [{"id": "p-1", "subject": "P", "results": [{"label": "a", "value": "1"}], "skills": []},
               {"id": "p-2", "subject": "P", "results": [{"label": "b", "value": "2"}], "skills": [], "series": {"type": "line"}}]
    picked = pick_story(items, [], stories, feedback=[], media_ok=lambda s, i: bool(s.get("series")))
    assert picked and picked[0]["id"] == "p-2"
    assert pick_story(items, [], stories[:1], feedback=[], media_ok=lambda s, i: False) is None


def test_same_question_counts_as_told_even_with_other_numbers():
    """A re-read stored the 11/20 tax test again with other numbers (19 flagged vs precision 0.9474); it must not be drafted twice."""
    from app.services.story_bank import unused

    q = "Which detection layer finds the injected anomalies: the model or the tax-rate rule?"
    posted = {"id": "t-1", "subject": "T", "question": q, "results": [{"label": "precision", "value": "0.9474"}]}
    again = {"id": "t-1x", "subject": "T", "question": q, "results": [{"label": "flagged", "value": "19"}]}
    other = {"id": "t-2", "subject": "T", "question": "How many entries must be opened?", "results": [{"label": "n", "value": "1,108"}]}
    left = unused([{"story_id": "t-1"}], [posted, again, other], feedback=[])
    assert [s["id"] for s in left] == ["t-2"]


def test_a_follow_up_run_of_the_same_comparison_counts_as_told():
    from app.services.story_bank import _same_test

    posted = {"question": "Can a model beat last year's value?", "results": [
        {"label": "Linear Regression accuracy", "value": "0.9418"}, {"label": "Random Forest accuracy", "value": "0.9329"},
        {"label": "Last year's value accuracy", "value": "0.947"}]}
    follow_up = {"question": "Does the advantage hold across starting years?", "results": [
        {"label": "Last year’s value mean accuracy", "value": "0.9506"}, {"label": "Linear Regression mean accuracy", "value": "0.9463"},
        {"label": "Random Forest mean accuracy", "value": "0.9421"}, {"label": "3-year average mean accuracy", "value": "0.9417"}]}
    other_data = {"question": "Do the models add anything on the daily balance?", "results": [
        {"label": "Linear Regression accuracy", "value": "0.51"}, {"label": "Random Forest accuracy", "value": "0.49"},
        {"label": "Same day last week accuracy", "value": "0.62"}]}
    assert _same_test(posted, follow_up)
    assert not _same_test(posted, other_data)


def test_a_rested_project_waits_and_an_overdue_one_goes_first():
    from app.services.story_bank import pick_story

    items = [{"title": t, "notes": "why"} for t in ("A", "B", "C")]
    stories = [{"id": f"{t.lower()}-1", "subject": t, "question": f"q {t}", "results": []} for t in ("A", "B", "C")]
    filler = [{"subject": "Z", "story_id": f"z{n}"} for n in range(20)]
    # A was posted 2 posts ago (resting); C last appeared 20 posts ago (overdue); B 10 posts ago.
    history = [{"subject": "C", "story_id": "c-0"}] + filler[:9] + [{"subject": "B", "story_id": "b-0"}] + filler[9:17] + \
        [{"subject": "A", "story_id": "a-0"}, filler[17]]
    with patch("app.services.market_skills.load", return_value={"skills": []}):
        story, item = pick_story(items, history, stories, feedback=[])
    assert item["title"] == "C"


@pytest.mark.asyncio
async def test_a_healthy_bank_still_rereads_a_changed_project_with_almost_no_stories(tmp_path):
    from app.services import story_bank

    path, meta = str(tmp_path / "stories.json"), str(tmp_path / "meta.json")
    filler = [{**STORY, "id": f"b-{n}", "subject": "Project B", "question": f"Question {n}?"}
              for n in range(story_bank.HEALTHY_BANK)]
    thin = {**STORY, "id": "a-1", "subject": "Project A"}
    json.dump([thin, *filler], open(path, "w", encoding="utf-8"))
    json.dump({"Project A": {"sha": "old"}, "Project B": {"sha": "old"}}, open(meta, "w", encoding="utf-8"))
    mine = AsyncMock(return_value=[])
    with patch("app.services.story_bank.head_sha", AsyncMock(return_value="new")), \
         patch("app.services.story_bank.mine_subject", mine), \
         patch("app.services.story_bank.cache_media", AsyncMock(return_value=0)):
        await refill(ITEMS, [], settings=None, path=path, meta_path=meta)
    assert [c.args[0]["title"] for c in mine.call_args_list] == ["Project A"]  # B already has many stories, so it waits


@pytest.mark.asyncio
async def test_a_changed_project_is_read_before_chart_rereads_take_every_slot(tmp_path, monkeypatch):
    from app.services import story_bank

    monkeypatch.setattr(story_bank, "MAX_SUBJECTS_PER_REFILL", 1)
    path, meta = str(tmp_path / "stories.json"), str(tmp_path / "meta.json")
    # Project A has a story with no chart (a re-read candidate) and an unchanged repo; Project B has new commits.
    json.dump([{**STORY, "id": "a-1", "subject": "Project A"}, {**STORY, "id": "b-1", "subject": "Project B", "series": {"type": "bar"}}],
              open(path, "w", encoding="utf-8"))
    json.dump({"Project A": {"sha": "same"}, "Project B": {"sha": "old"}}, open(meta, "w", encoding="utf-8"))
    sha = AsyncMock(side_effect=lambda url: "same" if url.endswith("/a") else "new")
    mine = AsyncMock(return_value=[])
    with patch("app.services.story_bank.head_sha", sha), patch("app.services.story_bank.mine_subject", mine), \
         patch("app.services.story_bank.cache_media", AsyncMock(return_value=0)):
        await refill(ITEMS, [], settings=None, path=path, meta_path=meta, reread_without_charts=True)
    assert [c.args[0]["title"] for c in mine.call_args_list] == ["Project B"]


def test_textbook_stories_are_never_drafted():
    """The Jan 4 draft told that dense_rank keeps ties: a documented fact, not a finding (owner, 2026-12-01)."""
    from app.services.story_bank import pick_story, textbook_reason

    ties = {"id": "l-3", "subject": "P", "question": 'Does "top 5 per industry" return five postings?',
            "test": "Rank postings by salary with dense_rank() and keep ranks 1 to 5.",
            "results": [{"label": "Rows returned", "value": "37"}], "decision": "Kept; a report needing five rows would use row_number().",
            "skills": []}
    trivia = {"id": "m-2", "subject": "P", "question": "What is the distribution of message lengths in the dataset?",
              "results": [{"label": "mean", "value": "61"}], "decision": "Messages are concise.", "skills": []}
    same = {"id": "l-4", "subject": "P", "question": "Do Hadoop MapReduce and Spark agree on the same file?",
            "results": [{"label": "rows", "value": "1000"}], "decision": "All counts match; the two systems agree on the data.",
            "skills": []}
    gain = {"id": "l-1", "subject": "P", "question": "Does partition pruning reduce data read?", "test": "Filter with is null checks.",
            "results": [{"label": "data read", "value": "91% less"}], "decision": "Month stays the partition key.", "skills": []}
    real = {"id": "f-2", "subject": "P", "question": "Which fraud rules can be trusted on their own?",
            "results": [{"label": "velocity precision", "value": "1.0"}], "decision": "Velocity blocks; spikes go to review.",
            "skills": []}
    assert textbook_reason(ties) and textbook_reason(trivia) and textbook_reason(same)
    assert textbook_reason(gain) is None and textbook_reason(real) is None
    assert textbook_reason({**ties, "textbook": False}) is None
    items = [{"title": "P", "notes": ["why"]}]
    assert pick_story(items, [], [ties, trivia, same], feedback=[]) is None
    assert pick_story(items, [], [ties, real], feedback=[])[0]["id"] == "f-2"
