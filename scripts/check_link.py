"""Exercise the production download path without Telegram credentials."""

import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from medier.download import _fetch, _gallery_post
from medier.links import Platform, classify
from medier.tiktok import Slideshow, download_tiktok
from medier.video import _prepare_video


def check(folder: Path):
    link = classify(os.environ.get("URL", ""))
    if link.platform == Platform.INSTAGRAM:
        post = _fetch(link.url, folder, os.getenv("COOKIES_FROM_BROWSER") or None)
    elif link.platform == Platform.TIKTOK:
        try:
            _prepare_video(download_tiktok, link.url, folder)
        except Slideshow as slides:
            post = _gallery_post(slides.url, folder, slideshow=True)
        else:
            print("video bytes:", (folder / "video.mp4").stat().st_size)
            return
    else:
        raise SystemExit("Set URL to an Instagram or TikTok post.")
    for media in post.files:
        print(media.kind, "bytes:", media.path.stat().st_size)
    if post.skipped:
        raise SystemExit(f"{len(post.skipped)} items skipped")


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    with TemporaryDirectory(prefix="medier-check-") as folder:
        try:
            check(Path(folder))
        except Exception as exc:
            raise SystemExit(f"Download failed ({type(exc).__name__})") from None
