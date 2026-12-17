"""Fetch the media of a post with yt-dlp into a working folder."""

import asyncio
import json
import logging
import shutil
import subprocess
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import yt_dlp
from yt_dlp.utils import DownloadError

log = logging.getLogger(__name__)

# Telegram's cloud Bot API rejects uploads above 50 MB (#7 handles bigger files).
MAX_UPLOAD_BYTES = 50 * 1024 * 1024

# Prefer a single MP4 file Telegram can stream; otherwise merge the best MP4 video and M4A audio.
VIDEO_FORMAT = "b[ext=mp4][vcodec!=none][acodec!=none]/bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"


class Kind(StrEnum):
    VIDEO = "video"
    PHOTO = "photo"


@dataclass(frozen=True)
class MediaFile:
    path: Path
    kind: Kind
    width: int | None = None
    height: int | None = None
    duration: int | None = None


@dataclass(frozen=True)
class Post:
    files: list[MediaFile]
    uploader: str | None = None
    caption: str | None = None


class _YtDlpLogger:
    """yt-dlp warns about expected things (e.g. "no video" on photo posts); keep those at DEBUG."""

    def debug(self, msg: str) -> None:
        log.debug("yt-dlp: %s", msg)

    info = debug
    warning = debug

    def error(self, msg: str) -> None:
        log.info("yt-dlp: %s", msg)  # surfaced to the user as DownloadFailed


class DownloadFailed(Exception):
    """A download that failed for a reason worth telling the user."""


class TooLarge(DownloadFailed):
    pass


def _ydl_options(workdir: Path) -> dict[str, Any]:
    return {
        "outtmpl": str(workdir / "%(id)s.%(ext)s"),
        "format": VIDEO_FORMAT,
        "merge_output_format": "mp4",
        "ignore_no_formats_error": True,  # photo posts have no video; the extractor must still return them
        "noplaylist": True,  # carousels arrive as albums in #4; for now take the first item
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "max_filesize": MAX_UPLOAD_BYTES,
        "logger": _YtDlpLogger(),
    }


def best_photo_url(info: dict[str, Any]) -> str | None:
    """yt-dlp lists thumbnails from worst to best; for Instagram photos the last one is the original."""
    thumbnails = [t for t in info.get("thumbnails") or [] if t.get("url")]
    if thumbnails:
        return thumbnails[-1]["url"]
    return info.get("thumbnail")


def _first_entry(info: dict[str, Any]) -> dict[str, Any]:
    entries = [e for e in info.get("entries") or [] if e]
    return entries[0] if entries else info


def probe(path: Path) -> tuple[int | None, int | None, int | None]:
    """(width, height, duration in seconds) read from the file with ffprobe; Nones if unavailable."""
    if not shutil.which("ffprobe"):
        return None, None, None
    try:
        out = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height:format=duration",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            check=True,
            timeout=30,
            text=True,
        ).stdout
        data = json.loads(out)
    except (subprocess.SubprocessError, ValueError) as exc:
        log.debug("ffprobe failed: %s", exc)
        return None, None, None
    stream = (data.get("streams") or [{}])[0]
    duration = (data.get("format") or {}).get("duration")
    return stream.get("width"), stream.get("height"), round(float(duration)) if duration else None


def _downloaded_video(entry: dict[str, Any]) -> MediaFile | None:
    downloads = entry.get("requested_downloads") or []
    if not downloads or not downloads[0].get("filepath"):
        return None
    path = Path(downloads[0]["filepath"])
    if not path.exists():
        return None
    if path.stat().st_size > MAX_UPLOAD_BYTES:
        raise TooLarge(f"The video is {path.stat().st_size / 1024 / 1024:.0f} MB; Telegram bots can send up to 50 MB.")
    width, height, duration = probe(path)
    reported = entry.get("duration")
    return MediaFile(
        path=path,
        kind=Kind.VIDEO,
        width=width or entry.get("width"),
        height=height or entry.get("height"),
        duration=duration or (round(reported) if reported else None),
    )


def _download_photo(ydl: yt_dlp.YoutubeDL, entry: dict[str, Any], workdir: Path) -> MediaFile | None:
    url = best_photo_url(entry)
    if not url:
        return None
    path = workdir / f"{entry.get('id') or 'photo'}.jpg"
    with ydl.urlopen(url) as response:
        data = response.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise TooLarge("The photo is larger than 50 MB.")
    path.write_bytes(data)
    return MediaFile(path=path, kind=Kind.PHOTO)


def _fetch(url: str, workdir: Path) -> Post:
    with yt_dlp.YoutubeDL(_ydl_options(workdir)) as ydl:
        try:
            # Read the post once, unprocessed: yt-dlp refuses to "download" a post that has no video,
            # even with ignore_no_formats_error, so photos are handled separately below.
            info = ydl.extract_info(url, download=False, process=False)
            if not info:
                raise DownloadFailed("Couldn't read that post.")
            entry = _first_entry(info)
            if entry.get("formats"):
                entry = ydl.process_ie_result(entry, download=True)
        except DownloadError as exc:
            raise DownloadFailed(_explain(str(exc))) from exc
        if entry.get("formats"):
            media = _downloaded_video(entry)
            if media is None:
                # A video exists but no file was written; max_filesize skips videos estimated above 50 MB.
                raise TooLarge("Couldn't download the video; it's probably over Telegram's 50 MB bot limit.")
        else:
            media = _download_photo(ydl, entry, workdir)
        if media is None:
            raise DownloadFailed("Couldn't find any photo or video in that post.")
        return Post(
            files=[media],
            uploader=entry.get("channel") or entry.get("uploader") or info.get("channel"),
            caption=entry.get("description") or info.get("description"),
        )


def _explain(error: str) -> str:
    text = error.lower()
    if "login" in text or "private" in text or "registered users" in text:
        return "That post needs a login (private or age-restricted)."
    if "rate-limit" in text or "429" in text:
        return "Instagram is rate-limiting me right now. Try again in a few minutes."
    if "404" in text or "not found" in text or "unavailable" in text:
        return "That post doesn't exist or was removed."
    return "Couldn't download that post."


async def fetch(url: str, workdir: Path) -> Post:
    """Download the post's media into workdir. Runs yt-dlp in a worker thread."""
    return await asyncio.to_thread(_fetch, url, workdir)
