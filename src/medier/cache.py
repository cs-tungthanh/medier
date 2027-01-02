"""Persist only complete Telegram deliveries, scoped to a bot and private chat."""

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from aiogram.types import Message

from medier.download import Kind, MediaFile, Post
from medier.links import Link, Platform

log = logging.getLogger(__name__)


def cache_key(link: Link, bot_id: int, chat_id: int) -> str | None:
    parts = urlsplit(link.url)
    path = parts.path.rstrip("/")
    if link.platform == Platform.INSTAGRAM:
        match = re.fullmatch(r"/(?!share/)(?:[\w.]+/)?(?:p|reels?|tv)/([\w-]+)", path)
        short = re.fullmatch(r"/share/(?:p/|reels?/|tv/)?[\w-]+", path)
    elif link.platform == Platform.FACEBOOK:
        match = re.fullmatch(r"/reels?/(\d+)", path)
        short = re.fullmatch(r"/share/[rv]/[\w-]+", path)
    else:
        # A short link to a photo post redirects to an empty username: /@/photo/<id>.
        match = re.fullmatch(r"/(?:@[\w.-]*|share)/(?:video|photo)/(\d+)", path)
        short = (parts.hostname in {"vm.tiktok.com", "vt.tiktok.com"} and re.fullmatch(r"/\w+", path)) or re.fullmatch(
            r"/t/\w+", path
        )
    if match:
        post_id = match[1]
    elif short:
        # Repeated short links need no redirect. Never persist a private share token.
        post_id = "short-" + hashlib.sha256(f"{parts.hostname}{path}".encode()).hexdigest()
    else:
        return None
    return f"{bot_id}:{chat_id}:{link.platform}:{post_id}"


class MediaCache:
    def __init__(self, path: Path):
        self.path = path.expanduser()

    def _query(self, sql: str, params: tuple) -> tuple | None:
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                self.path.chmod(0o600)  # captions can come from login-only posts
                db.execute("CREATE TABLE IF NOT EXISTS posts (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
                return db.execute(sql, params).fetchone()
        except (sqlite3.Error, OSError) as exc:
            log.warning("cache unavailable: %s", type(exc).__name__)
            return None

    async def get(self, key: str) -> Post | None:
        row = await asyncio.to_thread(self._query, "SELECT payload FROM posts WHERE key=?", (key,))
        if row:
            try:
                caption, items = json.loads(row[0])
                files = [MediaFile(file_id, Kind(kind)) for kind, file_id in items]
                if files and all(isinstance(f.path, str) and f.path for f in files):
                    return Post(files, caption=caption)
            except (ValueError, TypeError):
                log.warning("unreadable cache entry")
        return None

    async def save(self, key: str | None, messages: list[Message]) -> None:
        if not key or not messages:
            return
        items = []
        for result in messages:
            # Telegram also sets `document` on an animation, so this has to be checked first.
            if result.animation:
                items.append((Kind.ANIMATION, result.animation.file_id))
            elif result.photo:
                items.append((Kind.PHOTO, result.photo[-1].file_id))
            elif result.video:
                items.append((Kind.VIDEO, result.video.file_id))
            elif result.document:
                items.append((Kind.DOCUMENT, result.document.file_id))
            else:
                return
        payload = json.dumps([messages[0].caption, items])
        await asyncio.to_thread(self._query, "INSERT OR REPLACE INTO posts VALUES (?, ?)", (key, payload))

    async def invalidate(self, key: str) -> None:
        await asyncio.to_thread(self._query, "DELETE FROM posts WHERE key=?", (key,))
