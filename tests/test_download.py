import pytest

from medier import download
from medier.download import Kind, TooLarge, _downloaded_video, _explain, _first_entry, best_photo_url


def test_best_photo_url_takes_last_thumbnail():
    info = {"thumbnails": [{"url": "s150"}, {"url": "s640"}, {"url": "original"}]}
    assert best_photo_url(info) == "original"


def test_best_photo_url_falls_back_to_thumbnail_field():
    assert best_photo_url({"thumbnails": [{"id": "0"}], "thumbnail": "only"}) == "only"
    assert best_photo_url({}) is None


def test_first_entry_of_playlist():
    assert _first_entry({"entries": [None, {"id": "a"}, {"id": "b"}]}) == {"id": "a"}
    assert _first_entry({"id": "single"}) == {"id": "single"}


def test_downloaded_video_uses_reported_values_when_probe_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(download, "probe", lambda path: (None, None, None))
    path = tmp_path / "v.mp4"
    path.write_bytes(b"x" * 10)
    entry = {"requested_downloads": [{"filepath": str(path)}], "width": 720, "height": 1280, "duration": 14.6}
    media = _downloaded_video(entry)
    assert (media.kind, media.width, media.height, media.duration) == (Kind.VIDEO, 720, 1280, 15)


def test_downloaded_video_prefers_probed_values(tmp_path, monkeypatch):
    monkeypatch.setattr(download, "probe", lambda path: (1080, 1920, 30))
    path = tmp_path / "v.mp4"
    path.write_bytes(b"x")
    media = _downloaded_video({"requested_downloads": [{"filepath": str(path)}], "width": 720, "duration": None})
    assert (media.width, media.height, media.duration) == (1080, 1920, 30)


def test_probe_on_non_video_returns_nones(tmp_path):
    path = tmp_path / "not-a-video.mp4"
    path.write_bytes(b"garbage")
    assert download.probe(path) == (None, None, None)


def test_downloaded_video_missing_file(tmp_path):
    assert _downloaded_video({"requested_downloads": [{"filepath": str(tmp_path / "nope.mp4")}]}) is None
    assert _downloaded_video({}) is None


def test_downloaded_video_too_large(tmp_path, monkeypatch):
    monkeypatch.setattr(download, "MAX_UPLOAD_BYTES", 5)
    path = tmp_path / "v.mp4"
    path.write_bytes(b"x" * 10)
    with pytest.raises(TooLarge):
        _downloaded_video({"requested_downloads": [{"filepath": str(path)}]})


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("ERROR: This content is only available for registered users", "needs a login"),
        ("ERROR: You have exceeded the rate-limit", "rate-limiting"),
        ("ERROR: HTTP Error 404: Not Found", "doesn't exist"),
        ("ERROR: something else", "Couldn't download"),
    ],
)
def test_explain(error, expected):
    assert expected in _explain(error)
