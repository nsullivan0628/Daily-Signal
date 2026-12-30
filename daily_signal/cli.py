"""The `daily-signal` command."""
from __future__ import annotations

import argparse
import fcntl
import sys
import tempfile
import webbrowser
from datetime import date, datetime
from pathlib import Path

from . import publish, site
from .collect import collect
from .config import BUILD, DATA, ROOT, STEPS, load_models, load_preferences, load_sources
from .editor import edit, load_issues
from .engines import ask, login_status
from .models import Batch, Issue, Record, canonical_url, clip, load_json, save_json

ISSUES, CANDIDATES, RUNS = DATA / "issues", DATA / "candidates", DATA / "runs"


def say(text: str) -> None:
    print(text, flush=True)


def rebuild(problem: str = "") -> Path:
    return site.build(load_issues(ISSUES), load_sources(), load_preferences(), BUILD, problem)


def put_online(prefs) -> str:
    """Rebuild, and publish if the settings say so. Returns the address to open."""
    if prefs.publish_to == "none":
        return rebuild().as_uri()
    say("Publishing")
    return publish.publish(ISSUES, rebuild) or rebuild().as_uri()


def new_trace(day: date) -> Path:
    path = RUNS / str(day) / datetime.now().strftime("%H%M%S")
    path.mkdir(parents=True, exist_ok=True)
    return path


def show_scores(table: list[dict]) -> None:
    say("\nScore  Decision                     Story")
    for row in table[:25]:
        say(f"{row['total']:5.2f}  {row['decision']:<27}  {row['publisher']}: {clip(row['title'], 80)}")


def gather(prefs, day: date) -> Batch:
    past = load_issues(ISSUES, before=day)
    say(f"Reading sources for {day}")
    batch = collect(load_sources(), prefs, day, {canonical_url(s.url) for i in past for s in i.brief})
    save_json(CANDIDATES / f"{day}.json", batch)
    bad = [s for s in batch.statuses if not s.ok]
    say(f"  {len(batch.candidates)} new stories; {len(batch.statuses) - len(bad)} of {len(batch.statuses)} feeds read")
    for status in bad:
        say(f"  not read: {status.source} ({status.url}): {status.note}")
    if not batch.candidates:
        raise RuntimeError("No new stories could be collected. Check the internet connection, or run `daily-signal sources`.")
    return batch


def run(args) -> None:
    prefs = load_preferences()
    day = args.date or prefs.now().date()
    target = ISSUES / f"{day}.json"
    if args.if_due and prefs.now().hour < prefs.publish_hour:
        return say("Too early for today's edition.")
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / "run.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return say("Another run is in progress.")
        if target.exists() and not args.force:
            # Publishing again is harmless, and repairs a run that was cut off after writing.
            return say(f"The {day} edition exists already: {put_online(prefs)}\nUse --force to replace it.")
        try:
            models = load_models(args.engine)
            batch = gather(prefs, day)
            issue, table = edit(batch, prefs, models, load_issues(ISSUES, before=day), new_trace(day), say)
        except Exception as error:
            rebuild(f"{datetime.now():%b %d, %H:%M}: {clip(str(error), 400)}")
            raise
        if target.exists():
            target.replace(target.with_suffix(".previous.json"))
        save_json(target, issue)
        address = put_online(prefs)
    show_scores(table)
    say(f"\nReady: {address}")


def replay(args) -> None:
    """Re-run the model steps on a saved day, to compare prompts, weights or models."""
    prefs = load_preferences()
    path = args.candidates or max(CANDIDATES.glob("*.json"), default=None)
    if not path:
        raise RuntimeError("No saved day yet. Run `daily-signal collect` first.")
    batch = Batch.model_validate(load_json(path))
    trace = new_trace(batch.date)
    issue, table = edit(batch, prefs, load_models(args.engine), load_issues(ISSUES, before=batch.date), trace, say)
    show_scores(table)
    say("")
    for story in issue.brief:
        say(f"[{story.type}] {story.title}\n    {story.detail}")
    for trend in issue.weekly_trends:
        say(f"[Trend] {trend.title}\n    {trend.detail}")
    say(f"\nNothing was published. Prompts, answers and scores: {trace}")


def collect_only(args) -> None:
    prefs = load_preferences()
    for c in gather(prefs, args.date or prefs.now().date()).candidates:
        say(f"{c.id}  {c.published}  {c.publisher}: {clip(c.title, 90)}")


def sources(args) -> None:
    prefs = load_preferences()
    batch = collect(load_sources(), prefs, prefs.now().date())
    for s in batch.statuses:
        say(f"{'ok  ' if s.ok else 'FAIL'} {s.source:<20} {s.found:>3} recent  {s.url}" + (f"  ({s.note})" if s.note else ""))


def demo(args) -> None:
    out = BUILD / "demo"
    prefs, issues = load_preferences(), [Issue.model_validate(i) for i in load_json(ROOT / "fixtures/issues.json")]
    home = site.build(issues, load_sources(), prefs, out)
    say(f"Sample site: {home.as_uri()}")
    if args.open:
        webbrowser.open(home.as_uri())


def doctor(args) -> None:
    ok = True

    def report(good, text):
        nonlocal ok
        ok = ok and good
        say(("ok    " if good else "FIX   ") + text)

    prefs = load_preferences()
    report(True, f"config/preferences.yaml ({'with' if (ROOT / 'config/preferences.local.yaml').exists() else 'no'} local changes)")
    report(True, f"config/sources.yaml ({len(load_sources())} sources)")
    models = load_models()
    logins = {}
    for step in STEPS:
        for choice in models[step]:
            logins.setdefault(choice.engine, login_status(choice.engine))
        ready = [str(c) for c in models[step] if logins[c.engine][0]]
        report(bool(ready), f"{step}: " + (" then ".join(ready) if ready else "no signed-in engine for this step"))
    for engine, (good, text) in logins.items():
        say(f"      {engine}: {text}")
    if prefs.publish_to == "github-pages":
        try:
            publish.check_access()
            report(True, f"can publish to {publish.address(publish.remote())}")
        except publish.PublishError as error:
            report(False, f"cannot push to GitHub from this computer: {error}")
    if args.live:
        class Ping(Record):
            word: str
        with tempfile.TemporaryDirectory() as folder:
            for choice in {str(c): c for step in STEPS for c in models[step] if logins[c.engine][0]}.values():
                try:
                    ask("ping", [choice], "Return the word ready.", {}, Ping, Path(folder), log=lambda _: None)
                    report(True, f"{choice} answered")
                except Exception as error:
                    report(False, clip(str(error), 300))
    say(f"      edition day starts at {prefs.publish_hour}:00 {prefs.timezone}")
    if not ok:
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(prog="daily-signal", description="Your daily AI engineering briefing.")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, function, text):
        sub = commands.add_parser(name, help=text)
        sub.set_defaults(function=function)
        return sub

    engine = {"choices": ["claude", "chatgpt"], "help": "use only this subscription, for this run"}
    sub = add("run", run, "make today's edition and publish it")
    sub.add_argument("--date", type=date.fromisoformat)
    sub.add_argument("--engine", **engine)
    sub.add_argument("--force", action="store_true", help="replace an edition that exists")
    sub.add_argument("--if-due", action="store_true", help="do nothing before publish_hour (used by the schedule)")
    sub = add("replay", replay, "re-run the prompts on a saved day without publishing")
    sub.add_argument("candidates", nargs="?", type=Path)
    sub.add_argument("--engine", **engine)
    sub = add("collect", collect_only, "read the sources and list today's stories; no model is used")
    sub.add_argument("--date", type=date.fromisoformat)
    add("sources", sources, "test every source")
    add("publish", lambda _: say(put_online(load_preferences())), "publish the saved editions again")
    add("build", lambda _: say(rebuild().as_uri()), "rebuild the site from saved editions")
    add("open", lambda _: webbrowser.open(rebuild().as_uri()), "open the site in your browser")
    sub = add("demo", demo, "build a sample site from made-up stories")
    sub.add_argument("--open", action="store_true")
    sub = add("doctor", doctor, "check settings and sign-ins")
    sub.add_argument("--live", action="store_true", help="also send one tiny request to each model")
    args = parser.parse_args()
    try:
        args.function(args)
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as error:
        print(f"\nStopped: {error}", file=sys.stderr)
        sys.exit(1)
