"""Prepare and send videos within a temporary directory owned by each job."""

import asyncio
import json
import math
import subprocess
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from aiogram.types import FSInputFile, Message

from medier.compress import UPLOAD_LIMIT, direct_link, fit_video

TELEGRAM_VIDEO_LIMIT = UPLOAD_LIMIT
# aiogram's default 60 s covers the whole request, too short to upload media on a slow connection.
UPLOAD_TIMEOUT = 300


class VideoError(Exception):
    """A media job could not produce a playable video."""


class VideoTooLarge(VideoError):
    """The prepared video exceeds the hosted Telegram upload limit."""


def _prepare_video(download: Callable[[str, Path], tuple[Path, str | None]], url: str, folder: Path) -> dict[str, int]:
    source, url = download(url, folder)
    if not source.is_file() and url:
        raise VideoTooLarge(direct_link(url))
    if not source.is_file():
        raise VideoError("The download did not produce a video")

    video = folder / "video.mp4"
    thumbnail = folder / "thumbnail.jpg"
    try:
        # A local MP4 remux moves the index before the media for progressive playback.
        # Generate a JPEG from the first frame without making another network request.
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
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(video),
                "-map",
                "0:v:0",
                "-frames:v",
                "1",
                "-vf",
                "scale=320:320:force_original_aspect_ratio=decrease",
                "-q:v",
                "5",
                "-update",
                "1",
                str(thumbnail),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
        probe = subprocess.run(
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
                str(video),
            ],
            check=True,
            capture_output=True,
            timeout=10,
        )
        metadata = json.loads(probe.stdout)
        stream = metadata["streams"][0]
        duration = math.ceil(float(metadata["format"]["duration"]))
        fitted = fit_video(video, duration, TELEGRAM_VIDEO_LIMIT)
        if not fitted:
            raise VideoTooLarge(direct_link(url))
        if fitted != video:
            fitted.replace(video)
        return {
            "width": stream["width"],
            "height": stream["height"],
            "duration": duration,
        }
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, OverflowError):
        raise VideoError("Could not prepare the video for Telegram") from None


async def download_and_send_video(
    message: Message, url: str, download: Callable[[str, Path], tuple[Path, str | None]], slots: asyncio.Semaphore
) -> None:
    """Hold a slot while downloading and converting, not while uploading."""
    with TemporaryDirectory(prefix="medier-") as directory:
        folder = Path(directory)
        async with slots:
            worker = asyncio.create_task(asyncio.to_thread(_prepare_video, download, url, folder))
            try:
                metadata = await asyncio.shield(worker)
            except asyncio.CancelledError:
                # Cancellation cannot stop the thread. Wait for its writes before removing the folder.
                with suppress(Exception):
                    await worker
                raise

        video = folder / "video.mp4"
        if video.stat().st_size > TELEGRAM_VIDEO_LIMIT:
            raise VideoTooLarge

        thumbnail = folder / "thumbnail.jpg"
        method = message.reply_video(
            FSInputFile(video),
            thumbnail=FSInputFile(thumbnail) if thumbnail.is_file() and thumbnail.stat().st_size < 200_000 else None,
            supports_streaming=True,
            **metadata,
        )
        await message.bot(method, request_timeout=UPLOAD_TIMEOUT)
