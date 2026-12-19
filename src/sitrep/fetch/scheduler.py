"""Adaptive polling scheduler with per-host gating, backoff, and health tracking."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Coroutine, Dict, List, Optional, Set
from urllib.parse import urlparse

import httpx

from sitrep.clock import Clock, WallClock
from sitrep.config import Config
from sitrep.db import Database
from sitrep.fetch.rss import body_hash, parse_feed
from sitrep.fetch.alerts import ALERT_PARSERS
from sitrep.normalize import normalize_item

logger = logging.getLogger("sitrep.scheduler")

# Tier-based interval clamps
TIER_INTERVALS = {
    # (min_s, max_s, start_s)
    1: (90, 600, 180),
    2: (180, 1200, 300),
    3: (300, 1800, 600),
    4: (600, 3600, 1200),
}

ALERT_INTERVAL_DEFAULTS = {
    "usgs_geojson": (60, 300, 120),
    "nws_geojson": (120, 600, 300),
    "gdacs_rss": (300, 1200, 600),
    "cisa_kev": (3600, 7200, 3600),
}

USER_AGENT = "SITREP/0.1 (+personal news reader)"
REDDIT_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"

# Hosts that need special pacing (slow crawl): min 8s gap, concurrency 1
SLOW_HOSTS = frozenset({"www.reddit.com", "news.google.com", "www.bing.com"})
# Google News feeds: poll interval floor 600s
GOOGLE_NEWS_POLL_FLOOR = 600


def _host_key(url: str) -> str:
    """Extract registrable domain for per-host rate limiting."""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    parts = host.split(".")
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


@dataclass
class HostGate:
    sem: asyncio.Semaphore
    last_request: float = 0.0
    min_gap: float = 1.0  # overridden for slow hosts


class Scheduler:
    """Polling scheduler with adaptive intervals, per-host gating, backoff."""

    def __init__(
        self,
        db: Database,
        config: Config,
        clock: Clock | None = None,
        client: httpx.AsyncClient | None = None,
        on_items: Callable | None = None,
        on_alert: Callable | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self.clock = clock or WallClock()
        self.client = client
        self._on_items = on_items  # callback(feed_row, items_list)
        self._on_alert = on_alert  # callback(feed_row, alert_events)
        self._global_sem = asyncio.Semaphore(config.global_concurrency)
        self._host_gates: Dict[str, HostGate] = {}
        self._running = False
        self._tasks: Set[asyncio.Task] = set()
        self._in_flight: Set[int] = set()

    def _get_host_gate(self, url: str) -> HostGate:
        key = _host_key(url)
        if key not in self._host_gates:
            parsed = urlparse(url)
            hostname = parsed.hostname or ""
            if hostname in SLOW_HOSTS:
                gate = HostGate(sem=asyncio.Semaphore(1))
                gate.min_gap = 8.0
            else:
                gate = HostGate(sem=asyncio.Semaphore(self.config.per_host_concurrency))
                gate.min_gap = self.config.per_host_gap_s
            self._host_gates[key] = gate
        return self._host_gates[key]

    async def run(self) -> None:
        """Main scheduler loop."""
        self._running = True
        # stagger initial feeds
        await self._stagger_initial()
        while self._running:
            now = self.clock.now()
            rows = await self.db.fetchall(
                "SELECT * FROM feeds WHERE enabled=1 AND state!='disabled'"
                " AND next_due_at<=? ORDER BY next_due_at LIMIT 50",
                (int(now),),
            )
            for row in rows:
                # A feed that is still in flight stays overdue; spawning another
                # task for it every second would flood the semaphores and starve
                # every other feed (alerts included).
                fid = row["id"]
                if fid in self._in_flight:
                    continue
                self._in_flight.add(fid)
                task = asyncio.create_task(self._fetch_feed(dict(row)))
                self._tasks.add(task)
                task.add_done_callback(
                    lambda t, fid=fid: (
                        self._tasks.discard(t), self._in_flight.discard(fid)
                    )
                )
            await asyncio.sleep(1.0)

    async def stop(self) -> None:
        self._running = False
        for t in list(self._tasks):
            t.cancel()

    async def _stagger_initial(self) -> None:
        rows = await self.db.fetchall(
            "SELECT id, interval_s FROM feeds WHERE enabled=1 AND next_due_at IS NULL"
        )
        now = int(self.clock.now())
        for row in rows:
            interval = row["interval_s"] or 300
            stagger = random.randint(0, min(interval, 120))
            await self.db.execute(
                "UPDATE feeds SET next_due_at=? WHERE id=?",
                (now + stagger, row["id"]),
            )
        await self.db.commit()

    async def _fetch_feed(self, feed: dict) -> None:
        url = feed["url"]
        gate = self._get_host_gate(url)

        async with self._global_sem:
            async with gate.sem:
                # per-host gap
                now = self.clock.now()
                gap = gate.min_gap - (now - gate.last_request)
                if gap > 0:
                    await asyncio.sleep(gap)
                gate.last_request = self.clock.now()

                try:
                    await self._do_fetch(feed)
                except Exception as exc:
                    logger.warning(
                        "Feed %s fetch error: %s", feed["id"], exc, exc_info=True
                    )
                    await self._record_failure(feed, str(exc))

    async def _do_fetch(self, feed: dict) -> None:
        url = feed["url"]
        parsed_host = urlparse(url).hostname or ""
        # Reddit .rss needs browser UA (the honest SITREP UA was 403/429'd)
        ua = REDDIT_UA if "reddit.com" in parsed_host else USER_AGENT
        headers = {"User-Agent": ua}

        # Accept headers
        kind = feed.get("kind", "rss")
        if kind in ("rss", "atom"):
            headers["Accept"] = (
                "application/rss+xml, application/atom+xml, "
                "application/xml;q=0.9, */*;q=0.5"
            )
        headers["Accept-Encoding"] = "gzip, br"

        # conditional GET
        if feed.get("etag"):
            headers["If-None-Match"] = feed["etag"]
        if feed.get("last_modified"):
            headers["If-Modified-Since"] = feed["last_modified"]

        if not self.client:
            return

        start = self.clock.now()
        try:
            resp = await self.client.get(
                url, headers=headers, timeout=15.0,
                follow_redirects=True,
            )
        except httpx.TimeoutException:
            await self._record_failure(feed, "timeout")
            return
        except httpx.HTTPError as exc:
            await self._record_failure(feed, str(exc))
            return

        latency_ms = int((self.clock.now() - start) * 1000)
        status = resp.status_code

        await self.db.execute(
            "UPDATE feeds SET last_poll_at=?, last_status=? WHERE id=?",
            (int(self.clock.now()), status, feed["id"]),
        )

        if status == 304:
            await self._record_success(feed, new_items=0, latency_ms=latency_ms)
            return

        if status == 429 or status >= 500:
            retry_after = resp.headers.get("Retry-After")
            # for slow hosts, back off the entire host (min 60s, doubling to 15min)
            if parsed_host in SLOW_HOSTS and status == 429:
                gate = self._get_host_gate(url)
                ra = max(int(retry_after or 60), 60)
                gate.last_request = self.clock.now() + ra  # block other feeds on this host
            await self._record_failure(feed, f"HTTP {status}", retry_after=retry_after)
            return

        if status == 403:
            await self._record_failure(feed, "403 Forbidden")
            return

        if status in (404, 410):
            await self.db.execute(
                "UPDATE feeds SET state='dormant' WHERE id=?", (feed["id"],)
            )
            await self.db.commit()
            return

        if status == 301:
            new_url = str(resp.url)
            if new_url != url:
                await self.db.execute(
                    "UPDATE feeds SET url=? WHERE id=?", (new_url, feed["id"])
                )

        if status != 200:
            await self._record_failure(feed, f"HTTP {status}")
            return

        # size check
        body = resp.content
        if len(body) > self.config.max_response_bytes:
            await self._record_failure(feed, "response too large")
            return

        # content hash dedup
        bh = body_hash(body)
        if bh == feed.get("body_hash"):
            await self._record_success(feed, new_items=0, latency_ms=latency_ms)
            return

        # store etag/last-modified
        new_etag = resp.headers.get("ETag")
        new_lm = resp.headers.get("Last-Modified")
        await self.db.execute(
            "UPDATE feeds SET etag=?, last_modified=?, body_hash=? WHERE id=?",
            (new_etag, new_lm, bh, feed["id"]),
        )

        # parse based on kind
        kind = feed.get("kind", "rss")
        if kind in ("rss", "atom"):
            await self._process_rss(feed, body, latency_ms)
        elif kind == "json_alert":
            await self._process_alert(feed, body, latency_ms)
        else:
            await self._process_rss(feed, body, latency_ms)

        await self.db.commit()

    async def _process_rss(self, feed: dict, body: bytes, latency_ms: int) -> None:
        parsed = await parse_feed(body)
        entries = parsed.get("entries", [])
        source_row = await self.db.fetchone(
            "SELECT * FROM sources WHERE id=?", (feed["source_id"],)
        )
        if not source_row:
            return

        now = self.clock.now()
        items = []
        for entry in entries:
            item = normalize_item(
                entry=entry,
                feed_source_id=source_row["id"],
                feed_source_name=source_row["name"],
                feed_owner_group=source_row["owner_group"],
                feed_state_affiliated=bool(source_row["state_affiliated"]),
                feed_wire_syndicated=bool(source_row["wire_syndicated"]),
                feed_id=feed["id"],
                now=now,
            )
            if item:
                items.append(item)

        if self._on_items and items:
            await self._on_items(feed, items)

        await self._record_success(feed, new_items=len(items), latency_ms=latency_ms)

    async def _process_alert(self, feed: dict, body: bytes, latency_ms: int) -> None:
        category = feed.get("category_hint", "")
        # determine parser from category and URL patterns
        parser_key = self._detect_parser(feed)
        if not parser_key:
            return

        parser = ALERT_PARSERS.get(parser_key)
        if not parser:
            return

        # An empty body, or GDELT's literal '{}' for an empty window, is not an
        # error — it means "no records right now". Treat it as zero events.
        stripped = body.strip()
        if not stripped or stripped == b"{}" or stripped == b"[]":
            await self._record_success(feed, new_items=0, latency_ms=latency_ms)
            return

        try:
            if parser_key in ("gdacs_rss", "statuspage_rss", "tsunami_atom"):
                events = parser(body)
            else:
                try:
                    data = json.loads(body)
                except json.JSONDecodeError:
                    # GDELT answers rate limiting with plain text under HTTP 200;
                    # that is backpressure, not a feed failure.
                    if parser_key == "gdelt_artlist":
                        logger.debug("GDELT non-JSON body (backpressure), skipping")
                        await self._record_success(feed, new_items=0, latency_ms=latency_ms)
                        return
                    raise
                if parser_key == "cisa_kev":
                    # get known CVEs
                    known = set()
                    rows = await self.db.fetchall(
                        "SELECT json_extract(alert_json, '$.fields.cve') as cve"
                        " FROM articles WHERE alert_json IS NOT NULL"
                        " AND source_id=?", (feed["source_id"],)
                    )
                    known = {r["cve"] for r in rows if r["cve"]}
                    events = parser(data, known)
                else:
                    events = parser(data)
        except (json.JSONDecodeError, Exception) as exc:
            logger.warning("Alert parse error for feed %s: %s", feed["id"], exc)
            await self._record_failure(feed, f"parse error: {exc}")
            return

        if self._on_alert and events:
            await self._on_alert(feed, events)

        await self._record_success(feed, new_items=len(events), latency_ms=latency_ms)

    def _detect_parser(self, feed: dict) -> str | None:
        url = feed.get("url", "").lower()
        cat = feed.get("category_hint", "")
        if "earthquake.usgs.gov" in url and "geojson" in url:
            return "usgs_geojson"
        if "api.weather.gov" in url:
            return "nws_geojson"
        if "gdacs.org" in url:
            return "gdacs_rss"
        if "cisa.gov" in url and "known_exploited" in url:
            return "cisa_kev"
        if "tsunami.gov" in url:
            return "tsunami_atom"
        if "swpc.noaa.gov" in url and "alerts.json" in url:
            return "swpc_alerts"
        if "swpc.noaa.gov" in url and "scales" in url:
            return "swpc_scales"
        if "who.int" in url and "diseaseoutbreaknews" in url:
            return "who_don"
        if "gdeltproject.org" in url:
            return "gdelt_artlist"
        if "status" in url and (".rss" in url or ".atom" in url or "history" in url):
            return "statuspage_rss"
        if "faa.gov" in url:
            return "faa_xml"
        if "ioda" in url:
            return "ioda_json"
        if "eonet" in url:
            return "eonet_json"
        if "volcanoes.usgs.gov" in url:
            return "usgs_volcano"
        return None

    async def _record_success(self, feed: dict, new_items: int, latency_ms: int) -> None:
        now = int(self.clock.now())
        interval = feed.get("interval_s") or 300
        min_s = feed.get("min_s") or 90
        max_s = feed.get("max_s") or 3600
        # Google News poll floor
        url = feed.get("url", "")
        if "news.google.com" in url:
            min_s = max(min_s, GOOGLE_NEWS_POLL_FLOOR)

        if new_items > 0:
            new_interval = max(min_s, int(interval * 0.7))
            # median gap clamp
            if feed.get("median_gap_s"):
                mg_clamp = max(min_s, feed["median_gap_s"] // 2)
                new_interval = max(new_interval, mg_clamp)
        else:
            new_interval = min(max_s, int(interval * 1.25))

        # jitter +/-10%
        jitter = random.uniform(-0.1, 0.1) * new_interval
        next_due = now + int(new_interval + jitter)

        await self.db.execute(
            "UPDATE feeds SET interval_s=?, next_due_at=?, consec_fail=0,"
            " last_ok_at=?, state='active', last_error=NULL WHERE id=?",
            (new_interval, next_due, now, feed["id"]),
        )
        if new_items > 0:
            await self.db.execute(
                "UPDATE feeds SET last_new_item_at=? WHERE id=?", (now, feed["id"])
            )

        # health daily
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        await self.db.execute(
            "INSERT INTO feed_health_daily(feed_id, day, polls, ok, items_new, avg_latency_ms)"
            " VALUES(?,?,1,1,?,?) ON CONFLICT(feed_id,day) DO UPDATE SET"
            " polls=polls+1, ok=ok+1, items_new=items_new+excluded.items_new,"
            " avg_latency_ms=(avg_latency_ms*polls+excluded.avg_latency_ms)/(polls+1)",
            (feed["id"], day, new_items, latency_ms),
        )
        await self.db.commit()

    async def _record_failure(
        self, feed: dict, error: str, retry_after: str | None = None,
    ) -> None:
        now = int(self.clock.now())
        consec = (feed.get("consec_fail") or 0) + 1
        base = feed.get("interval_s") or 300
        backoff = min(6 * 3600, base * (2 ** consec))
        if retry_after:
            try:
                backoff = max(backoff, int(retry_after))
            except ValueError:
                pass
        jitter = random.uniform(0, 0.1) * backoff
        next_due = now + int(backoff + jitter)

        new_state = feed.get("state", "active")
        if consec >= 8:
            new_state = "dormant"
            next_due = now + 86400  # probe daily

        await self.db.execute(
            "UPDATE feeds SET consec_fail=?, next_due_at=?, last_error=?,"
            " state=? WHERE id=?",
            (consec, next_due, error[:500], new_state, feed["id"]),
        )

        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        await self.db.execute(
            "INSERT INTO feed_health_daily(feed_id, day, polls, errors)"
            " VALUES(?,?,1,1) ON CONFLICT(feed_id,day) DO UPDATE SET"
            " polls=polls+1, errors=errors+1",
            (feed["id"], day),
        )
        await self.db.commit()

    async def force_poll(self, feed_id: int) -> None:
        """Force immediate poll of a feed."""
        await self.db.execute(
            "UPDATE feeds SET next_due_at=0 WHERE id=?", (feed_id,)
        )
        await self.db.commit()
