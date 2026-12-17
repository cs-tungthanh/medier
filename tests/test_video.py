import json
import shutil
import subprocess

import pytest

from medier.video import _prepare_video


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

    metadata = _prepare_video(lambda _url, _folder: source, "https://example.com/video", tmp_path)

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
