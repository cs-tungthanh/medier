"""Fetch the media of a post into a working folder."""

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import yt_dlp
from gallery_dl.extractor.message import Message
from yt_dlp.networking.exceptions import HTTPError, RequestError
from yt_dlp.utils import DownloadError

from medier.compress import SOURCE_LIMIT, UPLOAD_LIMIT, direct_link, fit_video

log = logging.getLogger(__name__)

# Telegram's cloud Bot API rejects uploads above 50 MB.
MAX_UPLOAD_BYTES = UPLOAD_LIMIT
# sendPhoto is stricter: 10 MB, width + height <= 10000, aspect ratio <= 20. Larger photos go as documents.
MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_PHOTO_SIDES = 10_000
MAX_PHOTO_RATIO = 20

# Reading browser cookies can wait on a Keychain prompt: long enough to answer it, then give up.
COOKIE_TIMEOUT = 60

# Prefer a single MP4 file Telegram can stream; otherwise merge the best MP4 video and M4A audio.
VIDEO_FORMAT = "b[ext=mp4][vcodec!=none][acodec!=none]/bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"


class Kind(StrEnum):
    VIDEO = "video"
    PHOTO = "photo"
    DOCUMENT = "document"  # sent as a file: a photo beyond sendPhoto's limits
    ANIMATION = "animation"  # a cached video without sound, which Telegram stores as an animation


@dataclass(frozen=True)
class MediaFile:
    path: Path | str  # local upload or Telegram file_id
    kind: Kind
    width: int | None = None
    height: int | None = None
    duration: int | None = None


@dataclass(frozen=True)
class Post:
    files: list[MediaFile]
    uploader: str | None = None
    caption: str | None = None
    skipped: tuple[str, ...] = ()


_URL = re.compile(r"\b(?:https?|ftp)://\S+", re.IGNORECASE)
# Cookie headers and Instagram's session cookies, wherever an error message quotes them.
_COOKIE = re.compile(r"\b((?:set-)?cookie\s*:\s*|(?:sessionid|csrftoken|ds_user_id|rur)=)[^\n]+", re.IGNORECASE)


def redact(text: str) -> str:
    """Replace URLs and cookies in text: they can carry secrets or identifiers that must not reach the log."""
    return _COOKIE.sub(r"\1<redacted>", _URL.sub("<url>", text))


class _YtDlpLogger:
    """Route yt-dlp's messages to our log without URLs. Its warnings are often expected
    (e.g. "no video" on photo posts), so they stay at DEBUG."""

    def debug(self, msg: str) -> None:
        log.debug("yt-dlp: %s", redact(msg))

    info = debug
    warning = debug

    def error(self, msg: str) -> None:
        log.info("yt-dlp: %s", redact(msg))  # surfaced to the user as DownloadFailed


NEEDS_LOGIN = "That post needs a login (private or audience-restricted)"
# For answers that don't tell a restricted post from a deleted one.
LOGIN_OR_REMOVED = NEEDS_LOGIN + ", or it was removed."


class DownloadFailed(Exception):
    """A download that failed for a reason worth telling the user."""


class SiteError(DownloadFailed):
    """A recognised answer from the site, worded to fit any kind of post."""


class LoginRequired(SiteError):
    pass


class TooLarge(DownloadFailed):
    pass


def _ydl_options(workdir: Path) -> dict[str, Any]:
    return {
        "outtmpl": str(workdir / "%(id)s.%(ext)s"),
        "format": VIDEO_FORMAT,
        "merge_output_format": "mp4",
        "ignore_no_formats_error": True,  # photo posts have no video; the extractor must still return them
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "max_filesize": SOURCE_LIMIT,
        "socket_timeout": 30,
        "logger": _YtDlpLogger(),
    }


def best_photo_url(info: dict[str, Any]) -> str | None:
    """yt-dlp lists thumbnails from worst to best; for Instagram photos the last one is the original."""
    thumbnails = [t for t in info.get("thumbnails") or [] if t.get("url")]
    if thumbnails:
        return thumbnails[-1]["url"]
    return info.get("thumbnail")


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


def _media_link(selected: dict[str, Any], formats: list[dict[str, Any]] | None) -> str:
    """Link the selected file, or else a single format with sound; never one half of a merged pair."""
    if selected.get("url"):
        return direct_link(selected["url"])
    for fmt in reversed(formats or []):
        # Instagram's progressive formats report no codecs, so only an explicit "none" rules a format out.
        if fmt.get("vcodec") != "none" and fmt.get("acodec") != "none" and (link := direct_link(fmt.get("url"))):
            return link
    return ""


def _downloaded_video(entry: dict[str, Any]) -> MediaFile | None:
    downloads = entry.get("requested_downloads") or []
    if not downloads or not downloads[0].get("filepath"):
        return None
    path = Path(downloads[0]["filepath"])
    if not path.exists():
        return None
    width, height, duration = probe(path)
    reported = entry.get("duration")
    fitted = fit_video(path, duration or (round(reported) if reported else None), MAX_UPLOAD_BYTES)
    if not fitted:
        raise TooLarge("The video exceeds Telegram's 50 MB limit." + _media_link(downloads[0], entry.get("formats")))
    path = fitted
    return MediaFile(
        path=path,
        kind=Kind.VIDEO,
        width=width or entry.get("width"),
        height=height or entry.get("height"),
        duration=duration or (round(reported) if reported else None),
    )


def photo_kind(size: int, width: int | None, height: int | None) -> Kind:
    """PHOTO if sendPhoto accepts it, otherwise DOCUMENT (sent as a file, up to 50 MB)."""
    if size > MAX_PHOTO_BYTES:
        return Kind.DOCUMENT
    if (
        width
        and height
        and (width + height > MAX_PHOTO_SIDES or max(width, height) / min(width, height) > MAX_PHOTO_RATIO)
    ):
        return Kind.DOCUMENT
    return Kind.PHOTO


def _download_media(ydl: yt_dlp.YoutubeDL, url: str, path: Path, video: bool) -> MediaFile:
    kind = "video" if video else "photo"
    try:
        with ydl.urlopen(url) as response, path.open("wb") as output:
            size = 0
            while chunk := response.read(256 * 1024):
                size += len(chunk)
                if size > (SOURCE_LIMIT if video else MAX_UPLOAD_BYTES):
                    raise TooLarge(f"The {kind} is larger than 50 MB." + direct_link(url))
                output.write(chunk)
    except HTTPError as exc:
        log.info("media download failed: HTTP %s", exc.status)
        if exc.status == 429:
            raise extractor_error("HTTP 429") from exc
        if exc.status in (403, 404, 410):
            raise DownloadFailed(f"That {kind} is no longer available.") from exc
        raise DownloadFailed(f"Couldn't download the {kind}. Try again later.") from exc
    except (RequestError, OSError) as exc:
        log.info("media download failed: %s", type(exc).__name__)
        raise DownloadFailed(f"Couldn't download the {kind}. Try again later.") from exc
    if not size:
        raise DownloadFailed(f"Couldn't download the {kind}.")
    width, height, duration = probe(path)
    if video:
        fitted = fit_video(path, duration, MAX_UPLOAD_BYTES)
        if not fitted:
            raise TooLarge("The video exceeds Telegram's 50 MB limit." + direct_link(url))
        return MediaFile(fitted, Kind.VIDEO, width, height, duration)
    return MediaFile(path, photo_kind(size, width, height), width, height)


def site_error(error: str) -> SiteError | None:
    """The friendly reply for an extractor's error message, or None if it isn't a known one."""
    text = redact(error).lower()
    # Login first: Instagram's login redirect also mentions a rate limit, and a login retries with cookies.
    if _needs_login(text):
        # Logged out, Instagram and Facebook answer a deleted post the same way as a restricted one.
        ambiguous = "empty media response" in text or "no video found" in text
        return LoginRequired(LOGIN_OR_REMOVED if ambiguous else NEEDS_LOGIN + ".")
    if re.search(r"\b429\b|rate[ -]?limit|too many requests", text):
        return SiteError("The site is rate-limiting downloads. Try again in a few minutes.")
    if "unsupported url" in text or "no suitable extractor" in text:
        return SiteError("That link isn't supported. Send a link to an individual post.")
    # Not a bare "not available": yt-dlp says that about formats and regions too.
    # Nor an outage ("503 Service Unavailable"), nor TikTok's "Video not available, status code N" catch-all.
    gone = (
        r"\b(404|410|deleted|removed)\b|not found|could not be found"
        r"|(?<!service )(?<!temporarily )unavailable"
    )
    if re.search(gone, text):
        return SiteError("That post doesn't exist or was removed.")
    return None


def extractor_error(error: str) -> DownloadFailed:
    return site_error(error) or DownloadFailed("Couldn't download that post.")


def _gallery_post(url: str, workdir: Path, cookies: Path | None = None, *, slideshow: bool = False) -> Post:
    # Isolate gallery-dl's global config between workers. Request direct MP4s with audio.
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "gallery_dl",
                "--config-ignore",
                "--dump-json",
                *(["--cookies", str(cookies)] if cookies else []),
                "-o",
                "extractor.instagram.videos=merged",
                # Include audio in the manifest because gallery-dl counts it even when hidden.
                "-o",
                "extractor.instagram.audio=true",
                "-o",
                "extractor.tiktok.audio=false",
                "-o",
                "extractor.tiktok.videos=false",
                url,
            ],
            capture_output=True,
            timeout=90,
            check=True,
        )
        messages = json.loads(result.stdout)
    except subprocess.CalledProcessError as exc:
        error = exc.stderr.decode(errors="replace")
        log.info("gallery-dl failed: %s", redact(error))
        raise extractor_error(error) from exc
    except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
        log.info("gallery-dl failed: %s", type(exc).__name__)
        raise DownloadFailed("Couldn't read that post. Try again later.") from exc

    # DataJob can report extraction errors in JSON even when the process exits successfully.
    for message in messages:
        if message[0] == -1:
            error = message[1]
            log.info("gallery-dl failed: %s", redact(error.get("error", "unknown")))
            raise extractor_error(error.get("message", ""))
    entries = [msg for msg in messages if msg[0] == Message.Url]
    if not entries:
        raise DownloadFailed("Couldn't find any photo or video in that post.")
    metadata = entries[0][2]
    if slideshow:
        entries = [entry for entry in entries if entry[2].get("type") == "image"]
        if not entries:
            raise DownloadFailed("Couldn't find any photos in that slideshow.")
        metadata = entries[0][2]
    elif len(entries) != metadata["count"]:
        raise DownloadFailed("Couldn't read the entire carousel.")
    visuals = [entry for entry in entries if not entry[2].get("audio_url")]
    if not visuals:
        raise DownloadFailed("Couldn't find any photo or video in that post.")
    files = []
    skipped = []
    with yt_dlp.YoutubeDL(_ydl_options(workdir)) as ydl:
        for index, (_, media_url, item) in enumerate(visuals, 1):
            video = bool(item.get("video_url"))
            path = workdir / f"{index}.{'mp4' if video else 'jpg'}"
            try:
                files.append(_download_media(ydl, media_url, path, video))
            except DownloadFailed as exc:
                if len(visuals) == 1:
                    raise
                skipped.append(f"Item {item.get('num', index)} skipped: {exc}")
    if not files:
        raise DownloadFailed("\n".join(skipped))
    if slideshow:
        return Post(files, metadata.get("user"), metadata.get("desc"), tuple(skipped))
    return Post(files, metadata.get("username"), metadata.get("description"), tuple(skipped))


_POST = re.compile(r"/(?!share/)(?:[\w.]+/)?(?:p|reels?|tv)/[\w-]+/?")
_SHARE = re.compile(r"/share/(?:p/|reels?/|tv/)?[\w-]+/?")


def _fetch(url: str, workdir: Path, browser: str | None = None) -> Post:
    path = urlsplit(url).path
    if re.fullmatch(r"(/[\w.]*)?/?", path):  # the home page or a profile: yt-dlp's own error says neither
        raise DownloadFailed("That link isn't supported. Send a link to an individual post.")
    supported = _POST.fullmatch(path) or _SHARE.fullmatch(path)
    if supported:
        url = "https://www.instagram.com" + path
    try:
        return _fetch_ytdlp(url, workdir)
    except LoginRequired:
        if not browser or not supported:
            raise

    log.info("Instagram retry with browser cookies")
    cookies = workdir / "cookies.txt"
    try:
        _export_cookies(browser, cookies)
        if _SHARE.fullmatch(path):
            # gallery-dl's JSON mode doesn't follow share links, so give both tools the post's own URL.
            with yt_dlp.YoutubeDL(_ydl_options(workdir) | {"cookiefile": str(cookies)}) as ydl:
                url = _resolve_share(ydl, url)
            path = urlsplit(url).path
        if re.fullmatch(r"/(?:[\w.]+/)?p/[\w-]+/?", path):
            try:
                return _gallery_post(url, workdir, cookies)
            except LoginRequired:
                log.info("gallery-dl requires login, trying yt-dlp with browser cookies")
        return _fetch_ytdlp(url, workdir, cookies)
    finally:
        cookies.unlink(missing_ok=True)  # don't keep the session on disk during the upload


def _export_cookies(browser: str, path: Path) -> None:
    """Write the browser's Instagram cookies to path, giving up after COOKIE_TIMEOUT."""
    process = subprocess.Popen(
        [sys.executable, "-m", "medier.cookies", browser, str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,  # so the group, including a waiting `security` command, can be killed
        # yt-dlp copies the whole cookie database here; a killed child leaves it, so keep it in the workdir
        env={**os.environ, "TMPDIR": str(path.parent)},
    )
    try:
        _, stderr = process.communicate(timeout=COOKIE_TIMEOUT)
        reason = (stderr.decode(errors="replace").strip().splitlines() or ["unknown error"])[-1]
    except subprocess.TimeoutExpired:
        reason = f"no answer after {COOKIE_TIMEOUT} s (unanswered Keychain prompt?)"
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
    if process.returncode:
        log.info("reading browser cookies failed: %s", redact(reason))
        raise DownloadFailed("That post needs a login, and I couldn't read an Instagram login from the browser.")


def _resolve_share(ydl: yt_dlp.YoutubeDL, url: str) -> str:
    # yt-dlp needs the post shortcode, not the share token.
    try:
        with ydl.urlopen(url) as response:
            target = urlsplit(response.url)
    except (RequestError, OSError) as exc:
        raise extractor_error(str(exc)) from exc
    instagram = target.hostname in {"www.instagram.com", "instagram.com", "m.instagram.com"}
    # A refused visitor is sent to the login page, or to the home page with the wanted page in ?next=.
    if instagram and (
        target.path.startswith("/accounts/login") or (target.path == "/" and "next" in parse_qs(target.query))
    ):
        raise LoginRequired(LOGIN_OR_REMOVED)
    if not instagram or not _POST.fullmatch(target.path):
        raise DownloadFailed("Couldn't resolve that share link. Send the original Instagram post link.")
    return "https://www.instagram.com" + target.path


def _yt_item(ydl: yt_dlp.YoutubeDL, entry: dict[str, Any], path: Path) -> MediaFile:
    if entry.get("formats"):
        try:
            result = ydl.process_ie_result(entry, download=True)
            media = _downloaded_video(result)
        except DownloadError as exc:
            raise extractor_error(str(exc)) from exc
        if media is None:
            selected = (result.get("requested_downloads") or [result])[0]
            raise TooLarge("The video exceeds Telegram's 50 MB limit." + _media_link(selected, result.get("formats")))
        return media
    url = best_photo_url(entry)
    if not url:
        raise DownloadFailed("Couldn't find any photo or video in that post.")
    return _download_media(ydl, url, path, False)


def _fetch_ytdlp(url: str, workdir: Path, cookies: Path | None = None) -> Post:
    options = _ydl_options(workdir)
    if cookies:
        options["cookiefile"] = str(cookies)
    with yt_dlp.YoutubeDL(options) as ydl:
        if _SHARE.fullmatch(urlsplit(url).path):
            url = _resolve_share(ydl, url)
        try:
            # Keep photo entries that yt-dlp would discard for having no video formats.
            info = ydl.extract_info(url, download=False, process=False)
            if not info:
                raise DownloadFailed("Couldn't read that post.")
            if "entries" in info and not _POST.fullmatch(urlsplit(url).path):
                raise DownloadFailed("Send a link to an individual Instagram post.")
            entries = list(info["entries"]) if "entries" in info else [info]
        except DownloadError as exc:
            raise extractor_error(str(exc)) from exc
        if not entries:
            raise DownloadFailed("Couldn't find any photo or video in that post.")
        files = []
        skipped = []
        for index, entry in enumerate(entries, 1):
            try:
                files.append(_yt_item(ydl, entry or {}, workdir / f"{index}.jpg"))
            except DownloadFailed as exc:
                if len(entries) == 1:
                    raise
                skipped.append(f"Item {index} skipped: {exc}")
        if not files:
            raise DownloadFailed("\n".join(skipped))
        first = entries[0] or {}
        return Post(
            files=files,
            uploader=info.get("channel") or first.get("channel") or info.get("uploader") or first.get("uploader"),
            caption=info.get("description") or first.get("description"),
            skipped=tuple(skipped),
        )


def _needs_login(text: str) -> bool:
    markers = (
        "login",
        "log in",
        "logged-in",
        "do not have permission",
        "private",
        "registered users",
        "unauthorized",
        "isn't available to everyone",
        "for the authentication",
    )
    return bool(re.search(r"\b401\b", text)) or any(marker in text for marker in markers)


async def fetch_slides(url: str, workdir: Path) -> Post:
    return await _worker(_gallery_post, url, workdir, slideshow=True)


async def fetch(url: str, workdir: Path, *, browser: str | None = None) -> Post:
    return await _worker(_fetch, url, workdir, browser)


async def _worker(function, *args, **kwargs) -> Post:
    """Download the post's media into workdir. Runs extraction in a worker thread.

    A thread can't be interrupted, so if this is cancelled it still waits for the worker to finish
    before re-raising: the caller must not delete workdir or free its download slot while the worker writes.
    """
    worker = asyncio.ensure_future(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.wait([worker])
            except asyncio.CancelledError:
                continue  # cancelled again: keep waiting, the thread is still writing
        if not worker.cancelled():
            worker.exception()  # mark retrieved; the cancellation below is what the caller sees
        raise
