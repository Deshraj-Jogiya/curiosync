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
from app.services.post_rules import MAX_CHARS, MIN_CHARS, numbers_in, repetition_problems, unsupported_numbers, unsupported_tools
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
    """The best-ranked candidate (see rank_news), or None."""
    ranked = rank_news(items, day, profile_terms, story_terms, data)
    return ranked[0] if ranked else None


def rank_news(items: list[dict], day: date, profile_terms: set[str] | None = None, story_terms: set[str] | frozenset = frozenset(),
              data: dict | None = None, window: tuple[date, date] | None = None) -> list[dict]:
    """Stories from the post's window that name at least one of his skills (not only a general one), best first: same-day news
    first; then the story sharing the most skills with the post's own project, then with his profile."""
    start, end = window or news_window(day)
    ranked = []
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
        ranked.append((key, {**item, "skills": sorted(terms), "day": str(d)}))
    return [it for _, it in sorted(ranked, key=lambda x: x[0])]


MAX_CANDIDATES = 12
# A shared skill name is not a reason to connect a story to the post: the first test tied a Claude widgets launch to a LoRA fine-tuning
# experiment because both mention LLMs (2026-12-15). The model picks the story the project genuinely answers, or none.
SELECT_PROMPT = """Below is a LinkedIn post about the owner's own project and a numbered list of recent tech news stories.
Pick the ONE story a reader would see as connected to this project without a stretch: the news raises a technical question (how
to measure, build, scale, test, store, monitor or trust something) and the project worked on that same kind of question.
Good fits: a benchmark of small or cheaper models for a project that measured what fine-tuning changed; a new table format, storage
or database feature for a data pipeline project; a story about AI answers going wrong for a project about checking results.
Not a fit: only sharing a broad word such as AI, LLM or Python; a consumer app launch, a lawsuit, a deal or a funding round with no
technical question in it. Prefer a story from {day} when two fit equally well. If none fits, answer 0.

Answer with only the number.

PROJECT POST:
{post}

STORIES:
{stories}
"""


async def select_news(candidates: list[dict], post: str, day: date, settings) -> dict | None:
    """The candidate the project genuinely answers, chosen by the model, or None."""
    from app.services.llm_service import call_llm_with_fallback

    candidates = candidates[:MAX_CANDIDATES]
    if not candidates:
        return None
    stories = "\n".join(f"{n}. [{c.get('day')}, {c.get('source_name')}] {c.get('title', '')}: {(c.get('summary') or '')[:300]}"
                        for n, c in enumerate(candidates, 1))
    answer = await call_llm_with_fallback(
        messages=[{"role": "user", "content": SELECT_PROMPT.format(day=day, post=post, stories=stories)}],
        settings=settings, temperature=0, tier="write")
    import logging

    logging.getLogger(__name__).info("News choice from %d stories: %r", len(candidates), (answer or "")[:200])
    m = re.search(r"\d+", answer or "")
    n = int(m.group()) if m else 0
    return candidates[n - 1] if 1 <= n <= len(candidates) else None


# Shaped on the June-October 2026 daily posts (the old PERSONALIZED_POST_PROMPT, commit 702674b), which drew about twice today's
# impressions: the news is the subject, the post names the engineering problem behind it, and his own work answers that problem
# with its result. The owner's review of the first test (2026-12-15): a news paragraph glued onto the approved post "is missing the
# point": it neither said what the news means nor showed his achievement.
COMBINE_PROMPT = """Write one LinkedIn post that uses today's NEWS to show the owner's own work. Sources: the NEWS story from {source}
({day}) and the owner's APPROVED POST about his project (already approved, every fact in it is true).

Structure, in this order, short paragraphs separated by blank lines:
1. Hook, one line: the point the news raises for people who build with {skills}, as a sharp claim or question. Not a summary.
2. The news in two sentences: what happened, naming {source}, with the most concrete detail NEWS gives. Only facts in NEWS.
3. The engineering problem underneath it, one or two sentences: what anyone building or using this has to get right. This is the
   bridge, so it must be a real technical question the owner's project answers, not "both use {skills}".
4. His work as the answer: "I tested this in my own project..." then what he did and the headline result with its numbers, taken
   from the APPROVED POST. Keep "simulated" if the approved post says it. Two or three short paragraphs at most; cut detail that
   does not serve the point.
5. The takeaway, one or two sentences: what his result means for the news story or for people building the same thing.
6. A closing question to readers, specific to the topic.
7. The approved post's hashtags.

Rules: first person, confident and plain, no hype words, no emoji, no markdown. Never suggest the news is about his project or that
he worked with the company. No number, tool or claim that is in neither source. {min_chars} to {max_chars} characters. Return only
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
    # The headline result (the numbers in the approved post's opening lines) must stay; other details may be cut for the point.
    kept = numbers_in(text)
    head = "\n".join([l for l in post.splitlines() if l.strip()][:2])
    lost = sorted(n for n in numbers_in(head) if n not in kept and len(re.sub(r"\D", "", n)) > 1)
    if lost:
        problems.append(f"drops the headline result(s) {', '.join(lost)}")
    if not re.search(r"\b(I|[Mm]y)\b", text):
        problems.append("does not say the work is his own (first person)")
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
            min_chars=MIN_CHARS, max_chars=MAX_CHARS - 100, post=post, title=news.get("title", ""), summary=(news.get("summary") or "")[:600],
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


# The image for a news version (2026-12-15). The approved post's own chart showed training loss while the news version's point was that
# loss does not say what changed, so the news version gets its own card: the story it answers on top, his measured results below, in
# the portfolio's graphite style. Every number on the card must be in the approved post; otherwise the approved image is kept.
CARD_PROMPT = """From the LinkedIn post below, pick the one or two measured results that best answer the news it opens with.
Return JSON only: {{"results": [{{"number": "...", "label": "..."}}]}}. "number" is a short figure exactly as the post writes it
("1 of 5", "90%", "43", "1.779 to 1.650"); "label" says what it measured in at most 12 plain words.

POST:
{post}
"""


async def card_results(text: str, post: str, settings) -> list[dict]:
    """One or two (number, label) results for the card, each number found in the approved post."""
    import json as _json

    from app.services.llm_service import call_llm_with_fallback

    raw = await call_llm_with_fallback(messages=[{"role": "user", "content": CARD_PROMPT.format(post=text)}], settings=settings,
                                       temperature=0, tier="write")
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        results = _json.loads(m.group())["results"] if m else []
    except (ValueError, KeyError, TypeError):
        return []
    good = []
    for r in results[:2]:
        number, label = str(r.get("number", "")).strip(), str(r.get("label", "")).strip()
        if number and label and len(label.split()) <= 14 and not unsupported_numbers(f"{number} {label}", post) \
                and all(n in numbers_in(post) or n.replace(",", "") in {x.replace(",", "") for x in numbers_in(post)}
                        for n in numbers_in(number)):
            good.append({"number": number, "label": label})
    return good


def render_news_card(news: dict, subject: str, results: list[dict], simulated: bool = False) -> str | None:
    """Portrait card: the news story on top, his results below. None when any text cannot fit without cutting."""
    from datetime import date as _date

    from app.services import post_visual as pv

    img, draw = pv._canvas()
    accent, inner = pv.ACCENTS[0], pv.W - 2 * pv.MARGIN
    y = pv.MARGIN
    try:
        d = _date.fromisoformat(news.get("day", ""))
        when = f"{d:%b} {d.day}"
    except ValueError:
        when = ""
    eyebrow = "  |  ".join(x for x in ("IN THE NEWS", (news.get("source_name") or "").upper(), when.upper()) if x)
    draw.text((pv.MARGIN, y), eyebrow, font=pv._font(26, True), fill=accent)
    y += 56
    head = pv.fit_text(draw, news.get("title", ""), inner - 60, 4, [46, 42, 38, 34, 30], bold=True)
    if not head:
        return None
    hfont, hlines = head
    box_h = len(hlines) * (hfont.size + 10) + 60
    draw.rounded_rectangle([pv.MARGIN, y, pv.W - pv.MARGIN, y + box_h], radius=18, fill=pv.PANEL)
    ty = y + 30
    for ln in hlines:
        draw.text((pv.MARGIN + 30, ty), ln, font=hfont, fill=pv.TEXT)
        ty += hfont.size + 10
    y += box_h + 60

    tag = "MY TEST  |  PERSONAL PORTFOLIO PROJECT" + ("  |  SIMULATED DATA" if simulated else "")
    tfit = pv.fit_text(draw, tag, inner, 2, [26, 24, 22, 20], bold=True)
    if not tfit:
        return None
    for ln in tfit[1]:
        draw.text((pv.MARGIN, y), ln, font=tfit[0], fill=accent)
        y += tfit[0].size + 8
    sfit = pv.fit_text(draw, subject, inner, 2, [40, 36, 32, 28], bold=True)
    if not sfit:
        return None
    for ln in sfit[1]:
        draw.text((pv.MARGIN, y + 6), ln, font=sfit[0], fill=pv.TEXT)
        y += sfit[0].size + 10
    draw.rectangle([pv.MARGIN, y + 24, pv.MARGIN + 120, y + 32], fill=accent)
    y += 80

    footer_top = pv.H - 150
    slot = (footer_top - y) // max(1, len(results))
    if slot < 200:
        return None
    for r in results:
        nfit = pv.fit_text(draw, r["number"], inner, 1, [104, 92, 80, 68, 56], bold=True)
        lfit = pv.fit_text(draw, r["label"], inner, 2, [34, 32, 30, 28])
        if not nfit or not lfit:
            return None
        draw.text((pv.MARGIN, y), r["number"], font=nfit[0], fill=accent)
        ly = y + nfit[0].size + 22
        for ln in lfit[1]:
            draw.text((pv.MARGIN, ly), ln, font=lfit[0], fill=pv.TEXT)
            ly += lfit[0].size + 8
        y += slot
    pv._footer(draw)
    return pv._save(img)


def prepend_card(card_png: str, document_pdf: str) -> str | None:
    """A copy of the approved document with the news card as its first page (a document post keeps its pages). None on failure."""
    import tempfile

    from PIL import Image
    from pypdf import PdfReader, PdfWriter

    try:
        fd, card_pdf = tempfile.mkstemp(prefix="curiosync_card_", suffix=".pdf")
        os.close(fd)
        Image.open(card_png).convert("RGB").save(card_pdf, "PDF", resolution=150)
        writer = PdfWriter()
        for src in (card_pdf, document_pdf):
            for page in PdfReader(src).pages:
                writer.add_page(page)
        fd, out = tempfile.mkstemp(prefix="curiosync_doc_", suffix=".pdf")
        os.close(fd)
        with open(out, "wb") as f:
            writer.write(f)
        return out
    except Exception:
        return None


def render_news_over_chart(news: dict, chart_png: str, results: list[dict]) -> str | None:
    """The owner's choice (2026-12-15, option A): the news story in a band at the top, one line of his result, and the approved post's
    own chart of the project below it, scaled to fit. None when the headline cannot fit or the chart cannot be read."""
    from datetime import date as _date

    from PIL import Image

    from app.services import post_visual as pv

    try:
        src = Image.open(chart_png).convert("RGB")
    except Exception:
        return None
    img, draw = pv._canvas()
    accent, inner = pv.ACCENTS[0], pv.W - 2 * pv.MARGIN
    try:
        d = _date.fromisoformat(news.get("day", ""))
        when = f"{d:%b} {d.day}"
    except ValueError:
        when = ""
    y = 60
    eyebrow = "  |  ".join(x for x in ("IN THE NEWS", (news.get("source_name") or "").upper(), when.upper()) if x)
    draw.text((pv.MARGIN, y), eyebrow, font=pv._font(24, True), fill=accent)
    y += 44
    head = pv.fit_text(draw, news.get("title", ""), inner - 50, 3, [38, 34, 30, 28], bold=True)
    if not head:
        return None
    font, lines = head
    box_h = len(lines) * (font.size + 8) + 44
    draw.rounded_rectangle([pv.MARGIN, y, pv.W - pv.MARGIN, y + box_h], radius=16, fill=pv.PANEL)
    ty = y + 22
    for ln in lines:
        draw.text((pv.MARGIN + 25, ty), ln, font=font, fill=pv.TEXT)
        ty += font.size + 8
    y += box_h + 18
    if results:
        r = results[0]
        line = pv.fit_text(draw, f"My test: {r['number']} {r['label']}", inner, 2, [30, 28, 26], bold=True)
        if line:
            for ln in line[1]:
                draw.text((pv.MARGIN, y), ln, font=line[0], fill=accent)
                y += line[0].size + 6
            y += 6
    room = pv.H - y
    small = src.resize((int(src.width * room / src.height), room), Image.LANCZOS)
    img.paste(small, ((pv.W - small.width) // 2, y))
    return pv._save(img)
