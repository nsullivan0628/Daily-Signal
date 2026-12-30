"""Turn saved editions into a plain website: self-contained pages that open without a server."""
from __future__ import annotations

import base64
import hashlib
from datetime import date, timedelta
from functools import cache
from html import escape
from pathlib import Path

from .config import WEB, Preferences, Source
from .models import Issue, Story, Trend, write_text

NAME = "Daily Signal"


def day(value: date, year=True) -> str:
    return f"{value:%b} {value.day}" + (f", {value.year}" if year else "")


def link(url: str, label: str, attributes="") -> str:
    return f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer"{attributes}>{escape(label)}</a>'


@cache
def logo(source: str) -> str:
    path = WEB / "logos" / f"{source}.png"
    if not path.exists():
        return ""
    data = base64.b64encode(path.read_bytes()).decode()
    return f'<img alt="" width="18" height="18" src="data:image/png;base64,{data}">'


def story_row(story: Story, homes: dict[str, str]) -> str:
    home = homes.get(story.source)
    publisher = link(home, story.publisher) if home else f"<span>{escape(story.publisher)}</span>"
    meta = f'<span class="brief-date">{escape(story.meta)}</span>' if story.meta else ""
    return (f'<article class="brief-row" data-topics="{escape(" ".join(story.topics))}"><div class="brief-title"><h3>'
            f'<span class="kind kind-{story.type.lower()}">{story.type}</span> {link(story.url, story.title)}</h3></div>'
            f'<p class="brief-detail">{escape(story.detail)}</p>'
            f'<div class="brief-source"><span class="publisher">{logo(story.source)}{publisher}</span>{meta}</div></article>')


def trend_row(trend: Trend) -> str:
    evidence = "".join(link(e.url, e.label) for e in trend.evidence)
    return (f'<details class="trend-row"><summary><h3>{escape(trend.title)}</h3></summary><div class="trend-detail">'
            f'<p>{escape(trend.detail)}</p><p class="trend-watch"><strong>Watch:</strong> {escape(trend.watch)}</p>'
            f'<div class="evidence" aria-label="Supporting evidence">{evidence}</div></div></details>')


def sidebar(sources: list[Source], issue: Issue | None) -> str:
    featured = {s.source for s in issue.brief} & {s.id for s in sources} if issue else set()
    down = set(issue.unreachable) if issue else set()
    rows = []
    for s in sources:
        classes = "watch-row" + " featured" * (s.id in featured) + " unreachable" * (s.id in down)
        mark = ('<span class="featured-dot" title="Featured in this issue"></span>' if s.id in featured else
                '<span class="watch-note" title="This source could not be read for this issue">not read</span>'
                if s.id in down else "")
        icon = logo(s.id) or f'<span class="watch-placeholder" aria-hidden="true">{escape(s.name[0])}</span>'
        rows.append(f'<a class="{classes}" href="{escape(s.homepage)}" target="_blank" rel="noopener noreferrer">'
                    f'<span class="source-icon">{icon}</span><span class="source-name">{escape(s.name)}</span>{mark}</a>')
    legend = ('<p class="rail-legend"><span class="featured-dot" aria-hidden="true"></span> Featured in this issue</p>'
              if featured else "")
    return (f'<aside class="rail" aria-label="Sources"><div class="rail-heading"><h2>Sources I’m watching</h2>'
            f'<span class="rail-count">{len(sources)}</span></div>'
            f'<nav class="watch-list" aria-label="Source websites">{"".join(rows)}</nav>{legend}</aside>')


def page(kind: str, issue: Issue | None, dates: list[date], sources: list[Source], prefs: Preferences,
         problem: str = "") -> str:
    """kind is latest, issue or archive. Dates are newest first."""
    up = "../" if kind == "issue" else ""
    current = issue.date if issue and kind == "issue" else None

    def date_link(d: date) -> str:
        here = ' aria-current="page"' if d == current else ""
        latest = " <small>Latest</small>" if d == dates[0] else ""
        return f'<a data-keep-topic href="{up}issues/{d}.html"{here}>{day(d)}{latest}</a>'

    past = "".join(map(date_link, dates))
    here = {k: ' aria-current="page"' if k == kind else "" for k in ("latest", "archive")}
    label = {"latest": "Today", "archive": "Archive", "issue": day(issue.date) if issue else ""}[kind]
    topics = "" if kind == "archive" or not issue else (
        '<details class="nav-menu" name="nav"><summary><span class="control-label">Topics</span>'
        '<span class="control-value" id="topic-name">All topics</span></summary><div class="dropdown">'
        '<button data-topic="">All topics</button>'
        + "".join(f'<button data-topic="{escape(k)}">{escape(v)}</button>' for k, v in prefs.topics.items())
        + "</div></details>")
    header = (
        f'<header class="topbar"><a class="brand" href="{up}index.html">{NAME}<span class="brand-dot"></span></a>'
        '<nav class="header-controls" aria-label="Browse"><details class="nav-menu" name="nav"><summary>'
        f'<span class="control-label">Issues</span><span class="control-value">{escape(label)}</span></summary>'
        f'<div class="dropdown"><a data-keep-topic href="{up}index.html"{here["latest"]}>Today <small>Latest issue</small></a>'
        f'<a href="{up}archive.html"{here["archive"]}>Archive <small>All editions</small></a></div></details>{topics}'
        '<details class="nav-menu past-menu" name="nav"><summary><span class="control-value">Past issues</span>'
        f'<span class="control-count">{len(dates)}</span></summary><div class="dropdown date-dropdown">{past}</div>'
        '</details></nav></header>')

    notice = ""
    if kind == "latest":
        if dates:
            notice = (f'<p class="notice" id="late" hidden data-latest="{dates[0]}" data-hour="{prefs.publish_hour + 1}">'
                      f'Today’s edition is not here yet. This is the one from {day(dates[0])}.</p>')
        if problem:
            notice += f'<p class="notice"><strong>The last update did not finish.</strong> {escape(problem)}</p>'

    if kind == "archive":
        content = (f'<div class="archive-page"><h1>Archive</h1><p class="lede">All editions, newest first.</p>'
                   f'<div class="archive-list">{past}</div></div>')
    elif issue is None:
        content = f'<h1>{NAME}</h1>{notice}<p class="lede">No editions yet. Run <code>uv run daily-signal run</code>.</p>'
    else:
        homes = {s.id: s.homepage for s in sources}
        count = len(issue.brief)
        trends = "".join(map(trend_row, issue.weekly_trends)) or '<p class="empty">No clear trend this week.</p>'
        names = {s.id: s.name for s in sources}
        missed = ", ".join(names.get(s, s) for s in issue.unreachable)
        writers = ", ".join(dict.fromkeys(m.split("/")[-1] for m in issue.written_by.values() if "/" in m))
        colophon = " ".join(filter(None, [f"Written by {writers}." if writers else "",
                                          f"Could not read: {missed}." if missed else ""]))
        content = (
            f'<h1 class="sr-only">{NAME}</h1><p class="kicker">{"From the archive" if kind == "issue" else "Latest issue"}'
            f' <span>·</span> <time datetime="{issue.date}">{issue.date:%A}, {day(issue.date)}</time></p>{notice}'
            '<div class="edition-columns"><section class="brief-section" aria-labelledby="brief-heading">'
            f'<div class="section-head"><h2 id="brief-heading">Today’s Brief</h2><span id="story-count">{count} '
            f'{"story" if count == 1 else "stories"}</span></div><div class="brief-list">'
            f'{"".join(story_row(s, homes) for s in issue.brief)}'
            '<p class="empty" id="no-stories" hidden>No stories on this topic in this issue.</p></div></section>'
            '<section class="trends-section" aria-labelledby="trends-heading"><div class="section-head">'
            '<h2 id="trends-heading">Weekly trends to watch</h2>'
            f'<span>{day(issue.date - timedelta(days=6), False)} – {day(issue.date, False)}</span></div>'
            f'<div class="trends">{trends}</div></section></div>'
            + (f'<footer class="colophon">{escape(colophon)}</footer>' if colophon else ""))

    css = (WEB / "style.css").read_text(encoding="utf-8")
    script = (WEB / "script.js").read_text(encoding="utf-8")
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    policy = (f"default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'sha256-{digest}'; "
              "base-uri 'none'; form-action 'none'")
    title = {"archive": "Archive"}.get(kind) or (day(issue.date) if issue else "Welcome")
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{policy}">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
            f'<meta name="referrer" content="no-referrer"><title>{NAME} · {title}</title><style>{css}</style></head>'
            f'<body>{header}{sidebar(sources, issue)}<main>{content}</main><script>{script}</script></body></html>')


def build(issues: list[Issue], sources: list[Source], prefs: Preferences, out: Path, problem: str = "") -> Path:
    newest = sorted(issues, key=lambda i: i.date, reverse=True)
    dates = [i.date for i in newest]
    for issue in newest:
        write_text(out / "issues" / f"{issue.date}.html", page("issue", issue, dates, sources, prefs))
    write_text(out / "archive.html", page("archive", None, dates, sources, prefs))
    home = out / "index.html"
    write_text(home, page("latest", newest[0] if newest else None, dates, sources, prefs, problem))
    return home
