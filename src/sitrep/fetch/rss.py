"""RSS/Atom feed adapter using feedparser in to_thread."""
from __future__ import annotations

import asyncio
import hashlib
from typing import List

import feedparser


async def parse_feed(body: bytes) -> feedparser.FeedParserDict:
    """Parse RSS/Atom feed body in a thread (CPU-bound)."""
    return await asyncio.to_thread(feedparser.parse, body)


def body_hash(body: bytes) -> str:
    return hashlib.sha1(body).hexdigest()
