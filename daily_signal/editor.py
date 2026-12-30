"""The editorial part: three model steps, with plain code making every final decision."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from .config import CRITERIA, ModelChoice, Preferences, load_prompt
from .engines import EngineError, ask
from .models import (Batch, Candidate, Evidence, Issue, RankAnswer, Story, Trend, TrendsAnswer, WriteAnswer,
                     canonical_url, clip, save_json, title_key)


def for_model(rows: list[Candidate], excerpt: int) -> list[dict]:
    return [{"id": r.id, "publisher": r.publisher, "date": str(r.published), "video": r.video,
             "title": r.title, "excerpt": clip(r.excerpt, excerpt)} for r in rows]


def choose(batch: Batch, answer: RankAnswer, prefs: Preferences) -> tuple[list[Candidate], list[dict]]:
    """Weigh the scores, then take the best distinct stories. Returns the picks and the full table."""
    rows = {c.id: c for c in batch.candidates}
    table = []
    for score in answer.scores:
        if score.id in rows and all(r["id"] != score.id for r in table):
            total = sum(getattr(score, name) * prefs.ranking_weights[name] for name in CRITERIA)
            table.append({"id": score.id, "total": round(total, 2), "title": rows[score.id].title,
                          "publisher": rows[score.id].publisher, "decision": "", **score.model_dump(exclude={"id"})})
    table.sort(key=lambda r: (-r["total"], r["id"]))
    picks, stories = [], set()
    for row in table:
        story = title_key(row["story"]) or row["id"]
        if not row["eligible"]:
            row["decision"] = "not eligible"
        elif row["total"] < prefs.minimum_score:
            row["decision"] = "below minimum score"
        elif story in stories:
            row["decision"] = "same story as a higher pick"
        elif len(picks) >= prefs.edition_size:
            row["decision"] = "edition full"
        else:
            row["decision"] = "picked"
            stories.add(story)
            picks.append(rows[row["id"]])
    return picks, table


def rank(batch: Batch, prefs: Preferences, choices: list[ModelChoice], past: list[Issue], trace: Path):
    def check(answer: RankAnswer):
        missing = {c.id for c in batch.candidates} - {s.id for s in answer.scores}
        # A stray omission is harmless. Many mean the model gave up part way.
        if len(missing) > len(batch.candidates) * 0.1:
            raise ValueError(f"These candidate ids have no score: {', '.join(sorted(missing))}")

    answer, model = ask("rank", choices, load_prompt("rank"), {
        "date": str(batch.date), "reader": prefs.editorial_profile,
        "already_covered": [{"date": str(i.date), "title": s.title} for i in past[-7:] for s in i.brief],
        "candidates": for_model(batch.candidates, 900)}, RankAnswer, trace, check)
    picks, table = choose(batch, answer, prefs)
    save_json(trace / "scores.json", table)
    if not picks:
        raise EngineError("No story reached the minimum score today")
    return picks, table, model


def write(picks: list[Candidate], prefs: Preferences, choices: list[ModelChoice], trace: Path):
    wanted = [p.id for p in picks]

    def check(answer: WriteAnswer):
        if sorted(i.id for i in answer.items) != sorted(wanted):
            raise ValueError(f"Return exactly one item for each of these ids: {', '.join(wanted)}")
        for item in answer.items:
            if not set(item.topics) & set(prefs.topics):
                raise ValueError(f"{item.id}: topics must come from {', '.join(prefs.topics)}")

    answer, model = ask("write", choices, load_prompt("write"), {
        "reader": prefs.editorial_profile, "topics": prefs.topics, "stories": for_model(picks, 4000)},
        WriteAnswer, trace, check)
    drafts = {i.id: i for i in answer.items}
    stories = []
    for pick in picks:  # our order, link, publisher and date; only the wording is the model's
        draft = drafts[pick.id]
        kind = "Watch" if pick.video else "Read" if draft.type == "Watch" else draft.type
        day = f"{pick.published:%b} {pick.published.day}"
        stories.append(Story(source=pick.source, publisher=pick.publisher, type=kind, url=pick.url,
                             title=clip(draft.title, 140), detail=clip(draft.detail, 240),
                             meta=day if pick.date_is_exact else f"Seen {day}",
                             topics=[t for t in prefs.topics if t in draft.topics]))
    return stories, model


def week_of_evidence(batch: Batch, past: list[Issue], table: list[dict]) -> list[Candidate]:
    """Stories already published this week, plus today's stronger candidates."""
    first = batch.date - timedelta(days=6)
    out, seen = [], set()
    useful = [r["id"] for r in table if r["eligible"]][:30]
    today = {c.id: c for c in batch.candidates}
    for row in [today[i] for i in useful if today[i].published >= first]:
        seen.add(canonical_url(row.url))
        out.append(row)
    for issue in reversed(past):
        if issue.date < first:
            break
        for story in issue.brief:
            if canonical_url(story.url) not in seen:
                seen.add(canonical_url(story.url))
                out.append(Candidate(id=f"p{len(out):02d}", source=story.source, publisher=story.publisher,
                                     title=story.title, url=story.url, published=issue.date, excerpt=story.detail))
    return out


def trends(batch: Batch, prefs: Preferences, choices: list[ModelChoice], past: list[Issue],
           table: list[dict], trace: Path) -> tuple[list[Trend], str]:
    evidence = {c.id: c for c in week_of_evidence(batch, past, table)}
    if len(evidence) < 2:
        return [], "not needed"
    answer, model = ask("trends", choices, load_prompt("trends"), {
        "week_ending": str(batch.date), "reader": prefs.editorial_profile,
        "evidence": for_model(list(evidence.values()), 500)}, TrendsAnswer, trace)
    out = []
    for draft in answer.trends[:4]:
        links = [evidence[i] for i in dict.fromkeys(draft.evidence_ids) if i in evidence][:3]
        if len(links) >= 2:  # a trend whose evidence we cannot match is dropped, not published
            out.append(Trend(title=clip(draft.title, 110), detail=clip(draft.detail, 320), watch=clip(draft.watch, 200),
                             evidence=[Evidence(label=f"{clip(c.publisher, 45)} · {c.published:%b} {c.published.day}",
                                                url=c.url) for c in links]))
    return out, model


def edit(batch: Batch, prefs: Preferences, models: dict[str, list[ModelChoice]], past: list[Issue],
         trace: Path, log=print) -> tuple[Issue, list[dict]]:
    log(f"Ranking {len(batch.candidates)} stories")
    picks, table, ranked_by = rank(batch, prefs, models["rank"], past, trace)
    log(f"Writing {len(picks)} stories")
    stories, written_by = write(picks, prefs, models["write"], trace)
    log("Looking for weekly trends")
    try:
        found, trends_by = trends(batch, prefs, models["trends"], past, table, trace)
    except EngineError as error:  # the brief is worth having without the side column
        log(f"  Continuing without trends: {error}")
        found, trends_by = [], "failed"
    failed = {}
    for status in batch.statuses:
        failed.setdefault(status.source, []).append(not status.ok)
    issue = Issue(date=batch.date, brief=stories, weekly_trends=found,
                  written_by={"rank": ranked_by, "write": written_by, "trends": trends_by},
                  unreachable=[source for source, bad in failed.items() if all(bad)])
    save_json(trace / "issue.json", issue)
    return issue, table


def load_issues(folder: Path, before: date | None = None) -> list[Issue]:
    """Saved editions, oldest first."""
    out = []
    for path in sorted(folder.glob("20??-??-??.json")):
        try:
            issue = Issue.model_validate_json(path.read_text(encoding="utf-8"))
        except ValueError as error:
            print(f"Skipping unreadable edition {path.name}: {str(error)[:120]}")
            continue
        if before is None or issue.date < before:
            out.append(issue)
    return out
