"""Post drafting: three posts a week about the owner's own work, every fact taken from the live profile (see profile_source).

Flow for one post: pick the subject (post_plan.pick_subject) and an opening style (post_plan.pick_hook), write several drafts, run every
draft through post_rules.check_draft, keep the best one that passes, and if none passes ask for a corrected version at most twice. If it
still fails, DraftRejected is raised and nothing is posted that day.
"""

import asyncio
import re
from datetime import date
from pathlib import Path

from app.config import Settings
from app.services.compliance_service import humanize_draft
from app.services.llm_service import call_llm_with_fallback
from app.services.post_plan import HOOK_TYPES, matching_news, news_allowed, pick_hook, pick_subject
from app.services import market_skills
from app.services.post_rules import (MAX_CHARS, measure_names, MIN_CHARS, check_draft, comma_thousands, drop_sentences_with_numbers,
                                     tidy_hashtags, unsupported_numbers)
from app.services.profile_source import format_item, load_profile, profile_context
from app.utils.logging import logger

# Weekday -> format. News is not a fixed slot: on Friday a news post is written only when a news item names a tool the chosen subject
# actually used and no news post went out in the last few posts; otherwise Friday is a design-decision post.
POST_SCHEDULE = {0: "project_spotlight", 2: "lesson", 4: "decision"}

DRAFTS_PER_RUN = 3
MAX_REWRITES = 3


HARD_PROBLEMS = ("skills:", "unsupported by the facts", "the project used simulated or synthetic data", "fact check could not run", "fact check returned no readable answer", "no draft returned",
                 # 2026-12-08 tax draft: the result stated three times, and "we" on a solo project (a claim about who did the work).
                 "repetition: the number", "uses we/our/us on a solo project")


def is_hard(problem: str) -> bool:
    """A truth problem stops a draft: a claim or number the facts do not back, or a fact check that did not run. Everything else
    (repeated words, opening and closing shape, filler, length, flow) is a style note the owner sees on the review page."""
    return problem.startswith(HARD_PROBLEMS) or bool(re.search(r"number '?[^' ]+'? is not in the", problem))


class DraftRejected(RuntimeError):
    def __init__(self, problems: list[str], draft: str = ""):
        super().__init__("; ".join(problems))
        self.problems = problems
        self.draft = draft


# Two of the posts the owner approved on 2026-10-23 (round 2, posts 1 and 3). A written description of the shape alone produced step lists.
APPROVED_EXAMPLES = (Path(__file__).resolve().parents[2] / "data" / "approved_posts.txt").read_text(encoding="utf-8")
MAX_APPROVED_EXAMPLES = 3


def approved_examples(exclude_subject: str = "", queue: list[dict] | None = None) -> str:
    """The newest posts the owner approved (data/approved_queue.json: approved in chat or with the Approve button) that also pass
    today's writing rules, so every approval becomes an example for the next draft. Posts about the subject being written are left
    out so their facts cannot leak in. Falls back to the two fixed round-2 examples when none qualify."""
    from app.services.approved_queue import load_queue
    from app.services.post_rules import name_words, writing_problems

    try:
        queue = load_queue() if queue is None else queue
    except Exception:
        queue = []
    picked = []
    for post in reversed(queue):
        text = (post.get("text") or "").strip()
        if not text or post.get("subject") == exclude_subject:
            continue
        if writing_problems(text, exempt=name_words(post.get("subject", ""))):
            continue
        picked.append(text)
        if len(picked) == MAX_APPROVED_EXAMPLES:
            break
    if not picked:
        return APPROVED_EXAMPLES
    return "\n\n".join(f"--- APPROVED POST {i} ---\n{t}" for i, t in enumerate(picked, 1))


COMMON_RULES = """You are Deshraj Jogiya, a {title}. Write one LinkedIn post in the first person about your own work. A recruiter or hiring
manager reading it should come away knowing exactly what you built, the decisions you made, and what it achieved.

Hard rules:
- Use only the facts in FEATURED, CONTEXT, YOUR OWN NOTES and BACKGROUND{news_clause}. Never invent numbers, tools, people, dates,
  incidents, team members, users, clients or feelings. If something is not given, leave it out.
- FEATURED is {solo_rule}
- {sim_rule}
- Motivation, struggles, "before" situations and feelings may only come from YOUR OWN NOTES. If YOUR OWN NOTES is empty, describe the
  decisions and results without any backstory.
- Never call yourself senior, lead or principal. Do not list your years of experience, other jobs or other results: stay on FEATURED.
- Plain text only: no markdown, no bold or italic unicode letters, no emoji, no all-capital headers, no bullet symbols other than a
  hyphen if a short list is really needed.
- No links, URLs, domain names or repository paths. Never say the post was generated, automated or scheduled.
- Do not ask readers to like, share, follow or comment. Do not end with a one-word question.
- Avoid these words: delve, leverage, crucial, seamless, robust, rigorous, significant, cutting-edge, pivotal, paramount, vital,
  critical, landscape, journey, unlock, elevate, game-changer, testament, realm, showcasing. Avoid "not just X but Y" and "it's not X,
  it's Y" constructions.

Focus:
- Choose at most three facts from FEATURED that serve the TASK and build the whole post around them. Do not mention the other facts;
  a post that lists everything reads like a resume.
- Never link two facts by cause and effect ("this came from", "which led to") unless one fact states that link itself.

Shape (the structure the owner approved on 2026-10-23):
- First line: {hook} Keep it at most 135 characters and make it a complete claim on its own, because only the first line shows
  before "see more".
- Then short paragraphs of one to three sentences separated by blank lines, each leading to the next. The paragraph right after
  the first line says in plain words what the project is (what it does and for whom, from CONTEXT and FEATURED, named so a
  stranger knows it) and why you built it (from YOUR OWN NOTES, in your words); a reader who stops there must still know both.
  Then what you built, the turning point (the result or decision that changed how you read the work), and the measured result.
- Frame the work as an engineering decision a data or ML engineer would recognise. Keep any job-search backstory to one sentence.
- Plain words: every number says what it measures ("agreed on 6 of 8 resumes", not "6/8 alignment"). No slogans, no abstract claims.
- A reader outside the field must follow every sentence without stopping: use the everyday word, not the term of art ("group",
  not "arm" or "cohort"). When a technical name has to stay (Kaplan-Meier, log-rank), let the sentence around it show what it
  does; never stop the story for a stand-alone definition (owner, 2026-11-15: a trial "arm" read as a human arm, and a definition
  sentence "just breaks the interest of the reader").
- Tell it as a story with a question, a test and a finding, not as a list of steps. The question is the one the facts state;
  never give yourself a motive ("I needed to prove", "I wanted to make sure") or a quality word the numbers do not say
  ("perfect", "flawless", "reliable" for 124 of 124: write "all 124 runs passed"). Vary how paragraphs open: at most two start
  with "I", and no two paragraphs in a row start with the same words.
- Continuity: every paragraph answers a question the one before it raises, so a reader never feels the thread drop. Before the
  test, say in one sentence why it was needed (what could go wrong, what had to be proven). Open the test and result paragraphs
  with a link to what came before ("So I checked...", "That meant...", "The answer was..."), never with a bare "To test..." or a
  list of numbers. Give results as what they mean ("it named the right member every time, and missed one answer of 26"), with
  the number inside the sentence, not as a run of percentages. The decision follows from the result in the same breath.
- {ending}
- Total length {min_chars} to {max_chars} characters including spaces (at least 150 words), then one last line with 2 relevant
  hashtags.
- APPROVED EXAMPLES below show the shape and voice the owner approved. Copy their shape only: never their facts, numbers, tools or
  sentences.
- Return only the post text.

BACKGROUND:
{background}

FEATURED:
{featured}

CONTEXT:
{context}

YOUR OWN NOTES:
{notes}
"""

FORMAT_TASKS = {
    "project_spotlight": "Write a breakdown of FEATURED: what it does, two or three specific design decisions and why, and the measurable result.",
    "lesson": "Write one practical engineering lesson drawn from FEATURED, explained through its concrete facts, with one thing a reader "
              "could apply in their own work.",
    "decision": "Write about ONE design decision in FEATURED: the options, why you chose the one you did, what it cost, and how it "
                "turned out according to the facts.",
    "news_take": "NEWS below names a tool you used in FEATURED. Open with the news itself and its source, then give your own view of what "
                 "it changes for people who build with that tool, tied to one specific thing you did in FEATURED.",
}

# Every format ends the same way, as the first posts he approved did: the concrete result, then one specific question a practitioner
# answers from their own work (owner, 2026-10-31). A generic question ("Thoughts?") is filler; asking for likes or comments stays
# banned above.
_CLOSE = ("End with two short paragraphs. First, one concrete sentence about what the work now lets you or its user do. Then one "
          "question, at least ten words, asking people who do this work how they handle the specific choice this post made (for "
          "example \"If you monitor a model whose labels arrive late, do you retrain on a schedule or only when a drift alert "
          "fires?\").")
ENDINGS = {fmt: _CLOSE for fmt in ("project_spotlight", "lesson", "decision", "news_take")}


def post_format_for(day: date) -> str | None:
    return POST_SCHEDULE.get(day.weekday())


def roles_from_title(title: str) -> str:
    parts = [p.strip() for p in title.replace(" and ", " & ").split("&") if p.strip()]
    return " and ".join(parts) if parts else title


def source_text(profile: dict, item: dict, news: dict | None = None) -> str:
    """Every fact a post may use; post_rules checks numbers and tools against this."""
    parts = [profile_context(profile), format_item(item), item.get("context", ""), "\n".join(item.get("notes", []))]
    if news:
        parts.append(f"{news.get('source_name', '')} {news.get('title', '')} {news.get('summary', '')}")
    return "\n".join(p for p in parts if p)


STORY_RULES = """
STORY below is the one measured test this post is about. Build the whole post on it. The first paragraph must give the reader the
setting before any figure: what the project is and what it was built to do, in plain words, taken only from STORY's question and
FEATURED, then the most telling result. Never invent a reason, motivation, constraint, audience or "challenge" the facts do not state
(no "needed to fit on a free GPU", no "the hardest part was"); if the facts give no reason, say what the project does and move on
(never open on a bare result such as "A model reached 86% accuracy"; a reader who does not know the project cannot weigh it). Then
explain how it was tested, give the results, and end with the decision it led to. FEATURED only tells you what the project is; do not
add any other fact from FEATURED. Every number in the post must come from STORY, written as STORY writes it: never work out a new
number from them (no differences, totals, ratios or percentages STORY does not state), and never add a speed, size or scale claim
STORY does not make. Never round: write 0.9813 as 0.9813 or exactly as 98.13%, never as 98.1% or "about 98%".

STORY:
{story}
"""

SKILL_RULES = """
SKILLS TO SHOWCASE: {skills}. These are skills employers require in the roles the owner wants, and STORY shows him using them. A
recruiter reading the post must see them in use: name each one where the post says what he did with it ("I compared the two
detectors in Python with a KS test", never "I compared the two detectors"), and name the most demanded one in the first two
sentences, before LinkedIn's "see more" cut. Name only skills STORY or FEATURED show; never add one. The hashtag line is {tags}.
"""

FEEDBACK_RULES = """
OWNER'S REVIEW RULES (learned from every draft he rejected; follow every one):
{feedback}
"""


def build_prompt(fmt: str, profile: dict, item: dict, hook_type: str, news: dict | None = None, story: dict | None = None,
                 feedback: list[str] | None = None) -> str:
    roles = roles_from_title(profile["title"])
    if item["kind"] == "project" and item.get("solo", True):
        solo_rule = "a project you built alone: always write 'I', never 'we', 'our' or 'us'."
    else:
        solo_rule = "work you did as part of a company; describe your own part with 'I'."
    if item.get("simulated"):
        sim_rule = ("FEATURED used simulated or synthetic data. Say so plainly in the post (for example 'on simulated data'), and present "
                    "its numbers as results of the project, never as real business impact.")
    else:
        sim_rule = "Present results exactly as the facts state them, without inflating their scope."
    hook = HOOK_TYPES[hook_type]["instruction"] if fmt != "news_take" else "Open with the news itself and its source."
    prompt = COMMON_RULES.format(
        title=profile["title"],
        news_clause=" and NEWS" if news else "",
        solo_rule=solo_rule,
        sim_rule=sim_rule,
        hook=hook,
        ending=ENDINGS[fmt].format(roles=roles),
        min_chars=MIN_CHARS + 100,
        max_chars=MAX_CHARS - 150,
        background=profile_context(profile),
        featured=format_item(item),
        context=item.get("context") or "(none)",
        notes="\n".join(f"- {n}" for n in item.get("notes", [])) or "(empty)",
    )
    prompt += ("\nAPPROVED EXAMPLES (posts the owner approved; match their shape, voice and flow only; none of their facts, numbers "
               "or tools may appear in your post):\n" + approved_examples(item.get("title", "")) + "\n")
    if story:
        from app.services.story_bank import story_text

        prompt += STORY_RULES.format(story=story_text(story))
        if item.get("showcase_skills"):
            prompt += SKILL_RULES.format(skills=", ".join(item["showcase_skills"]),
                                         tags=" ".join(market_skills.hashtag(t) for t in item["showcase_skills"][:2]))
        if story.get("repeat_of"):
            prompt += (f"\nThis test was already posted on {story['repeat_of']}. Write it from a different angle: lead with a different "
                       "result or with the decision, and do not reuse the earlier opening.\n")
    if feedback:
        prompt += FEEDBACK_RULES.format(feedback="\n".join(f"- {f}" for f in feedback))
    prompt += "\nTASK:\n" + FORMAT_TASKS[fmt] + "\n"
    if news:
        prompt += f"\nNEWS:\n[{news.get('source_name', '')}] {news.get('title', '')}\n{news.get('summary', '')[:400]}\n"
    return prompt


CRITIC_PROMPT = """You are checking a LinkedIn post against the only facts its author is allowed to use.

FACTS:
{facts}

POST:
{post}

List every factual statement about the author's work in POST that FACTS do not support. Count as unsupported: a feature or
capability not in FACTS, a number attached to a different thing than in FACTS, a cause-and-effect link between two facts that FACTS do
not state, a motivation, struggle or feeling not in FACTS, and a claim about users, clients or scale not in FACTS.
Do NOT count: rewording or paraphrase of a fact or of the owner's notes, a plain restatement of what a result means (for example
"only June's rows were read" from "3,015 of 60,000 rows read"), the author's opinion or lesson clearly phrased as an opinion ("I would make the same choice again",
"what I take from this"), general engineering advice to readers, a correct general explanation of how a named tool or technique works (for example "a Snowflake
Python UDF runs the model inside the warehouse"), a closing question, or a sentence saying the author is open to roles.
Also judge the reading flow, the way the owner reads: list as "flow" every place where the thread drops. That covers a paragraph
that does not follow from the one before it; a test described without saying why it was needed; results given as a run of
numbers without saying what they mean; and a decision that does not visibly follow from a result. The owner rejected a draft
whose third paragraph jumped to "To test how accurate..." and whose fourth listed three percentages.
Return only JSON: {{"unsupported": ["short description of each problem"], "flow": ["short description of each flow problem"]}}"""


async def critic_problems(text: str, facts: str, settings: Settings) -> list[str]:
    """Second-pass fact check by the model. Mechanical checks catch invented numbers and tools; this catches invented capabilities and
    misattributed results ("automated application submission", "this 60% came from the migration")."""
    import json
    import re

    try:
        raw = await call_llm_with_fallback(messages=[{"role": "user", "content": CRITIC_PROMPT.format(facts=facts, post=text)}],
                                           settings=settings, temperature=0.0, tier="write")
    except Exception as exc:
        # An unchecked draft is never published: if the fact check cannot run, the draft fails it.
        return [f"fact check could not run ({type(exc).__name__})"]
    raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.MULTILINE).strip()
    try:
        data = json.loads(raw)
        found, flow = data.get("unsupported", []), data.get("flow", [])
    except (ValueError, AttributeError):
        return ["fact check returned no readable answer"]
    found = [p for p in found if isinstance(p, str) and p.strip()]
    if found:
        found = await _drop_paraphrases(found, text, facts, settings)
    return ([f"unsupported by the facts: {p}" for p in found] +
            [f"reading flow: {p}" for p in flow if isinstance(p, str) and p.strip()])


RECHECK_PROMPT = """A fact check flagged the claims below in a LinkedIn post as not supported by FACTS. Rewording is allowed: a claim
is supported when one passage of FACTS says the same thing in other words (for example "the model anticipated promotion weeks" is
supported by "The gain comes from promotion weeks, which last week's sales cannot anticipate").
For each claim, copy the one passage of FACTS that says the same thing, word for word, or "" if no passage does. A passage that
is only related, or that supports part of the claim while the claim adds a new cause, audience, feature or feeling, is "".

FACTS:
{facts}

POST:
{post}

CLAIMS:
{claims}

Return only JSON: {{"checks": [{{"claim": "...", "passage": "..."}}]}}"""


def _norm(s: str) -> str:
    return " ".join(s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
                    .replace("‑", "-").lower().split())


async def _drop_paraphrases(found: list[str], post: str, facts: str, settings: Settings) -> list[str]:
    """The critic is told not to count paraphrase, but it still flags rewordings (14 Nov: "anticipated promotion weeks", which the
    project's own detail line states). Ask for the passage that backs each flagged claim and drop the finding only when that passage
    really is in FACTS word for word, so the model cannot excuse a claim with a passage it made up. If the recheck fails, every
    finding stands."""
    import json

    claims = "\n".join(f"- {p}" for p in found)
    try:
        raw = await call_llm_with_fallback(messages=[{"role": "user", "content": RECHECK_PROMPT.format(facts=facts, post=post, claims=claims)}],
                                           settings=settings, temperature=0.0, tier="write")
        raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.MULTILINE).strip()
        checks = json.loads(raw).get("checks", [])
    except Exception:
        return found
    facts_n = _norm(facts)
    backed = {i for i, c in enumerate(checks) if isinstance(c, dict) and i < len(found)
              and len(_norm(str(c.get("passage", "")))) >= 20 and _norm(str(c.get("passage", ""))) in facts_n}
    for i in sorted(backed):
        logger.info("Fact check: dropped a paraphrase finding %r, backed by %r", found[i][:80], str(checks[i].get("passage"))[:100])
    return [p for i, p in enumerate(found) if i not in backed]


def _finish(text: str) -> str:
    return tidy_hashtags(comma_thousands(humanize_draft(text)))


def _rank(text: str) -> float:
    return abs(len(text) - (MIN_CHARS + MAX_CHARS) / 2)


OPENING_SETTING_PROMPT = """The LinkedIn post below opens on a result alone, so a reader who does not know the project cannot weigh it.
Write ONE sentence to go before that opening line, saying what the project is and what problem it solves, using only the FACTS.
It becomes the post's first line, shown before "see more", so keep it under 130 characters.
Write in the first person as the post does. Use no numbers and do not repeat the result. Return only the sentence.

FACTS:
{facts}

POST:
{post}"""


def _prepend(sentence: str, text: str) -> str:
    # The setting becomes the first line (the part shown before "see more"); the result line it replaces leads the next
    # paragraph, so the first line stays short and the result still comes straight after it (14 Nov: prepending to the same
    # line made the first line 260 characters).
    head, _, rest = text.strip().partition("\n\n")
    second, sep, tail = rest.partition("\n\n")
    if second and not second.lstrip().startswith("#"):
        return _finish(f"{sentence}\n\n{head} {second}{sep}{tail}")
    return _finish(f"{sentence}\n\n{head}" + (f"\n\n{rest}" if rest else ""))


async def _add_opening_setting(text: str, facts: str, settings: Settings, check, known: list[str] | None = None
                               ) -> tuple[str, list[str] | None]:
    """Put a model-written setting sentence in front of a one-sentence result opening; the rest of the post stays word for word.
    Returns the edited post and its rule problems, or (text, None) when no usable sentence came back. A sentence that worked
    once for this post is kept in `known` and tried first on later rewrites, without another model call."""
    best: tuple[str, list[str] | None] = (text, None)
    known = known if known is not None else []
    for sentence in known[-1:]:
        edited = _prepend(sentence, text)
        left = check(edited)
        if not any(p.startswith("opening:") for p in left):
            return edited, left
    for _ in range(2):
        try:
            raw = await call_llm_with_fallback(messages=[{"role": "user", "content": OPENING_SETTING_PROMPT.format(facts=facts, post=text)}],
                                               settings=settings, temperature=0.3, tier="write")
        except Exception as exc:
            logger.info("Opening repair: no sentence returned (%s)", type(exc).__name__)
            continue
        # The model sometimes adds a label or a second line; keep the first sentence of the first non-empty line. Numbers are left
        # to the post's own rules (a number not in the story fails them), which is the same test every other sentence gets.
        line = next((ln for ln in raw.strip().splitlines() if ln.strip()), "")
        line = re.sub(r"^\s*(?:sentence|here is[^:]*|opening)\s*:\s*", "", line, flags=re.IGNORECASE).strip().strip('"“”*')
        sentence = re.split(r"(?<=[.!?])\s+", line)[0].strip()
        if len(sentence) < 20:
            logger.info("Opening repair: unusable sentence %r", raw[:120])
            continue
        if sentence[-1] not in ".!?":
            sentence += "."
        edited = _prepend(sentence, text)
        left = check(edited)
        logger.info("Opening repair: %d problem(s) left after adding %r: %s", len(left), sentence[:80], left)
        if best[1] is None or len(left) < len(best[1]):
            best = (edited, left)
        if not any(p.startswith("opening:") for p in left):
            known.append(sentence)
            break
    return best


EDIT_PROMPT = """You edit LinkedIn posts for Deshraj Jogiya. The DRAFT below follows his rules but reads flatter than the posts he
approved. Rewrite it so it reaches the level of APPROVED EXAMPLES, using only STORY and the facts given (never a new number, tool,
person, reason or feeling; every number exactly as STORY writes it, or the exact percent form of a share such as 0.5320 as 53.20%).

What the approved posts do that the draft must do too:
1. The first paragraph is two short sentences, at most 135 characters in all: first what was at stake, in plain words a stranger
   understands ("A drift alert is only worth something if you act on it."), then the contrast: the outcome set against what it was
   compared with (one group, option or state against another), with both numbers. Not a restated conclusion, not a definition.
2. The next paragraph names the project, says in plain words what it does, and gives his own reason from YOUR OWN NOTES, in his words.
   If the data is simulated, say so here.
3. One short paragraph says what was at stake in THIS project, in the first person ("I needed to know whether..."), never "an
   engineer must" or another general statement.
4. The test, then the turning point: the result that changed how the work reads, given as a comparison between groups or options
   with their numbers inside the sentences (when STORY lists results by group, compare at least two groups).
5. A close that says what the result now lets him do with this project, or what the project's own output now shows, in one concrete
   sentence that does not repeat the first line and claims no users the facts do not name, then one specific practitioner question of at least ten words about this post's own choice.
6. Everyday words over terms of art ("group", not "arm" or "cohort"); a technical name that has to stay is made clear by the
   sentence around it, never by a stand-alone definition that stops the story.
7. 800 to 1500 characters before the hashtags, short paragraphs, plain words, no word used more than four times, no number more
   than twice, no slogans, then the same two hashtags.

Return only the rewritten post.

APPROVED EXAMPLES (shape and voice only; none of their facts):
{examples}

{story}

YOUR OWN NOTES:
{notes}

DRAFT:
{draft}
"""


async def _one_draft(prompt: str, settings: Settings) -> str:
    return _finish(await call_llm_with_fallback(messages=[{"role": "user", "content": prompt}], settings=settings, temperature=1.0,
                                                tier="write"))


async def generate_post(fmt: str, profile: dict, settings: Settings, day: date, news_items: list[dict] | None = None,
                        history: list[dict] | None = None, story: dict | None = None, item: dict | None = None,
                        feedback: list[str] | None = None) -> dict:
    """Write the day's post. Returns {text, subject, format, hook_type, item, attempts, story}; raises DraftRejected if nothing passes.
    With a story (and its project as item) the post is built on that one test and its numbers only."""
    history = history or []
    item = item or pick_subject(profile, fmt, history, day)
    news = None
    if fmt == "decision" and news_items and news_allowed(history):
        news = matching_news(item, news_items)
        if news:
            fmt = "news_take"
    if fmt == "decision" and not item.get("notes") and not story:
        # Why a decision was made can only come from the owner; without his notes a decision post would have to invent the reasons.
        fmt = "lesson"
    if story and story.get("groups"):
        item = {**item, "group_names": [r["name"] for r in story["groups"]["rows"]] + [story["groups"]["group"]]}
    if story and measure_names(story):
        # The measure a story reports for several rows (a Z-score for each flagged day) has to be named each time; capping it made the
        # writer swap "Z-score" for a bare "it" ("the close, the return, it and a link", run 43793838439).
        item = {**item, "measure_names": measure_names(story)}
    if story:
        from app.services import market_skills as _ms

        # The demanded skills this story shows; the writer must name them and check_draft holds it to that (owner, 2026-11-18).
        shown = [x["term"] for x in _ms.story_skills(story)]
        if shown:
            item = {**item, "showcase_skills": shown}
    if story and story.get("simulated"):
        # The write-up says the data is simulated even when the profile entry does not (Clinical Trials: "de-identified" in the
        # profile, "all 250 patient records are simulated" in FINDINGS); the post must say so, and leaving it out is a truth problem.
        item = {**item, "simulated": True}
    hook_type = pick_hook(item, history)
    prompt = build_prompt(fmt, profile, item, hook_type, news, story, feedback)
    facts = source_text(profile, item, news)
    story_facts = ""
    if story:
        from app.services.story_bank import story_text

        # The fact check sees the story, the project's facts and the owner's notes; numbers must come from the story or his notes.
        # The ASL draft for Wed 11/18 was stopped for "16%" (the share of ASL users who reach university), his own reason for the
        # project, because the notes were left out here.
        story_facts = story_text(story) + "\n" + profile_context(profile) + "\n" + "\n".join(item.get("notes", []))
        # Labelled sections: an unlabelled block let the fact check miss that a motivation came from the owner's own notes.
        notes = "\n".join(f"- {n}" for n in item.get("notes", [])) or "(none)"
        facts = (f"STORY (the test this post is about):\n{story_text(story)}\n\nPROJECT FACTS:\n{format_item(item)}\n"
                 f"{item.get('context', '')}\n\nOWNER'S OWN NOTES (his own words on why he built it; motivation that matches these "
                 f"is supported):\n{notes}\n\nBACKGROUND:\n{profile_context(profile)}")

    def rule_problems(draft: str) -> list[str]:
        found = check_draft(draft, item, facts, history)
        if story_facts:
            found += [f"number {n} is not in the story" for n in unsupported_numbers(draft, story_facts)]
        return found
    logger.info("Drafting %s about %s (hook: %s)", fmt, item["title"], hook_type)

    setting: list[str] = []

    def is_bare_opening(p: str) -> bool:
        return p.startswith("opening: the first paragraph is a bare result")

    async def with_setting(draft: str, found: list[str]) -> tuple[str, list[str]]:
        # Drafts and full rewrites keep opening on a one-sentence result (most drafts 9-14 Nov), whatever else is wrong with
        # them. Fix that one thing in place each time, so the rewrites only have to deal with the other problems.
        if not any(is_bare_opening(p) for p in found):
            return draft, found
        edited, left = await _add_opening_setting(draft, facts, settings, rule_problems, setting)
        # Repeated words the sentence adds are fixed by the repeated-word pass below; any other new problem means the edit is worse.
        hard = [p for p in found if not p.startswith("repetition:") and not is_bare_opening(p)]
        if left is not None and not any(is_bare_opening(p) for p in left) and \
                len([p for p in left if not p.startswith("repetition:")]) <= len(hard):
            logger.info("Draft repaired by adding a sentence on what the project is before its result")
            return edited, left
        return draft, found

    results = await asyncio.gather(*(_one_draft(prompt, settings) for _ in range(DRAFTS_PER_RUN)), return_exceptions=True)
    drafts = [r for r in results if isinstance(r, str) and r.strip()]
    if not drafts:
        raise DraftRejected([f"no draft returned: {results[0]}"])
    checked = sorted(((d, rule_problems(d)) for d in drafts), key=lambda p: (len(p[1]), _rank(p[0])))
    best, problems = checked[0]
    attempts = len(drafts)
    best, problems = await with_setting(best, problems)
    if not problems:
        problems = await critic_problems(best, facts, settings)
        attempts += 1

    for _ in range(MAX_REWRITES):
        if not problems:
            break
        fix = (prompt + "\n\nYour previous draft is below. Rewrite it so it fixes every problem listed, keeping everything else that is "
               "true to the facts.\n\nPROBLEMS:\n" + "\n".join(f"- {p}" for p in problems) + "\n\nPREVIOUS DRAFT:\n" + best)
        best = _finish(await call_llm_with_fallback(messages=[{"role": "user", "content": fix}], settings=settings, temperature=0.7,
                                                    tier="write"))
        best, problems = await with_setting(best, rule_problems(best))
        attempts += 1
        if not problems:
            problems = await critic_problems(best, facts, settings)
            attempts += 1

    def is_repeat(p: str) -> bool:
        return p.startswith("repetition:")

    def bad_number(p: str) -> str | None:
        m = re.search(r"number '?([^' ]+)'? is not in the", p)
        return m.group(1) if m else None

    if problems and any(bad_number(p) for p in problems) and all(is_repeat(p) or bad_number(p) for p in problems):
        # Rewrites kept a number the facts do not have; cut the sentences that state it. Repeated words left over are fixed below.
        bad_numbers = sorted({n for p in problems if (n := bad_number(p))})
        repaired = _finish(drop_sentences_with_numbers(best, bad_numbers))
        left = rule_problems(repaired)
        attempts += 1
        if all(is_repeat(p) for p in left):
            logger.info("Draft repaired by removing sentences with unsupported numbers: %s", bad_numbers)
            best, problems = repaired, left
            if not problems:
                problems = await critic_problems(best, facts, settings)
                attempts += 1

    if problems and all(is_repeat(p) for p in problems):
        # Only repeated words are left. A full rewrite tends to trade one repeated word for another, so change only those words.
        for _ in range(2):
            fix = ("Edit the LinkedIn post below. Change ONLY the words named in the problems: replace each extra use with the "
                   "specific thing it refers to, a pronoun, or a different exact word, or merge the two mentions. Keep every other "
                   "sentence, every number and the paragraph breaks exactly as they are. Return only the edited post.\n\nPROBLEMS:\n"
                   + "\n".join(f"- {p}" for p in problems) + "\n\nPOST:\n" + best)
            edited = _finish(await call_llm_with_fallback(messages=[{"role": "user", "content": fix}], settings=settings,
                                                          temperature=0.3, tier="write"))
            attempts += 1
            left = rule_problems(edited)
            # Keep the edit only if it removed repeats without breaking any other rule.
            if len(left) < len(problems) and all(is_repeat(p) for p in left):
                best, problems = edited, left
            if not problems:
                problems = await critic_problems(best, facts, settings)
                attempts += 1
                break

    async def polish(text: str, found: list[str]) -> tuple[str, list[str], int]:
        """One editing pass toward the approved posts (owner, 2026-11-15: drafts "follow the rules for text but are not at the level
        of the previously approved posts"). The edit is kept only when it passes the same rules with no more problems and the fact
        check finds nothing; otherwise the draft stays as it was."""
        if not story:
            return text, found, 0
        from app.services.story_bank import story_text

        notes = "\n".join(f"- {n}" for n in item.get("notes", [])) or "(none)"
        ask = EDIT_PROMPT.format(examples=approved_examples(item.get("title", "")),
                                 story=STORY_RULES.format(story=story_text(story)), notes=notes, draft=text)
        try:
            edited = _finish(await call_llm_with_fallback(messages=[{"role": "user", "content": ask}], settings=settings,
                                                          temperature=0.5, tier="write"))
        except Exception as exc:
            logger.warning("Editing pass failed: %s", str(exc)[:200])
            return text, found, 1
        left = rule_problems(edited)
        if any(is_hard(p) for p in left) or len(left) > len(found):
            logger.info("Editing pass dropped: %s", left)
            return text, found, 1
        crit = await critic_problems(edited, facts, settings)
        if any(is_hard(p) for p in crit):
            logger.info("Editing pass dropped by the fact check: %s", crit)
            return text, found, 2
        logger.info("Draft edited toward the approved posts")
        return edited, left + crit, 2

    if problems and not any(is_hard(p) for p in problems):
        # Only style problems are left. Since the late-October rules almost no draft cleared every style check, so nothing reached
        # the owner for weeks (owner, 2026-11-15: "still not running well"). The fact check still has to pass; style problems go
        # to the review page as notes, and the owner decides, as only truth problems stop a draft in Career Pilot too.
        crit = await critic_problems(best, facts, settings)
        attempts += 1
        if not any(is_hard(p) for p in crit):
            best, notes_left, used = await polish(best, problems + crit)
            attempts += used
            problems, crit = notes_left, []
            logger.info("Draft sent for review with style notes", extra={"notes": problems + crit})
            return {"text": best, "subject": item["title"], "format": fmt, "hook_type": hook_type, "item": item, "attempts": attempts,
                    "news": news, "story": story, "facts": facts, "style_notes": problems + crit}
        problems = problems + crit
    if problems:
        raise DraftRejected(problems, best)
    best, notes_left, used = await polish(best, [])
    attempts += used
    if notes_left:
        return {"text": best, "subject": item["title"], "format": fmt, "hook_type": hook_type, "item": item, "attempts": attempts,
                "news": news, "story": story, "facts": facts, "style_notes": notes_left}
    logger.info("Draft accepted", extra={"format": fmt, "chars": len(best), "attempts": attempts})
    return {"text": best, "subject": item["title"], "format": fmt, "hook_type": hook_type, "item": item, "attempts": attempts,
            "news": news, "story": story, "facts": facts, "style_notes": []}


async def generate_draft(news_items: list[dict], settings: Settings) -> str:
    """Draft for the web app's Generate button: today's scheduled format, or a project post on days without one."""
    profile = await load_profile()
    fmt = post_format_for(date.today()) or "project_spotlight"
    result = await generate_post(fmt, profile, settings, date.today(), news_items)
    return result["text"]


def validate_draft_length(text: str) -> tuple[bool, int]:
    """Check whether the draft falls within the character window the posts are written to."""
    n = len(text)
    return MIN_CHARS <= n <= MAX_CHARS, n
