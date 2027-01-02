"""Download a single Facebook reel using yt-dlp's Facebook extractors."""

import logging
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from yt_dlp import YoutubeDL
from yt_dlp.networking.exceptions import RequestError
from yt_dlp.utils import DownloadError

from medier.compress import SOURCE_LIMIT, direct_link
from medier.download import LOGIN_OR_REMOVED, LoginRequired, SiteError, redact, site_error
from medier.tiktok import quiet_logger
from medier.video import TELEGRAM_VIDEO_LIMIT, VideoError, VideoTooLarge

_HOSTS = {"facebook.com", "www.facebook.com", "m.facebook.com", "web.facebook.com"}
_REEL = re.compile(r"/reels?/(\d+)/?")
_SHARE = re.compile(r"/share/[rv]/[\w-]+/?")

log = logging.getLogger(__name__)


def _reel_id(url: str) -> str | None:
    parts = urlsplit(url)
    match = _REEL.fullmatch(parts.path) if parts.hostname in _HOSTS else None
    return match and match[1]


def _is_h264(path: Path) -> bool:
    try:
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name",
                "-of",
                "csv=p=0",
                str(path),
            ],
            check=True,
            capture_output=True,
            timeout=10,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.stdout.strip() == "h264"


def download_facebook(url: str, folder: Path) -> tuple[Path, str | None]:
    options = {
        "allowed_extractors": [r"facebook", r"facebook:reel"],
        # Both are complete files with the reel's audio, but yt-dlp doesn't know their codecs. HD can be
        # VP9 or AV1, which many iPhones can't play, so fetch the small SD copy too and choose below.
        "format": "hd,sd",
        "logger": quiet_logger,
        "max_filesize": SOURCE_LIMIT,
        "noplaylist": True,
        "outtmpl": str(folder / "%(format_id)s.mp4"),
        "socket_timeout": 15,
        "retries": 2,
        "extractor_retries": 2,
    }
    try:
        with YoutubeDL(options) as downloader:
            path = urlsplit(url).path
            if urlsplit(url).hostname in _HOSTS and _SHARE.fullmatch(path):
                # The app's Share button gives a token that redirects to the reel.
                with downloader.urlopen("https://www.facebook.com" + path) as response:
                    url = response.url
                target = urlsplit(url)
                # A share token that is invalid, expired or login-walled stays on /share/ or ends on /login.
                if target.hostname in _HOSTS and (_SHARE.fullmatch(target.path) or target.path.startswith("/login")):
                    raise LoginRequired(LOGIN_OR_REMOVED)
            reel_id = _reel_id(url)
            if not reel_id:
                raise SiteError("That Facebook link isn't supported. Send a link to a reel.")
            # Rebuild the URL without credentials, custom ports, or tracking parameters.
            info = downloader.extract_info(f"https://www.facebook.com/reel/{reel_id}", download=True)
    except (DownloadError, RequestError) as exc:
        log.info("yt-dlp: %s", redact(str(exc)))
        raise site_error(str(exc)) or VideoError("Facebook could not provide a downloadable reel") from None

    links = {item["format_id"]: item.get("url") for item in info.get("requested_downloads") or []}
    copies = [path for path in (folder / "hd.mp4", folder / "sd.mp4") if path.is_file()]
    if not copies:
        # yt-dlp skips files over max_filesize without raising an error.
        raise VideoTooLarge(direct_link(links.get("sd") or links.get("hd")))
    playable = [path for path in copies if _is_h264(path)]
    if not playable:
        raise VideoError("Facebook offers no H.264 copy of this reel")
    # Prefer a copy that needs no conversion.
    path = next((path for path in playable if path.stat().st_size <= TELEGRAM_VIDEO_LIMIT), playable[0])
    return path, links.get(path.stem)
