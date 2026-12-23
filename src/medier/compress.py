"""Bound the cost of fitting a video into one Telegram upload."""

import logging
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

UPLOAD_LIMIT = 50 * 1024 * 1024
SOURCE_LIMIT = UPLOAD_LIMIT * 4

log = logging.getLogger(__name__)


def direct_link(url: str | None) -> str:
    if url and len(url) < 3000:
        try:
            parts = urlsplit(url)
            if parts.scheme == "https" and parts.hostname and parts.username is None:
                return f" Direct media link (may expire): {url}"
        except ValueError:
            pass
    return ""


def fit_video(source: Path, duration: int | None, limit: int) -> Path | None:
    if source.stat().st_size <= limit:
        return source
    if not duration or duration < 1 or duration > 900 or source.stat().st_size > SOURCE_LIMIT:
        return None
    # Leave room for container overhead, bitrate variation and 96 kb/s audio.
    bitrate = int(limit * 8 * 0.88 / duration) - 96_000
    if bitrate < 300_000:
        return None
    output = source.with_suffix(".compressed.mp4")
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-f",
                "mov",
                "-i",
                str(source),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-vf",
                "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                "-pix_fmt",
                "yuv420p",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-b:v",
                str(bitrate),
                "-maxrate",
                str(bitrate),
                "-bufsize",
                str(bitrate * 2),
                "-c:a",
                "aac",
                "-b:a",
                "96k",
                "-movflags",
                "+faststart",
                str(output),
            ],
            timeout=180,
            check=True,
            capture_output=True,
        )
        if 0 < output.stat().st_size <= limit:
            logging.getLogger(__name__).info(
                "compressed video source_bytes=%s output_bytes=%s", source.stat().st_size, output.stat().st_size
            )
            return output
    except (OSError, subprocess.SubprocessError) as exc:
        # The type only: the message holds local paths.
        log.warning("video conversion failed: %s", type(exc).__name__)
    return None
