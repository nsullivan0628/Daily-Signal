"""Read the watched sources. Plain code, public pages only: no login, no browser, no model."""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone, tzinfo
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.request import getproxies

import httpx

from .config import Endpoint, Preferences, Source
from .models import Batch, Candidate, SourceStatus, canonical_url, clip, https_url, title_key

AI_WORDS = re.compile(
    r"\b(ai|a\.i\.|llms?|agents?|agentic|coding|codex|claude|gemini|gpt\S*|models?|benchmarks?|inference|"
    r"machine learning|harness|tokenizer|rag|evals?|openai|anthropic|deepmind|qwen|llama|mistral|deepseek|"
    r"dspy|reasoning|transformers?|copilot|cursor|mcp)\b", re.I)
HEADERS = {
    "User-Agent": "DailySignal/0.1 (personal news reader)",
    "Accept": "application/rss+xml, application/atom+xml, application/json, text/html, */*;q=0.5",
}
MAX_BYTES = 5_000_000
MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
WRITTEN_DATE = re.compile(rf"\b((?:{MONTHS}|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\.? \d{{1,2}}, 20\d\d)\b")


# ---- small parsers ----

def plain(text: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", text or "")).split())


def parse_date(value, zone: tzinfo) -> date | None:
    """The reader's local date. A time of exactly midnight means the source only gave a day."""
    text = str(value or "").strip()
    if not text:
        return None
    moment = None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            moment = parsedate_to_datetime(text)
        except (ValueError, TypeError, OverflowError):
            tidy = text.replace(".", "").replace("Sept ", "Sep ")
            for form in ("%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%Y/%m/%d"):
                try:
                    return datetime.strptime(tidy, form).date()
                except ValueError:
                    continue
            return None
    if moment.tzinfo is None or (moment.hour, moment.minute, moment.second) == (0, 0, 0):
        return moment.date()
    return moment.astimezone(zone).date()


def _tag(element) -> str:
    return element.tag.rsplit("}", 1)[-1].lower() if isinstance(element.tag, str) else ""


def _text(element, *names) -> str:
    """The first non-empty child, in the order of `names` rather than of the file."""
    for name in names:
        for child in element:
            if _tag(child) == name and (found := plain(" ".join(child.itertext()))):
                return found
    return ""


def _link(element) -> str:
    links = [x for x in element if _tag(x) == "link"]
    for link in links:
        if link.get("href") and link.get("rel", "alternate") == "alternate":
            return link.get("href")
    return next((x.text.strip() for x in links if x.text and x.text.strip()), "")


def parse_feed(data: bytes, source: Source, endpoint: Endpoint, zone: tzinfo) -> list[Candidate]:
    out = []
    for item in ET.fromstring(data.lstrip()).iter():
        if _tag(item) not in {"item", "entry"}:
            continue
        title, link = _text(item, "title"), _link(item)
        published = parse_date(_text(item, "pubdate", "published", "date", "updated"), zone)
        body = _text(item, "encoded", "content", "description", "summary")
        if not body:
            group = next((x for x in item if _tag(x) == "group"), None)
            body = _text(group, "description") if group is not None else ""
        if title and link and published:
            _add(out, source, title, urljoin(endpoint.url, link), published, body or title)
    return out


def _add(out: list, source: Source, title: str, url: str, published: date, body: str, **extra) -> None:
    url = re.sub(r"^http://", "https://", url.strip())
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    try:
        out.append(Candidate(source=source.id, publisher=source.name, title=clip(plain(title), 300), url=url,
                             published=published, excerpt=clip(plain(body), 4000),
                             video=host in {"youtube.com", "youtu.be"}, **extra))
    except ValueError:
        pass  # one malformed entry should not lose the rest of the feed


class Page(HTMLParser):
    """Title, date, text and links of an article or listing page."""
    HIDDEN = {"script", "style", "nav", "footer", "noscript", "svg"}

    def __init__(self, data: bytes, url: str, zone: tzinfo):
        super().__init__(convert_charrefs=True)
        self.url, self.meta, self.links, self.jsonld = url, {}, [], []
        self._title, self._paragraphs, self._words = [], [], []
        self._anchor = self._paragraph = self._script = None
        self._in_title, self._hidden = False, 0
        self.feed(data.decode("utf-8", errors="replace"))
        self.close()
        self._flush()
        article = next((n for block in self.jsonld for n in _nodes(block)
                        if "datePublished" in n or "headline" in n), {})
        get = lambda *names: next((self.meta[n] for n in names if self.meta.get(n)), "")
        self.title = plain(str(article.get("headline") or get("og:title", "twitter:title") or " ".join(self._title)))
        self.site = get("og:site_name")
        self.published = parse_date(article.get("datePublished") or get(
            "article:published_time", "datepublished", "publishdate", "date", "dc.date", "citation_publication_date",
            "time"), zone)
        if not self.published and (found := re.search(r"/(20\d\d)[-/](\d\d)[-/](\d\d)\b", url)):
            self.published = parse_date("-".join(found.groups()), zone)
        if not self.published and (found := WRITTEN_DATE.search(" ".join(self._words)[:3000])):
            self.published = parse_date(found.group(1), zone)
        summary = str(article.get("description") or get("description", "og:description"))
        body = str(article.get("articleBody") or " ".join(p for p in self._paragraphs if len(p) >= 60))
        self.text = plain(f"{summary} {body}")

    def _flush(self):
        if self._paragraph is not None:
            self._paragraphs.append(plain(" ".join(self._paragraph)))
            self._paragraph = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script" and a.get("type") == "application/ld+json":
            self._script = []
        elif tag in self.HIDDEN:
            self._hidden += 1
        elif tag == "a" and a.get("href"):
            self._anchor = (a["href"], [])
        elif tag == "meta" and a.get("content"):
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").lower()
            self.meta.setdefault(key, a["content"])
        elif tag == "time" and a.get("datetime"):
            self.meta.setdefault("time", a["datetime"])
        elif tag == "title":
            self._in_title = not self._title  # only the page's own title, not one inside an image
        elif tag == "p" and not self._hidden:
            self._flush()
            self._paragraph = []

    def handle_endtag(self, tag):
        if tag == "script" and self._script is not None:
            try:
                self.jsonld.append(json.loads("".join(self._script)))
            except ValueError:
                pass
            self._script = None
        elif tag in self.HIDDEN:
            self._hidden = max(0, self._hidden - 1)
        elif tag == "a" and self._anchor:
            self.links.append((urljoin(self.url, self._anchor[0]), plain(" ".join(self._anchor[1]))))
            self._anchor = None
        elif tag == "p":
            self._flush()
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._script is not None:
            self._script.append(data)
            return
        if self._in_title:
            self._title.append(data)
        if self._hidden:
            return
        if self._anchor:
            self._anchor[1].append(data)
        if self._paragraph is not None:
            self._paragraph.append(data)
        if data.strip():
            self._words.append(data.strip())


def _nodes(value):
    if isinstance(value, dict):
        yield value
        value = list(value.values())
    if isinstance(value, list):
        for child in value:
            yield from _nodes(child)


# ---- fetching ----

def check_public(url: str) -> None:
    """Refuse links that lead into the home or office network. Pages on the web choose these links."""
    parts = urlsplit(https_url(url))
    if parts.port not in {None, 443}:
        raise ValueError("unusual port")
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(parts.hostname, 443, type=socket.SOCK_STREAM)}
    except socket.gaierror:
        if getproxies().get("https"):
            return  # behind a proxy, names are often resolved by the proxy and not here
        raise ValueError("the site's address could not be found") from None
    if not addresses or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addresses):
        raise ValueError("not a public address")


class Collector:
    def __init__(self, client: httpx.Client, prefs: Preferences, edition: date, sources: list[Source],
                 check=check_public):
        self.client, self.prefs, self.zone = client, prefs, prefs.zone
        self.limit, self.check = prefs.source_item_limit, check
        self.oldest, self.edition = edition - timedelta(days=prefs.lookback_days - 1), edition
        # Lets an article found through Hacker News or TLDR be credited to a watched source.
        self.hosts = {}
        for source in sources:
            host = urlsplit(source.homepage).hostname.removeprefix("www.")
            if host not in {"youtube.com", "news.ycombinator.com", "tldr.tech"}:
                self.hosts[host] = source

    def get(self, url: str) -> tuple[bytes, str]:
        for attempt in (1, 2):
            try:
                return self._get(url)
            except (httpx.TransportError, httpx.HTTPStatusError) as error:
                status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else 503
                if attempt == 2 or status not in {429, 500, 502, 503, 504}:
                    raise
                time.sleep(1.5)
        raise AssertionError("unreachable")

    def _get(self, url: str) -> tuple[bytes, str]:
        for _ in range(5):
            self.check(url)
            with self.client.stream("GET", url) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers.get("location", ""))
                    continue
                response.raise_for_status()
                data = b""
                for chunk in response.iter_bytes():
                    data += chunk
                    if len(data) > MAX_BYTES:
                        raise ValueError("page is too large")
                return data, url
        raise ValueError("too many redirects")

    def page(self, url: str) -> Page:
        data, final = self.get(url)
        return Page(data, final, self.zone)

    def recent(self, rows: list[Candidate]) -> list[Candidate]:
        return [r for r in rows if self.oldest <= r.published <= self.edition]

    def pages(self, urls: list[str]) -> list[Page | Exception]:
        def one(url):
            try:
                return self.page(url)
            except (httpx.HTTPError, ValueError, OSError) as error:
                return error
        with ThreadPoolExecutor(6) as pool:
            return list(pool.map(one, urls))

    def original(self, page: Page, source: Source, linked: date | None = None) -> Candidate | None:
        """An article found through an aggregator, credited to whoever actually published it."""
        host = urlsplit(page.url).hostname.removeprefix("www.")
        owner = self.hosts.get(host)
        published = page.published or linked
        if not (page.title and page.text and published):
            return None
        publisher = Source(id=owner.id if owner else "other", name=clip(owner.name if owner else page.site or host, 60),
                           homepage=page.url, endpoints=source.endpoints)
        out = []
        _add(out, publisher, page.title, page.url, published, page.text, date_is_exact=bool(page.published))
        return out[0] if out else None

    def fill_in(self, rows: list[Candidate]) -> list[Candidate]:
        """Many feeds carry only a headline. Open those articles, so the model judges the text."""
        thin = [r for r in rows if len(r.excerpt) < 400]
        found = dict(zip((r.url for r in thin), self.pages([r.url for r in thin])))
        out = []
        for row in rows:
            page = found.get(row.url)
            better = isinstance(page, Page) and len(page.text) > len(row.excerpt)
            out.append(row.model_copy(update={"excerpt": clip(page.text, 4000)}) if better else row)
        return out

    # ---- one method per kind of endpoint ----

    def feed(self, source: Source, endpoint: Endpoint):
        rows = parse_feed(self.get(endpoint.url)[0], source, endpoint, self.zone)
        return rows, "" if rows else "the feed has no readable entries"

    def youtube(self, source: Source, endpoint: Endpoint):
        url = endpoint.url
        if "/feeds/" not in url:
            html = self.get(url)[0].decode("utf-8", errors="replace")
            found = re.search(r'(?:feeds/videos\.xml\?channel_id=|"externalId":"|/channel/)(UC[\w-]{22})', html)
            if not found:
                raise ValueError("could not find the channel id")
            url = f"https://www.youtube.com/feeds/videos.xml?channel_id={found.group(1)}"
        return self.feed(source, endpoint.model_copy(update={"url": url}))

    def listing(self, source: Source, endpoint: Endpoint):
        index = self.page(endpoint.url)
        host, urls = urlsplit(index.url).hostname.removeprefix("www."), {}
        for url, _ in index.links:
            parts = urlsplit(url)
            if (parts.scheme == "https" and (parts.hostname or "").removeprefix("www.") == host
                    and re.search(endpoint.pattern, parts.path)
                    and not (endpoint.exclude and re.search(endpoint.exclude, parts.path))):
                urls.setdefault(canonical_url(url), url)
        if not urls:
            raise ValueError("no article links found; the page layout may have changed")
        out, undated, failed = [], 0, 0
        # Pages list menus and older highlights first, so open more than we keep.
        for page in self.pages(list(urls.values())[: self.limit * 2]):
            if isinstance(page, Exception):
                failed += 1
            elif not (page.published and page.title):
                undated += 1
            else:
                _add(out, source, page.title, page.url, page.published, page.text or page.title)
        notes = [f"{undated} without a date"] * bool(undated) + [f"{failed} did not open"] * bool(failed)
        if not out:
            raise ValueError("articles were found but none could be read: " + ", ".join(notes))
        return out, ", ".join(notes)

    def hn(self, source: Source, endpoint: Endpoint):
        ids = json.loads(self.get(endpoint.url)[0])[:90]

        def item(number):
            try:
                return json.loads(self.get(f"https://hacker-news.firebaseio.com/v0/item/{int(number)}.json")[0])
            except (httpx.HTTPError, ValueError, OSError):
                return None
        with ThreadPoolExecutor(10) as pool:
            items = list(pool.map(item, ids))
        if not any(items):
            raise ValueError("the story list opened but no story could be read")
        items = [i for i in items if i and i.get("url") and i.get("time") and AI_WORDS.search(i.get("title", ""))
                 and not re.search(r"\((19|20)\d\d\)\s*$", i["title"])][: self.limit]  # "(2019)" marks an old article
        out = []
        for row, page in zip(items, self.pages([i["url"] for i in items])):
            if isinstance(page, Page):
                linked = datetime.fromtimestamp(row["time"], timezone.utc).astimezone(self.zone).date()
                if found := self.original(page, source, linked):
                    out.append(found)
        return out, f"{len(items) - len(out)} linked pages could not be read" if len(out) < len(items) else ""

    def tldr(self, source: Source, endpoint: Endpoint):
        issues = [u for u, _ in self.page(endpoint.url).links
                  if re.search(r"^https://tldr\.tech/ai/20\d\d-\d\d-\d\d/?$", u)]
        if not issues:
            raise ValueError("no recent issue found; the page layout may have changed")
        latest = self.page(max(issues))
        urls = {}
        for url, text in latest.links:
            host = urlsplit(url).hostname or ""
            if (url.startswith("https://") and re.search(r"\((\d+ minute read|github repo|website|paper)", text, re.I)
                    and not re.search(r"sponsor", text, re.I)
                    and not re.search(r"(^|\.)(tldr\.tech|x\.com|twitter\.com|linkedin\.com)$", host)):
                urls.setdefault(canonical_url(url), url)
        out = []
        for page in self.pages(list(urls.values())[: self.limit]):
            if isinstance(page, Page) and (found := self.original(page, source)):
                out.append(found)
        return out, f"{len(urls)} linked, {len(out)} readable"

    def endpoint(self, source: Source, endpoint: Endpoint) -> tuple[list[Candidate], SourceStatus]:
        try:
            rows, note = getattr(self, endpoint.kind)(source, endpoint)
        except httpx.HTTPStatusError as error:
            return [], SourceStatus(source=source.id, url=endpoint.url, ok=False,
                                    note=f"HTTP {error.response.status_code}")
        except Exception as error:  # one broken source must never stop the others
            return [], SourceStatus(source=source.id, url=endpoint.url, ok=False,
                                    note=clip(f"{type(error).__name__}: {error}", 200))
        rows = self.recent(rows)
        if endpoint.keep:
            rows = [r for r in rows if re.search(endpoint.keep, r.title, re.I)]
        rows = sorted(rows, key=lambda r: r.published, reverse=True)[: self.limit]
        if endpoint.kind == "feed":
            rows = self.fill_in(rows)
        return rows, SourceStatus(source=source.id, url=endpoint.url, ok=True, found=len(rows), note=note)


def merge(rows: list[Candidate], covered: set[str], limit: int) -> list[Candidate]:
    """Drop repeats and past stories, then take turns between sources so no feed crowds out the rest."""
    seen, titles, groups = set(covered), set(), {}
    for row in sorted(rows, key=lambda r: (not r.date_is_exact, -r.published.toordinal())):
        url, title = canonical_url(row.url), title_key(row.title)
        if url not in seen and title not in titles:
            seen.add(url)
            titles.add(title)
            groups.setdefault(row.source if row.source != "other" else url, []).append(row)
    out = []
    for turn in range(max(map(len, groups.values()), default=0)):
        out += [groups[k][turn] for k in sorted(groups) if turn < len(groups[k])]
    # Short ids are cheaper to send and much harder for a model to mistype than hashes.
    return [row.model_copy(update={"id": f"c{n:02d}"}) for n, row in enumerate(out[:limit], 1)]


def collect(sources: list[Source], prefs: Preferences, edition: date, covered: set[str] = frozenset(),
            client: httpx.Client | None = None, check=check_public) -> Batch:
    own = client or httpx.Client(timeout=httpx.Timeout(20, connect=8), headers=HEADERS, follow_redirects=False)
    with own:
        collector = Collector(own, prefs, edition, sources, check)
        jobs = [(s, e) for s in sources for e in s.endpoints]
        with ThreadPoolExecutor(12) as pool:
            results = list(pool.map(lambda job: collector.endpoint(*job), jobs))
    return Batch(date=edition, statuses=[status for _, status in results],
                 candidates=merge([row for rows, _ in results for row in rows], set(covered), prefs.candidate_limit))
