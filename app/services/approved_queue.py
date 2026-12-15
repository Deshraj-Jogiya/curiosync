"""Posts the owner has approved, waiting for their post day.

data/approved_queue.json holds them in posting order: posts approved in chat, and drafts approved in GitHub (the approve job adds them).
On each Mon/Wed/Fri the first one not yet in the published-post history goes out word for word, with no model call, so a Gemini outage or
quota limit cannot change or block it. A queued post counts as published once a history entry carries its id.
"""

import json
import os
import shutil
import tempfile

QUEUE_PATH = os.path.join("data", "approved_queue.json")


def load_queue(path: str | None = None) -> list[dict]:
    try:
        with open(path or QUEUE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def next_approved(history: list[dict], path: str | None = None) -> dict | None:
    waiting = unposted(history, path)
    return waiting[0] if waiting else None


def image_copy(item: dict) -> str | None:
    """A temporary copy of the queued image, since the draft step deletes the image it hands to the publish job."""
    src = item.get("image")
    if not src or not os.path.exists(src):
        return None
    fd, dst = tempfile.mkstemp(suffix=os.path.splitext(src)[1] or ".png")
    os.close(fd)
    shutil.copy(src, dst)
    return dst


RUN_LOG = "run_log.md"


def drafted_on(day, log_path: str | None = None) -> bool:
    """Whether a draft was already offered for approval on this Phoenix day. The run log stamps rows in UTC; Phoenix is UTC-7 all
    year. A new draft is offered once a day, however many approved posts are queued (the owner reviews one a day)."""
    from datetime import datetime, timedelta

    try:
        with open(log_path or RUN_LOG, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return False
    for line in lines:
        if "**DRAFTED**" not in line:
            continue
        try:
            stamp = datetime.strptime(line.split("|")[1].strip(), "%Y-%m-%d %H:%M:%S")
        except (IndexError, ValueError):
            continue
        if (stamp - timedelta(hours=7)).date() == day:
            return True
    return False


def unposted(history: list[dict], path: str | None = None) -> list[dict]:
    posted_ids = {h.get("approved_id") for h in history}
    posted_texts = {h.get("text", "").strip() for h in history}
    return [i for i in load_queue(path) if i["id"] not in posted_ids and i["text"].strip() not in posted_texts]


def replace_text(item_id: str, text: str, history_entry: dict | None = None, news: dict | None = None,
                 path: str | None = None, image: str | None = None, alt_text: str | None = None,
                 document: str | None = None) -> bool:
    """Swap an approved post's text (and image, when the news version has its own card) for its approved news version."""
    queue = load_queue(path)
    for item in queue:
        if item["id"] == item_id:
            item["text"] = text
            if history_entry:
                item["history_entry"] = history_entry
            if news:
                item["news"] = news
            if image:
                item["image"] = image
                item["alt_text"] = alt_text or item.get("alt_text")
            if document:
                item["document"] = document
            break
    else:
        return False
    with open(path or QUEUE_PATH, "w", encoding="utf-8") as f:
        json.dump(queue, f, indent=2, ensure_ascii=False)
    return True


def add_to_queue(item: dict, path: str | None = None) -> None:
    queue = load_queue(path)
    queue.append(item)
    with open(path or QUEUE_PATH, "w", encoding="utf-8") as f:
        json.dump(queue, f, indent=2, ensure_ascii=False)


def open_post_days(today, history: list[dict], horizon: int = 400) -> list:
    """Post days from today on, leaving out today if something was already posted today."""
    from datetime import timedelta

    from app.services.summarizer_service import post_format_for

    posted_today = any(h.get("date") == str(today) for h in history)
    days = [today + timedelta(days=i) for i in range(horizon)]
    return [d for d in days if post_format_for(d) and not (d == today and posted_today)]


def slot_for_next_draft(today, history: list[dict], path: str | None = None):
    """The post day a new draft would fill: the first open post day after the ones already taken by approved posts."""
    return open_post_days(today, history)[len(unposted(history, path))]


def reserved_story_ids(history: list[dict], path: str | None = None) -> set[str]:
    """Stories an upcoming post already uses: each queued post's own story and the stories its document borrows pages from. A
    document may not borrow these, so the same chart never shows up in two posts a few weeks apart (2026-11-24: one observability
    chart sat in three queued documents)."""
    ids: set[str] = set()
    for e in unposted(history, path):
        sid = (e.get("history_entry") or {}).get("story_id")
        if sid:
            ids.add(sid)
        ids.update(e.get("document_story_ids") or [])
    return ids
