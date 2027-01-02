import json
import logging
import shutil
import subprocess

import pytest

from medier.video import VideoTooLarge, _prepare_video


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs FFmpeg and ffprobe")
def test_prepare_video_preserves_audio_and_creates_streaming_mp4_and_thumbnail(tmp_path):
    source = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=160x320:r=10",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440",
            "-t",
            "1",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
        capture_output=True,
        timeout=15,
    )

    metadata = _prepare_video(lambda _url, _folder: (source, None), "https://example.com/video", tmp_path)

    assert metadata == {"width": 160, "height": 320, "duration": 1}
    video = tmp_path / "video.mp4"
    payload = video.read_bytes()
    assert payload.index(b"moov") < payload.index(b"mdat")
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=codec_name",
            "-of",
            "json",
            str(video),
        ],
        check=True,
        capture_output=True,
        timeout=10,
    )
    assert json.loads(probe.stdout)["streams"] == [{"codec_name": "aac"}]
    jpeg = (tmp_path / "thumbnail.jpg").read_bytes()
    assert jpeg.startswith(b"\xff\xd8")
    assert len(jpeg) < 200_000


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs FFmpeg")
def test_large_video_is_reencoded_within_budget(tmp_path, caplog):
    from medier.compress import fit_video

    source = tmp_path / "input.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=640x480:r=30",
            "-t",
            "2",
            "-c:v",
            "mpeg4",
            "-q:v",
            "1",
            str(source),
        ],
        check=True,
    )
    assert source.stat().st_size > 200_000
    caplog.set_level(logging.INFO, logger="medier.compress")
    result = fit_video(source, 2, 200_000)
    assert result and 0 < result.stat().st_size <= 200_000
    assert result.read_bytes().index(b"moov") < result.read_bytes().index(b"mdat")
    sizes = f"source_bytes={source.stat().st_size} output_bytes={result.stat().st_size}"
    assert f"compressed video {sizes}" in caplog.messages  # make e2e looks for this


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs FFmpeg and ffprobe")
@pytest.mark.parametrize("converted", [True, False])
def test_prepare_video_uses_the_fitted_file_or_offers_the_link(monkeypatch, tmp_path, converted):
    source = tmp_path / "source.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64", "-t", "1", "-c:v", "mpeg4", str(source)],
        check=True,
        capture_output=True,
        timeout=15,
    )

    def fit(video, _duration, _limit):
        if not converted:
            return None
        fitted = video.with_name("fitted.mp4")
        fitted.write_bytes(b"fitted")
        return fitted

    monkeypatch.setattr("medier.video.fit_video", fit)

    def download(_url, _folder):
        return source, "https://cdn/clip.mp4"

    if converted:
        _prepare_video(download, "https://example.com/video", tmp_path)
        assert (tmp_path / "video.mp4").read_bytes() == b"fitted"
    else:
        with pytest.raises(VideoTooLarge, match="https://cdn/clip.mp4"):
            _prepare_video(download, "https://example.com/video", tmp_path)


@pytest.mark.parametrize("error", [subprocess.TimeoutExpired("ffmpeg", 180), FileNotFoundError("ffmpeg")])
def test_failed_conversion_is_logged(tmp_path, monkeypatch, caplog, error):
    from medier import compress

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(compress.subprocess, "run", fail)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x" * 2_000_000)
    with caplog.at_level(logging.WARNING, logger="medier.compress"):
        assert compress.fit_video(source, 1, 1_000_000) is None
    assert [r.getMessage() for r in caplog.records if r.name == "medier.compress"] == [
        f"video conversion failed: {type(error).__name__}"
    ]
