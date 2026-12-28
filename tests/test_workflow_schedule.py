"""The news step runs on GitHub's late scheduler, not on the owner's PC (2026-12-28: the PC was off at 6:30 AM on four post days in a
row, so no news version was offered in time)."""

import os

import yaml

ROOT = os.path.dirname(os.path.dirname(__file__))


def workflow(name):
    with open(os.path.join(ROOT, ".github", "workflows", name), encoding="utf-8") as f:
        return yaml.safe_load(f)


def crons(wf):
    return [c["cron"] for c in wf[True]["schedule"]]  # YAML reads the key "on" as true


def test_news_step_has_slots_before_and_after_five_am_on_post_days_only():
    slots = [c.split() for c in crons(workflow("news_step.yml"))]
    assert {s[4] for s in slots} == {"1,3,5"}
    hours = [int(s[1]) for s in slots]
    # Before 12:00 UTC a run does nothing, so an on-time scheduler needs a slot after it and a late one needs slots before it.
    assert min(hours) <= 6 and max(hours) >= 12


def test_news_step_starts_the_news_draft_of_the_daily_workflow():
    run = workflow("news_step.yml")["jobs"]["start"]["steps"][0]["run"]
    assert "gh workflow run daily_post.yml" in run and "news_draft=true" in run
    assert "news_draft" in workflow("daily_post.yml")[True]["workflow_dispatch"]["inputs"]


def test_later_scheduled_runs_can_still_post_a_post_held_for_news():
    job = workflow("daily_post.yml")["jobs"]["publish_now"]
    assert "once_a_day" in job["needs"]
    assert "github.event_name == 'schedule'" in job["if"] and "go != 'true'" in job["if"]


def test_noon_wait_matches_the_hour_publishing_stops_waiting_for_news():
    from app.services.news_combine import WAIT_FOR_NEWS_UNTIL

    steps = workflow("daily_post.yml")["jobs"]["once_a_day"]["steps"]
    wait = next(s["run"] for s in steps if "news_pending.json" in s.get("run", ""))
    assert f"{WAIT_FOR_NEWS_UNTIL + 7}:01:00" in wait  # Arizona is UTC-7 all year
