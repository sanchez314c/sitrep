"""X API v2 timelines + xAI x_search fallback adapter."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx

from sitrep.clock import Clock, WallClock
from sitrep.config import Config
from sitrep.db import Database

logger = logging.getLogger("sitrep.x")

X_API_BASE = "https://api.x.com/2"
XAI_API_BASE = "https://api.x.ai/v1"


class XIngester:
    """Polls X API v2 user timelines and optionally xAI x_search."""

    def __init__(
        self,
        db: Database,
        config: Config,
        clock: Clock | None = None,
        client: httpx.AsyncClient | None = None,
        on_posts: Any | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self.clock = clock or WallClock()
        self.client = client
        self._on_posts = on_posts
        self._running = False
        self._user_ids: Dict[str, str] = {}  # handle -> user_id
        self._since_ids: Dict[str, str] = {}  # handle -> last tweet id
        self._posts_today = 0
        self._day_key = ""

    async def resolve_user_ids(self, handles: List[str]) -> None:
        """Batch resolve handles to user IDs via /2/users/by."""
        if not self.client or not self.config.x_bearer_token:
            return
        # check kv cache first
        cached = await self.db.kv_get("x_user_ids")
        if cached:
            try:
                self._user_ids = json.loads(cached)
            except json.JSONDecodeError:
                pass

        missing = [h for h in handles if h.lower() not in {k.lower() for k in self._user_ids}]
        if not missing:
            return

        # batch in groups of 15 (rate limit: 2000/15min on /users/by)
        headers = {"Authorization": f"Bearer {self.config.x_bearer_token}"}
        for i in range(0, len(missing), 15):
            batch = missing[i : i + 15]
            usernames = ",".join(batch)
            try:
                resp = await self.client.get(
                    f"{X_API_BASE}/users/by",
                    params={"usernames": usernames},
                    headers=headers,
                    timeout=15.0,
                )
                if resp.status_code == 200:
                    data = resp.json().get("data", [])
                    for user in data:
                        self._user_ids[user["username"]] = user["id"]
            except Exception as exc:
                logger.warning("X user resolve error: %s", exc)

        # cache
        await self.db.kv_set("x_user_ids", json.dumps(self._user_ids))

        # load since_ids from kv
        since = await self.db.kv_get("x_since_ids")
        if since:
            try:
                self._since_ids = json.loads(since)
            except json.JSONDecodeError:
                pass

    async def run(self, handles: List[str]) -> None:
        """Main polling loop for X timelines."""
        self._running = True
        await self.resolve_user_ids(handles)

        while self._running:
            self._check_day_reset()
            if self._posts_today >= self.config.x_daily_post_cap:
                logger.info("X daily post cap reached (%d), pausing", self._posts_today)
                await asyncio.sleep(60)
                continue

            for handle in handles:
                if not self._running:
                    break
                uid = self._user_ids.get(handle)
                if not uid:
                    # try case-insensitive
                    for k, v in self._user_ids.items():
                        if k.lower() == handle.lower():
                            uid = v
                            break
                if not uid:
                    continue
                await self._poll_timeline(handle, uid)

            await asyncio.sleep(self.config.x_poll_interval_s)

    async def stop(self) -> None:
        self._running = False

    def _check_day_reset(self) -> None:
        day = time.strftime("%Y-%m-%d", time.gmtime(self.clock.now()))
        if day != self._day_key:
            self._day_key = day
            self._posts_today = 0

    async def _poll_timeline(self, handle: str, user_id: str) -> None:
        if not self.client or not self.config.x_bearer_token:
            return

        headers = {"Authorization": f"Bearer {self.config.x_bearer_token}"}
        params: Dict[str, Any] = {
            "max_results": 10,
            "tweet.fields": "created_at,public_metrics,author_id",
            "exclude": "retweets,replies",
        }
        since_id = self._since_ids.get(handle)
        if since_id:
            params["since_id"] = since_id

        try:
            resp = await self.client.get(
                f"{X_API_BASE}/users/{user_id}/tweets",
                params=params,
                headers=headers,
                timeout=15.0,
            )
        except Exception as exc:
            logger.warning("X timeline poll error for %s: %s", handle, exc)
            return

        if resp.status_code == 429:
            retry_after = resp.headers.get("Retry-After", "60")
            logger.warning("X rate limited, backing off %ss", retry_after)
            return

        if resp.status_code != 200:
            logger.warning("X timeline %s returned %d", handle, resp.status_code)
            return

        data = resp.json()
        tweets = data.get("data", [])
        if not tweets:
            return

        self._posts_today += len(tweets)
        # update since_id to newest
        newest_id = tweets[0].get("id")
        if newest_id:
            self._since_ids[handle] = newest_id
            await self.db.kv_set("x_since_ids", json.dumps(self._since_ids))

        posts = []
        for tw in tweets:
            posts.append({
                "tweet_id": tw.get("id"),
                "handle": handle,
                "text": tw.get("text", ""),
                "created_at": tw.get("created_at", ""),
                "author_id": tw.get("author_id", user_id),
                "metrics": tw.get("public_metrics", {}),
            })

        if self._on_posts and posts:
            await self._on_posts(handle, posts)

    # --- xAI x_search fallback ---

    async def xai_search(self, query: str = "breaking news") -> List[dict]:
        """xAI x_search discovery (behind SITREP_XAI_ENABLED flag)."""
        if not self.config.xai_enabled or not self.config.xai_api_key:
            return []
        if not self.client:
            return []

        now_iso = datetime.fromtimestamp(self.clock.now(), tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        today = datetime.fromtimestamp(self.clock.now(), tz=timezone.utc).strftime(
            "%Y-%m-%d"
        )

        payload = {
            "model": "grok-4.3",
            "input": [
                {
                    "role": "user",
                    "content": (
                        f"Use X search to find the latest breaking news posts on X "
                        f"from the last 30 minutes (current time is {now_iso}). "
                        f'Return ONLY strict JSON: {{"posts":[{{"url":"","author_handle":"",'
                        f'"text":"","timestamp_iso":""}}]}} with up to 8 posts. '
                        f"Only include posts you actually retrieved; never invent URLs."
                    ),
                }
            ],
            "tools": [{"type": "x_search", "from_date": today}],
            "max_turns": 2,
        }

        headers = {
            "Authorization": f"Bearer {self.config.xai_api_key}",
            "Content-Type": "application/json",
        }

        try:
            resp = await self.client.post(
                f"{XAI_API_BASE}/responses",
                json=payload,
                headers=headers,
                timeout=90.0,
            )
            if resp.status_code != 200:
                logger.warning("xAI search returned %d", resp.status_code)
                return []

            data = resp.json()
            # extract text content from output
            for item in data.get("output", []):
                if item.get("type") == "message":
                    for block in item.get("content", []):
                        if block.get("type") == "output_text":
                            text = block.get("text", "")
                            try:
                                result = json.loads(text)
                                return result.get("posts", [])
                            except json.JSONDecodeError:
                                pass
        except Exception as exc:
            logger.warning("xAI search error: %s", exc)

        return []
