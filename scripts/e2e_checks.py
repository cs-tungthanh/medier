"""Offline contracts for the opt-in suite. Run with the e2e dependency group."""

from types import SimpleNamespace

import pytest
from e2e import CheckFailed, verify

VIDEO = SimpleNamespace(video=True, photo=None, file=SimpleNamespace(size=100))
PHOTO = SimpleNamespace(video=None, photo=True, grouped_id=123, file=SimpleNamespace(size=50))


@pytest.mark.parametrize(
    ("name", "logs"),
    [
        ("cache", "cache replay complete"),
        ("large", "compressed video source_bytes=53000000 output_bytes=100"),
        ("cookies", "Instagram retry with browser"),
    ],
)
def test_requires_bot_evidence(name, logs):
    verify(name, "video", 1, [VIDEO], logs)
    with pytest.raises(CheckFailed):
        verify(name, "video", 1, [VIDEO], "")


def test_slideshow_requires_one_complete_album():
    verify("slideshow", "photo", 6, [PHOTO] * 6, "")
    with pytest.raises(CheckFailed):
        verify("slideshow", "photo", 6, [PHOTO] * 5, "")
    with pytest.raises(CheckFailed):
        verify("slideshow", "photo", 2, [PHOTO, SimpleNamespace(grouped_id=321)], "")


def test_rejects_wrong_media_and_oversized_output():
    with pytest.raises(CheckFailed):
        verify("reel", "video", 1, [PHOTO], "")
    with pytest.raises(CheckFailed):
        verify("reel", "video", 1, [SimpleNamespace(video=True, file=SimpleNamespace(size=53000000))], "")
