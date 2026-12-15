"""News for the Monday, Wednesday and Friday posts (owner, 2026-12-14).

The posts stay at three a week, but each one opens with a news story from its own window and ties it to the approved project post:
Monday's post takes news from Saturday, Sunday or Monday, Wednesday's from Tuesday or Wednesday, Friday's from Thursday or Friday.
News from the post day itself comes first; earlier days in the window are used only when the post day has no story that names one of
his skills. Without a matching story the approved post goes out as it is.

The daily posts from June to October 2026 were news posts and drew about twice the impressions per post of the project-only posts
that replaced them; the project posts carry the proof of skill, so the two are combined instead of choosing one.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta

from app.services import market_skills
from app.services.post_rules import MAX_CHARS, numbers_in, repetition_problems, unsupported_numbers, unsupported_tools
from app.utils.timezone import PHOENIX_TZ

PENDING_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data", "news_pending.json")
# The plain approved post waits this long (Arizona hour) for the owner to approve the news version, then goes out as it is.
WAIT_FOR_NEWS_UNTIL = 12
MAX_TRIES = 3
# Skills too general to tie a news story to a post on their own.
WEAK_TERMS = {"Excel", "Agile", "Git", "R", "Statistics", "Java", "C++", "Oracle", "Scala"}


def news_window(day: date) -> tuple[date, date]:
    """The days whose news a post on `day` may use: from the day after the previous post day up to `day` itself."""
    from app.services.summarizer_service import post_format_for

    start = day
    while True:
        prev = start - timedelta(days=1)
        if post_format_for(prev) or (day - prev).days > 6:
            return start, day
        start = prev


def published_day(item: dict) -> date | None:
    raw = item.get("published_at")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        from datetime import timezone

        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(PHOENIX_TZ).date()


# market_skills' aliases are built for project write-ups ("pipeline" for ETL, "prompt" for LLM) and match far too much in news: on
# 2026-12-14 they tied an oil-price story to LLM ("prompt hopes") and a chip-smuggling story to ETL ("chip pipeline"). In news a skill
# counts only by its own name, written as the skill is written (so Elastic's "SPARK program" is not Spark), or by these exact names.
NEWS_ALIASES = {
    "LLM": ["LLMs", "large language model", "large language models", "GPT", "Claude", "Gemini", "Llama"],
    "ETL": ["ELT", "data pipeline", "data pipelines"],
    "Machine Learning": ["machine learning", "ML model", "ML models"],
    "RAG": ["retrieval-augmented generation", "retrieval augmented generation"],
    "AWS": ["Amazon Web Services"],
    "Spark": ["Apache Spark", "PySpark", "Spark SQL", "Spark jobs", "Spark job", "Spark cluster", "Spark clusters"],
    "Data visualization": ["data visualization"],
    "Data modeling": ["data modeling", "data model"],
    "NLP": ["natural language processing"],
    "A/B testing": ["A/B test", "A/B tests"],
    "CI/CD": ["CI/CD pipeline"],
}


def _named(name: str, text: str) -> bool:
    # A version after a hyphen still names the skill ("GPT-6.3"); another word after one does not ("Spark-like").
    flags = re.IGNORECASE if " " in name or name.islower() else 0
    return re.search(r"(?<![\w/-])" + re.escape(name) + r"(?![\w/]|-(?!\d))", text, flags) is not None


# Names other products share (Google's "Gemini Spark", 2026-12-14): these count only through their NEWS_ALIASES.
ALIAS_ONLY = {"Spark"}


def skills_named(text: str, data: dict | None = None) -> list[str]:
    """The demanded skills a news story names by their own names (no loose aliases)."""
    return [s["term"] for s in market_skills.demanded(data)
            if any(_named(n, text) for n in ([] if s["term"] in ALIAS_ONLY else [s["term"]]) + NEWS_ALIASES.get(s["term"], []))]


def pick_news(items: list[dict], day: date, profile_terms: set[str] | None = None, story_terms: set[str] | frozenset = frozenset(),
              data: dict | None = None) -> dict | None:
    """The story to open the post with: one from the post's window that names at least one of his skills (not only a general one).
    Same-day news first; then the story sharing the most skills with the post's own project, then with his profile."""
    start, end = news_window(day)
    best, best_key = None, None
    for item in items:
        d = published_day(item)
        if d is None or not start <= d <= end:
            continue
        terms = set(skills_named(f"{item.get('title', '')} {item.get('summary', '')}", data))
        if profile_terms:
            terms &= profile_terms
        if not terms - WEAK_TERMS:
            continue
        in_title = set(skills_named(item.get("title", ""), data)) & terms
        key = ((end - d).days, -len(terms & set(story_terms)), -len(in_title), -len(terms), -item.get("relevance_score", 0.8))
        if best_key is None or key < best_key:
            best, best_key = {**item, "skills": sorted(terms), "day": str(d)}, key
    return best


COMBINE_PROMPT = """Below are an APPROVED POST, which the owner already approved for LinkedIn today, and a NEWS story from {source}
({day}). Turn them into one post that opens with the news.

1. First paragraph, two or three sentences: what happened, naming {source}. Use only facts in NEWS. No opinion about the company,
   no number or claim NEWS does not state.
2. Then one sentence that links the news to the work in the approved post through what they share ({skills}). Say plainly that the
   work is the owner's own project; never suggest the news is about it.
3. Then the approved post, keeping every number, result, the word "simulated" if it is there, and its closing question. You may cut
   or shorten its first line so the opening is not said twice, and drop a sentence to keep the length.
Write in the first person, plain words, no new hashtags (keep the approved post's own), at most {max_chars} characters. Return only
the post.
{problems}
APPROVED POST:
{post}

NEWS:
{title}
{summary}
"""


def combined_problems(text: str, post: str, news: dict) -> list[str]:
    """What stops a news version: a number or tool that neither the approved post nor the news gives, a lost result or disclosure,
    the source not named, or a post too long."""
    allowed = f"{post}\n{news.get('title', '')}\n{news.get('summary', '')}"
    problems = [f"number '{n}' is in neither the approved post nor the news" for n in unsupported_numbers(text, allowed)]
    problems += [f"names '{t}', which neither the approved post nor the news mentions" for t in unsupported_tools(text, allowed)]
    kept = numbers_in(text)
    lost = sorted(n for n in numbers_in(post) if n not in kept and len(re.sub(r"\D", "", n)) > 1)
    if lost:
        problems.append(f"drops the approved post's result(s) {', '.join(lost)}")
    if re.search(r"\bsimulated\b", post, re.I) and not re.search(r"\bsimulated\b", text, re.I):
        problems.append("drops that the data was simulated")
    if news.get("source_name") and news["source_name"].lower() not in text.lower():
        problems.append(f"does not name the source, {news['source_name']}")
    if not text.rstrip().splitlines()[-1].rstrip().endswith("?") and not re.search(r"\?\s*(\n\s*#\S+.*)?\s*$", text):
        problems.append("lost the closing question")
    if len(text) > MAX_CHARS:
        problems.append(f"{len(text)} characters; at most {MAX_CHARS}")
    problems += [p for p in repetition_problems(text) if p.startswith("repetition: the number")]
    return problems


async def combine(post: str, news: dict, settings) -> tuple[str | None, list[str]]:
    """The news version of an approved post, or None with the problems of the last try."""
    from app.services.llm_service import call_llm_with_fallback
    from app.services.summarizer_service import _finish

    problems: list[str] = []
    for _ in range(MAX_TRIES):
        ask = COMBINE_PROMPT.format(
            source=news.get("source_name", "the source"), day=news.get("day", ""), skills=", ".join(news.get("skills", [])),
            max_chars=MAX_CHARS - 100, post=post, title=news.get("title", ""), summary=(news.get("summary") or "")[:600],
            problems=("\nYOUR LAST VERSION WAS REJECTED FOR:\n" + "\n".join(f"- {p}" for p in problems) + "\n") if problems else "")
        text = _finish(await call_llm_with_fallback(messages=[{"role": "user", "content": ask}], settings=settings, temperature=0.5,
                                                    tier="write"))
        problems = combined_problems(text, post, news)
        if not problems:
            return text, []
    return None, problems


def load_pending(path: str | None = None) -> dict:
    try:
        with open(path or PENDING_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_pending(entry: dict | None, path: str | None = None) -> None:
    p = path or PENDING_PATH
    if not entry:
        if os.path.exists(p):
            os.remove(p)
        return
    with open(p, "w", encoding="utf-8") as f:
        json.dump(entry, f, indent=2)


def waiting_for_news(today: date, hour: int, path: str | None = None) -> bool:
    """True while today's news version waits for approval and it is still before WAIT_FOR_NEWS_UNTIL."""
    return load_pending(path).get("date") == str(today) and hour < WAIT_FOR_NEWS_UNTIL
