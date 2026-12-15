"""News opens the Monday/Wednesday/Friday posts (owner, 2026-12-14): Monday takes Saturday-to-Monday news, Wednesday Tuesday and
Wednesday, Friday Thursday and Friday; same-day news first; a story must name one of his skills."""

from datetime import date

import pytest

from app.services import news_combine as nc

DATA = {"skills": [{"term": t, "share": 30, "evidence": "work"} for t in ("Python", "Snowflake", "dbt", "SQL", "Excel")]}


def news(title, day, source="InfoQ", summary="", score=0.9):
    return {"title": title, "summary": summary, "source_name": source, "published_at": f"{day}T18:00:00+00:00",
            "relevance_score": score, "url": "https://example.com/a"}


def test_each_post_day_takes_news_from_the_days_since_the_last_post_day():
    assert nc.news_window(date(2026, 12, 14)) == (date(2026, 12, 12), date(2026, 12, 14))  # Monday: Sat-Mon
    assert nc.news_window(date(2026, 12, 16)) == (date(2026, 12, 15), date(2026, 12, 16))  # Wednesday: Tue-Wed
    assert nc.news_window(date(2026, 12, 18)) == (date(2026, 12, 17), date(2026, 12, 18))  # Friday: Thu-Fri


def test_same_day_news_wins_over_an_earlier_day_that_names_more_skills():
    items = [news("Snowflake and dbt ship a joint Python SDK", "2026-12-12"), news("Snowflake cuts warehouse prices", "2026-12-14")]
    pick = nc.pick_news(items, date(2026, 12, 14), None, data=DATA)
    assert pick["title"] == "Snowflake cuts warehouse prices"
    assert pick["day"] == "2026-12-14"


def test_earlier_days_in_the_window_are_used_when_the_post_day_has_nothing():
    items = [news("A phone launch", "2026-12-14"), news("dbt adds unit tests", "2026-12-13"),
             news("Python 4 plans", "2026-12-10")]  # Dec 10 is outside Monday's window
    assert nc.pick_news(items, date(2026, 12, 14), None, data=DATA)["title"] == "dbt adds unit tests"


def test_a_story_that_names_only_a_general_skill_or_nothing_is_not_used():
    items = [news("New Excel shortcuts", "2026-12-14"), news("A phone launch", "2026-12-14")]
    assert nc.pick_news(items, date(2026, 12, 14), None, data=DATA) is None


def test_the_story_sharing_the_post_projects_skills_comes_first_on_the_same_day():
    items = [news("Python tooling survey", "2026-12-14", score=1.0), news("dbt and SQL testing", "2026-12-14", score=0.8)]
    assert nc.pick_news(items, date(2026, 12, 14), None, {"dbt"}, data=DATA)["title"] == "dbt and SQL testing"


POST = ("On simulated ledger data, opening entries by risk found 90% of the errors after 43 entries instead of 1,108.\n\n"
        "Which order do you review alerts in when the rules and the model disagree?")
NEWS = {"title": "Snowflake adds anomaly detection to SQL", "summary": "The feature flags outliers in tables.",
        "source_name": "InfoQ", "day": "2026-12-14", "skills": ["Snowflake", "SQL"]}


def test_a_clean_news_version_passes():
    text = ("InfoQ reports that Snowflake added anomaly detection to SQL, flagging outliers in tables.\n\n"
            "My own project asks the same question on a ledger. " + POST)
    assert nc.combined_problems(text, POST, NEWS) == []


def test_a_news_version_that_invents_a_number_or_drops_a_result_or_the_source_fails():
    text = ("Snowflake added anomaly detection used by 4,000 firms.\n\n"
            "On ledger data, opening entries by risk found 90% of the errors after 43 entries.\n\nWhich order do you review alerts in?")
    problems = " | ".join(nc.combined_problems(text, POST, NEWS))
    assert "4000" in problems.replace(",", "")
    assert "1108" in problems.replace(",", "")  # in the headline
    assert "simulated" in problems
    assert "InfoQ" in problems


def test_the_approved_post_waits_for_the_news_version_only_until_noon(tmp_path):
    path = str(tmp_path / "news_pending.json")
    nc.save_pending({"date": "2026-12-14", "replaces": "q1"}, path)
    assert nc.waiting_for_news(date(2026, 12, 14), 9, path)
    assert not nc.waiting_for_news(date(2026, 12, 14), 12, path)
    assert not nc.waiting_for_news(date(2026, 12, 16), 9, path)
    nc.save_pending(None, path)
    assert not nc.waiting_for_news(date(2026, 12, 14), 9, path)


def test_an_approved_news_version_replaces_the_queued_text_and_keeps_its_media(tmp_path):
    import json

    from app.services.approved_queue import load_queue, replace_text

    path = str(tmp_path / "queue.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump([{"id": "q1", "text": "old", "image": "assets/approved/q1.png", "post_day": "2026-12-14"}], f)
    assert replace_text("q1", "new", {"story_id": "s"}, {"title": "t"}, path)
    item = load_queue(path)[0]
    assert (item["text"], item["image"], item["news"]["title"]) == ("new", "assets/approved/q1.png", "t")


@pytest.mark.asyncio
async def test_publishing_waits_while_todays_news_version_waits_for_approval(monkeypatch, tmp_path):
    import github_cron

    monkeypatch.setattr(nc, "PENDING_PATH", str(tmp_path / "news_pending.json"))
    monkeypatch.setattr("app.utils.timezone.today_phoenix", lambda: date(2026, 12, 14))
    monkeypatch.setattr("app.services.post_plan.load_history", lambda: [])
    nc.save_pending({"date": "2026-12-14", "replaces": "q1"})
    out = await github_cron.publish_due("token", "sub", None)
    assert out.startswith("today's news version waits for approval")


def test_loose_words_in_news_do_not_count_as_skills():
    """2026-12-14 live run: "prompt hopes" read as LLM, "chip pipeline" as ETL, Elastic's "SPARK program" as Spark."""
    data = {"skills": [{"term": t, "share": 30, "evidence": "work"} for t in ("LLM", "ETL", "Spark", "Python")]}
    assert nc.skills_named("Oil falls as events prompt hopes of a deal", data) == []
    assert nc.skills_named("He built an illicit chip pipeline", data) == []
    assert nc.skills_named("Elastic's SPARK program for partners", data) == []
    assert nc.skills_named("Gemini Spark gets a makeover", data) == ["LLM"]
    assert nc.skills_named("OpenAI ships GPT-6.3; Apache Spark 5 adds a Python API", data) == ["LLM", "Spark", "Python"]


@pytest.mark.asyncio
async def test_a_news_preview_shows_the_version_but_changes_no_queue_or_pending(monkeypatch, tmp_path):
    import github_cron

    monkeypatch.setattr(nc, "PENDING_PATH", str(tmp_path / "news_pending.json"))
    monkeypatch.setattr("app.utils.timezone.today_phoenix", lambda: date(2026, 12, 14))
    monkeypatch.setattr("app.services.post_plan.load_history", lambda: [{"date": "2026-12-14"}])
    item = {"id": "q2", "text": POST, "post_day": "2026-12-16", "history_entry": {}}
    monkeypatch.setattr("app.services.approved_queue.unposted", lambda h: [item])
    monkeypatch.setattr("app.services.approved_queue.image_copy", lambda i: None)
    monkeypatch.setattr("app.services.market_skills.load", lambda path=None: DATA)

    async def fake_fetch(settings, since=None, limit=None):
        return [news("Snowflake adds anomaly detection to SQL", "2026-12-14", summary="The feature flags outliers in tables.")]

    async def fake_combine(post, n, settings):
        return "InfoQ: Snowflake added anomaly detection.\n\n" + post, []

    monkeypatch.setattr("app.services.news_service.fetch_news", fake_fetch)
    monkeypatch.setattr(nc, "combine", fake_combine)

    async def fake_select(candidates, post, day, settings):
        return candidates[0] if candidates else None

    monkeypatch.setattr(nc, "select_news", fake_select)

    async def fake_results(text, post, settings):
        return []

    monkeypatch.setattr(nc, "card_results", fake_results)
    written = []
    monkeypatch.setattr(github_cron, "_write_pending", lambda result, preview=False: written.append(preview))
    out = await github_cron.run_news_draft(None, preview=True)
    assert out["news"].startswith("preview: InfoQ")
    assert written == [True]
    assert nc.load_pending() == {}


@pytest.mark.asyncio
async def test_the_model_can_turn_down_every_story_and_its_number_is_bounded(monkeypatch):
    from app.services import llm_service

    answers = iter(["0", "2", "9"])

    async def fake_llm(**kwargs):
        return next(answers)

    monkeypatch.setattr(llm_service, "call_llm_with_fallback", fake_llm)
    cands = [{"title": "a", "day": "2026-12-14"}, {"title": "b", "day": "2026-12-14"}]
    assert await nc.select_news(cands, POST, date(2026, 12, 14), None) is None
    assert (await nc.select_news(cands, POST, date(2026, 12, 14), None))["title"] == "b"
    assert await nc.select_news(cands, POST, date(2026, 12, 14), None) is None


def test_the_news_card_draws_the_story_and_results():
    from PIL import Image

    path = nc.render_news_card({"title": "Snowflake adds anomaly detection to SQL", "source_name": "InfoQ", "day": "2026-12-14"},
                               "Ledger review", [{"number": "90%", "label": "of errors found after 43 entries"}], simulated=True)
    assert path and Image.open(path).size == (1080, 1350)


@pytest.mark.asyncio
async def test_card_results_keep_only_numbers_from_the_approved_post(monkeypatch):
    from app.services import llm_service

    async def fake_llm(**kwargs):
        return '{"results": [{"number": "90%", "label": "of errors found"}, {"number": "4,000", "label": "firms use it"}]}'

    monkeypatch.setattr(llm_service, "call_llm_with_fallback", fake_llm)
    assert await nc.card_results("post", POST, None) == [{"number": "90%", "label": "of errors found"}]


def test_an_approved_news_card_replaces_the_queued_image(tmp_path):
    import json

    from app.services.approved_queue import load_queue, replace_text

    path = str(tmp_path / "queue.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump([{"id": "q1", "text": "old", "image": "assets/approved/q1.png", "alt_text": "old alt"}], f)
    replace_text("q1", "new", path=path, image="assets/approved/q1-news.png", alt_text="news alt")
    item = load_queue(path)[0]
    assert (item["image"], item["alt_text"]) == ("assets/approved/q1-news.png", "news alt")


def test_the_news_band_sits_over_the_projects_own_chart(tmp_path):
    from PIL import Image

    chart = str(tmp_path / "chart.png")
    Image.new("RGB", (1080, 1350), (17, 19, 21)).save(chart)
    path = nc.render_news_over_chart({"title": "Snowflake adds anomaly detection to SQL", "source_name": "InfoQ", "day": "2026-12-14"},
                                     chart, [{"number": "90%", "label": "of errors found after 43 entries"}])
    assert path and Image.open(path).size == (1080, 1350)
    assert nc.render_news_over_chart({"title": "x"}, str(tmp_path / "missing.png"), []) is None
