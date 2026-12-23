"""Download a single Facebook reel using yt-dlp's Facebook extractors."""

import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from yt_dlp import YoutubeDL
from yt_dlp.networking.exceptions import RequestError
from yt_dlp.utils import DownloadError

from medier.tiktok import quiet_logger
from medier.video import TELEGRAM_VIDEO_LIMIT, VideoError, VideoTooLarge

_HOSTS = {"facebook.com", "www.facebook.com", "m.facebook.com", "web.facebook.com"}
_REEL = re.compile(r"/reels?/(\d+)/?")
_SHARE = re.compile(r"/share/[rv]/[\w-]+/?")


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
        "max_filesize": TELEGRAM_VIDEO_LIMIT,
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
            reel_id = _reel_id(url)
            if not reel_id:
                raise VideoError("Not a Facebook reel link")
            # Rebuild the URL without credentials, custom ports, or tracking parameters.
            downloader.extract_info(f"https://www.facebook.com/reel/{reel_id}", download=True)
    except (DownloadError, RequestError):
        raise VideoError("Facebook could not provide a downloadable reel") from None

    copies = [path for path in (folder / "hd.mp4", folder / "sd.mp4") if path.is_file()]
    if not copies:
        # yt-dlp skips files over max_filesize without raising an error.
        raise VideoTooLarge
    for path in copies:
        if _is_h264(path):
            return path, None
    raise VideoError("Facebook offers no H.264 copy of this reel")
