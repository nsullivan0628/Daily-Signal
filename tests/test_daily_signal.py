"""Offline tests: no network and no model. The two subscription commands are replaced by small fakes."""
import json
import os
import stat
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import httpx

from daily_signal import cli, config, editor, engines, publish, site
from daily_signal.collect import Page, collect, merge, parse_date, parse_feed
from daily_signal.config import Endpoint, ModelChoice, Source, load_models, load_preferences, load_sources
from daily_signal.models import (Batch, Candidate, Issue, RankAnswer, Score, SourceStatus, TrendsAnswer, WriteAnswer,
                                 canonical_url, clip, load_json)

DENVER = ZoneInfo("America/Denver")
DAY = date(2026, 1, 15)
FIXTURE = [Issue.model_validate(i) for i in load_json(config.ROOT / "fixtures/issues.json")]


def candidate(n, **changes):
    return Candidate(**{"id": f"c{n:02d}", "source": "other", "publisher": f"Pub {n}", "title": f"Title {n}",
                        "url": f"https://example.com/{n}", "published": DAY, "excerpt": f"Text {n}"} | changes)


def score(n, value=8, **changes):
    return Score(**{"id": f"c{n:02d}", "relevance": value, "usefulness": value, "novelty": value, "significance": value,
                    "story": f"story {n}", "eligible": True, "reason": "r"} | changes)


def source(kind="feed", url="https://example.com/feed", **extra):
    return Source(id="example", name="Example", homepage="https://example.com/",
                  endpoints=[Endpoint(kind=kind, url=url, **extra)])


class Collecting(unittest.TestCase):
    def setUp(self):
        self.prefs = load_preferences()

    def gather(self, sources, pages, covered=()):
        calls = []

        def answer(request):
            calls.append(str(request.url))
            reply = pages.get(str(request.url), 404)
            reply = reply.pop(0) if isinstance(reply, list) else reply
            if isinstance(reply, int):
                return httpx.Response(reply)
            if isinstance(reply, tuple):
                return httpx.Response(302, headers={"location": reply[0]})
            return httpx.Response(200, text=reply)
        client = httpx.Client(transport=httpx.MockTransport(answer))
        with mock.patch("daily_signal.collect.time.sleep"):
            return collect(sources, self.prefs, DAY, set(covered), client, check=lambda url: None), calls

    def test_dates_are_the_readers_day(self):
        self.assertEqual(parse_date("2026-01-16T03:00:00Z", DENVER), DAY)
        self.assertEqual(parse_date("2026-01-15T00:00:00Z", DENVER), DAY)  # only a day was given
        self.assertEqual(parse_date("Thu, 15 Jan 2026 18:00:00 GMT", DENVER), DAY)
        self.assertEqual(parse_date("Jan 15, 2026", DENVER), DAY)
        self.assertIsNone(parse_date("soon", DENVER))

    def test_same_page_has_one_address(self):
        same = [("https://youtu.be/abc?t=5", "https://www.youtube.com/watch?v=abc&utm_source=x"),
                ("https://arxiv.org/pdf/2601.00001v2", "https://arxiv.org/abs/2601.00001"),
                ("https://example.com/a/", "https://www.example.com/a?ref=hn")]
        for a, b in same:
            self.assertEqual(canonical_url(a), canonical_url(b))

    def test_atom_prefers_published_over_updated(self):
        xml = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>A</title><updated>2026-01-15T12:00:00Z</updated>
        <published>2026-01-02T12:00:00Z</published><link href="https://example.com/a"/><summary>text</summary></entry></feed>"""
        rows = parse_feed(xml, source(), source().endpoints[0], DENVER)
        self.assertEqual(rows[0].published, date(2026, 1, 2))

    def test_page_date_from_visible_text(self):
        page = Page(b"<title>T</title><body><h1>T</h1><div>Jan 14, 2026</div><p>" + b"words " * 20 + b"</p>",
                    "https://example.com/x", DENVER)
        self.assertEqual((page.title, page.published), ("T", date(2026, 1, 14)))
        self.assertIn("words words", page.text)

    def test_redirects_retries_and_one_broken_source(self):
        feed = ("<rss><channel><item><title>New</title><link>https://example.com/new</link>"
                "<pubDate>Thu, 15 Jan 2026 18:00:00 GMT</pubDate><description>Body</description></item></channel></rss>")
        broken = source(url="https://broken.example/feed").model_copy(update={"id": "broken"})
        batch, calls = self.gather([source(), broken], {"https://example.com/feed": ("https://new.example/feed",),
                                                       "https://new.example/feed": [503, feed]})
        self.assertEqual([c.title for c in batch.candidates], ["New"])
        self.assertEqual(calls.count("https://new.example/feed"), 2)
        self.assertEqual({s.source: s.ok for s in batch.statuses}, {"example": True, "broken": False})

    def test_headline_only_feed_is_filled_in_from_the_article(self):
        feed = ("<rss><channel><item><title>New</title><link>https://example.com/new</link>"
                "<pubDate>Thu, 15 Jan 2026 18:00:00 GMT</pubDate></item></channel></rss>")
        batch, _ = self.gather([source()], {"https://example.com/feed": feed,
                                            "https://example.com/new": "<title>New</title><p>" + "detail " * 40})
        self.assertIn("detail detail", batch.candidates[0].excerpt)

    def test_listing_opens_articles(self):
        article = '<title>Post</title><meta property="article:published_time" content="2026-01-14T15:00:00Z"><p>' + "body " * 30
        batch, _ = self.gather([source("listing", "https://example.com/news", pattern="^/news/[^/]+$")],
                               {"https://example.com/news": '<a href="/news/a">A</a><a href="/about">x</a><a href="/news/b">B</a>',
                                "https://example.com/news/a": article})
        self.assertEqual([c.title for c in batch.candidates], ["Post"])
        self.assertIn("1 did not open", batch.statuses[0].note)

    def test_empty_listing_is_reported_not_hidden(self):
        batch, _ = self.gather([source("listing", "https://example.com/news", pattern="^/news/")],
                               {"https://example.com/news": "<p>Please enable JavaScript"})
        self.assertFalse(batch.statuses[0].ok)

    def test_hacker_news_credits_the_publisher(self):
        item = {"title": "A new agent harness", "url": "https://blog.example/post", "time": 1768500000}
        hn = source("hn", "https://hacker-news.firebaseio.com/v0/topstories.json")
        batch, _ = self.gather([hn], {hn.endpoints[0].url: "[1]", "https://hacker-news.firebaseio.com/v0/item/1.json": json.dumps(item),
                                      "https://blog.example/post": '<title>Harness</title><meta property="og:site_name" content="Some Blog"><p>' + "body " * 30})
        self.assertEqual((batch.candidates[0].publisher, batch.candidates[0].date_is_exact), ("Some Blog", False))

    def test_merge_drops_repeats_and_past_stories(self):
        rows = [candidate(1), candidate(2, url="https://example.com/1?utm_source=x"), candidate(3), candidate(4)]
        kept = merge(rows, {canonical_url("https://example.com/3")}, 10)
        self.assertEqual([(c.id, c.title) for c in kept], [("c01", "Title 1"), ("c02", "Title 4")])

    def test_private_addresses_are_refused(self):
        from daily_signal.collect import check_public
        for url in ("https://127.0.0.1/", "https://192.168.1.1/", "https://localhost/", "http://example.com/"):
            with self.assertRaises(ValueError):
                check_public(url)


class Editing(unittest.TestCase):
    def setUp(self):
        self.prefs = load_preferences().model_copy(update={"edition_size": 2})

    def test_choose(self):
        batch = Batch(date=DAY, candidates=[candidate(n) for n in range(1, 7)])
        answer = RankAnswer(scores=[score(1, 7), score(2, 9), score(3, 9, story="Story 2!"), score(4, 10, eligible=False),
                                    score(5, 3), score(6, 6), score(99, 10)])
        picks, table = editor.choose(batch, answer, self.prefs)
        self.assertEqual([p.id for p in picks], ["c02", "c01"])
        self.assertEqual({r["id"]: r["decision"] for r in table},
                         {"c01": "picked", "c02": "picked", "c03": "same story as a higher pick", "c04": "not eligible",
                          "c05": "below minimum score", "c06": "edition full"})

    def test_links_dates_and_publishers_never_come_from_the_model(self):
        batch = Batch(date=DAY, candidates=[candidate(1), candidate(2, video=True)],
                      statuses=[SourceStatus(source="a", url="x", ok=False), SourceStatus(source="b", url="x", ok=False),
                                SourceStatus(source="b", url="y", ok=True)])
        answers = {
            "rank": RankAnswer(scores=[score(1), score(2, 7)]),
            "write": WriteAnswer(items=[
                {"id": "c02", "title": "Two", "detail": "d " * 300, "type": "Read", "topics": ["evals", "bogus"]},
                {"id": "c01", "title": "One", "detail": "d", "type": "Watch", "topics": ["coding"]}]),
            "trends": TrendsAnswer(trends=[
                {"title": "Real", "detail": "d", "watch": "w", "evidence_ids": ["c01", "c02"]},
                {"title": "Invented", "detail": "d", "watch": "w", "evidence_ids": ["c01", "zzz"]}])}

        def fake(step, choices, system, data, kind, trace, check=lambda _: None, log=None):
            check(answers[step])
            return answers[step], "claude/x"
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(editor, "ask", fake):
            issue, _ = editor.edit(batch, self.prefs, load_models(), [], Path(folder), lambda _: None)
        self.assertEqual([(s.title, s.url, s.type, s.meta) for s in issue.brief],
                         [("One", "https://example.com/1", "Read", "Jan 15"), ("Two", "https://example.com/2", "Watch", "Jan 15")])
        self.assertLessEqual(len(issue.brief[1].detail), 240)
        self.assertEqual(issue.brief[1].topics, ["evals"])
        self.assertEqual([t.title for t in issue.weekly_trends], ["Real"])
        self.assertEqual(issue.unreachable, ["a"])

    def test_clip(self):
        self.assertEqual(clip("one two three", 9), "one two…")


FAKE = """#!{python}
import json, os, pathlib, sys
here = pathlib.Path(__file__).parent
args, text = sys.argv[1:], sys.stdin.read()
name = pathlib.Path(__file__).name
log = here / (name + ".calls")
calls = json.loads(log.read_text()) if log.exists() else []
calls.append({{"args": args, "input": text, "keys": [k for k in os.environ if k.endswith("API_KEY")]}})
log.write_text(json.dumps(calls))
reply = json.loads((here / (name + ".replies")).read_text())[len(calls) - 1]
if reply is None:
    print("usage limit reached", file=sys.stderr); sys.exit(1)
if name == "claude":
    print(json.dumps({{"is_error": False, "structured_output": reply, "usage": {{"output_tokens": 5}}}}))
else:
    pathlib.Path(args[args.index("--output-last-message") + 1]).write_text(json.dumps(reply))
    print(json.dumps({{"type": "turn.completed", "usage": {{"output_tokens": 7}}}}))
"""


class Engines(unittest.TestCase):
    CHOICES = [ModelChoice(engine="claude", model="sonnet", effort="low"), ModelChoice(engine="chatgpt", model="gpt-x")]
    GOOD = {"trends": []}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bin = Path(folder.name)

    def ask(self, **replies):
        for name, answers in replies.items():
            (self.bin / name).write_text(FAKE.format(python=sys.executable))
            (self.bin / name).chmod(stat.S_IRWXU)
            (self.bin / f"{name}.replies").write_text(json.dumps(answers))
        with mock.patch.dict(os.environ, {"PATH": str(self.bin), "ANTHROPIC_API_KEY": "k", "OPENAI_API_KEY": "k"}):
            return engines.ask("trends", self.CHOICES, "SYSTEM", {"n": 1}, TrendsAnswer, self.bin / "trace", log=lambda _: None)

    def calls(self, name):
        return json.loads((self.bin / f"{name}.calls").read_text())

    def test_claude_answers_without_api_keys_or_tools(self):
        _, model = self.ask(claude=[self.GOOD])
        call = self.calls("claude")[0]
        self.assertEqual((model, call["keys"]), ("claude/sonnet", []))
        self.assertEqual(call["args"][call["args"].index("--tools") + 1], "")

    def test_bad_answer_is_returned_with_the_reason(self):
        self.ask(claude=[{"trends": "no"}, self.GOOD])
        self.assertIn("previous answer was rejected", self.calls("claude")[1]["input"])

    def test_usage_limit_moves_to_the_other_subscription(self):
        _, model = self.ask(claude=[None], codex=[self.GOOD])
        self.assertEqual(model, "chatgpt/gpt-x")
        self.assertIn("SYSTEM", self.calls("codex")[0]["input"])
        attempts = load_json(self.bin / "trace/trends.attempts.json")
        self.assertIn("usage limit", attempts[0]["problem"])

    def test_everything_failing_says_why(self):
        with self.assertRaisesRegex(engines.EngineError, "usage limit.*codex.*not installed"):
            self.ask(claude=[None])

    def test_schema_is_strict_and_keeps_field_names(self):
        schema = engines.answer_schema(TrendsAnswer)
        trend = schema["$defs"]["TrendDraft"]
        self.assertEqual(trend["required"], ["title", "detail", "watch", "evidence_ids"])
        self.assertFalse(trend["additionalProperties"])
        self.assertNotIn("minLength", json.dumps(schema))


class Site(unittest.TestCase):
    def test_pages(self):
        issue = FIXTURE[-1].model_copy(deep=True)
        issue.brief[0].title = "<script>alert(1)</script>"
        with tempfile.TemporaryDirectory() as folder:
            home = site.build([FIXTURE[0], issue], load_sources(), load_preferences(), Path(folder), "It <broke>")
            html = home.read_text()
            self.assertEqual({p.name for p in Path(folder, "issues").iterdir()}, {"2026-01-14.html", "2026-01-15.html"})
        self.assertNotIn("<script>alert", html)
        self.assertIn("It &lt;broke&gt;", html)
        self.assertEqual(html.count('<article class="brief-row"'), 5)
        self.assertEqual(html.count('<a class="watch-row'), 20)
        self.assertIn('data-latest="2026-01-15"', html)


class Running(unittest.TestCase):
    """The whole command, with fake sources and a fake model."""

    def test_publishes_once_and_keeps_the_site_up_when_a_run_fails(self):
        batch = Batch(date=DAY, candidates=[candidate(1)])
        issue = FIXTURE[-1]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            places = dict(DATA=root / "data", ISSUES=root / "data/issues", CANDIDATES=root / "data/candidates",
                          RUNS=root / "data/runs", BUILD=root / "build")
            prefs = load_preferences().model_copy(update={"publish_to": "none"})
            args = mock.Mock(date=DAY, engine=None, force=False, if_due=False)
            with mock.patch.multiple(cli, **places), mock.patch.object(cli, "collect", return_value=batch), \
                    mock.patch.object(cli, "say"), mock.patch.object(cli, "load_preferences", return_value=prefs), \
                    mock.patch.object(cli, "edit", return_value=(issue, [])) as edit:
                cli.run(args)
                cli.run(args)
                self.assertEqual(edit.call_count, 1)
                args.date, edit.side_effect = date(2026, 1, 16), RuntimeError("both plans are out of usage")
                with self.assertRaises(RuntimeError):
                    cli.run(args)
            html = (root / "build/index.html").read_text()
            self.assertIn("both plans are out of usage", html)
            self.assertIn("Harness 2.0", html)


class Publishing(unittest.TestCase):
    def test_pushes_only_the_site_and_restores_missing_editions(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            online = root / "online.git"
            publish.git("init", "--quiet", "--bare", str(online), cwd=root)

            def go(computer, issue=None):
                issues = root / computer / "data/issues"
                if issue:
                    cli.save_json(issues / f"{issue.date}.json", issue)
                build = lambda: site.build(editor.load_issues(issues), load_sources(), load_preferences(), root / computer / "build")
                publish.publish(issues, build, str(online))
                return issues
            go("old", FIXTURE[0])
            (root / "old/data/run.log").write_text("private")
            restored = go("new", FIXTURE[1])  # a new computer that has never seen the first edition
            go("new")  # nothing changed, so nothing is pushed
            self.assertEqual(len(list(restored.iterdir())), 2)
            files = publish.git("ls-tree", "-r", "--name-only", "gh-pages", cwd=online).splitlines()
            self.assertEqual(files, [".nojekyll", "archive.html", "editions/2026-01-14.json", "editions/2026-01-15.json",
                                     "index.html", "issues/2026-01-14.html", "issues/2026-01-15.html"])
            self.assertEqual(publish.git("rev-list", "--count", "gh-pages", cwd=online), "2")

    def test_address(self):
        for url in ("https://github.com/Someone/My-News.git", "git@github.com:Someone/My-News.git", "https://github.com/Someone/My-News"):
            self.assertEqual(publish.address(url), "https://someone.github.io/My-News/")


class Settings(unittest.TestCase):
    def test_shipped_files_are_valid(self):
        for engine in (None, "claude", "chatgpt"):
            self.assertEqual(set(load_models(engine)), {"rank", "write", "trends"})
        self.assertEqual(len(load_sources()), 20)
        for step in config.STEPS:
            self.assertTrue(config.load_prompt(step))

    def test_typo_is_reported(self):
        with self.assertRaises(ValueError):
            ModelChoice.model_validate({"engine": "claude", "modle": "opus"})


if __name__ == "__main__":
    unittest.main()
