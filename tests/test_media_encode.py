"""Stream encode_chain: audio normalization wiring."""
from __future__ import annotations

import pytest

from tvguide.stream.media import encode_chain
from tvguide.util.audio_norm import AUDIO_NORM


def test_encode_chain_includes_dynaudnorm(tmp_path, monkeypatch):
    media = tmp_path / "show.mkv"
    media.write_bytes(b"0" * 64)
    monkeypatch.setattr("tvguide.stream.media.english_audio_map",
                        lambda _p: "0:a:0")
    monkeypatch.setattr("tvguide.stream.media.english_subtitle",
                        lambda _p: (None, -1))
    _pre, post = encode_chain(str(media), transcode=True, subs=False,
                              tmpdir=None, normalize_audio=True)
    assert "-af" in post
    af = post[post.index("-af") + 1]
    assert AUDIO_NORM in af
    assert any("setpts=PTS-STARTPTS" in str(x) for x in post)
    assert "asetpts=PTS-STARTPTS" in af


def test_encode_chain_can_disable_norm(tmp_path, monkeypatch):
    media = tmp_path / "show.mkv"
    media.write_bytes(b"0" * 64)
    monkeypatch.setattr("tvguide.stream.media.english_audio_map",
                        lambda _p: "0:a:0")
    monkeypatch.setattr("tvguide.stream.media.english_subtitle",
                        lambda _p: (None, -1))
    _pre, post = encode_chain(str(media), transcode=True, subs=False,
                              tmpdir=None, normalize_audio=False)
    assert "-af" in post
    af = post[post.index("-af") + 1]
    assert AUDIO_NORM not in af
    assert "asetpts=PTS-STARTPTS" in af


@pytest.mark.parametrize("kind", ["text", "bitmap"])
@pytest.mark.parametrize("normalize", [False, True])
def test_caption_composition_precedes_timestamp_reset(
        tmp_path, monkeypatch, kind, normalize):
    source = tmp_path / "source.mkv"
    source.touch()
    monkeypatch.setattr("tvguide.stream.media.english_audio_map",
                        lambda _p: "0:a:1")
    monkeypatch.setattr("tvguide.stream.media.english_subtitle",
                        lambda _p: (kind, 2))
    pre, post = encode_chain(str(source), False, True, str(tmp_path),
                             normalize_audio=normalize)
    assert pre == ["-copyts"]
    option = "-vf" if kind == "text" else "-filter_complex"
    graph = post[post.index(option) + 1]
    compositor = "subtitles=" if kind == "text" else "overlay"
    assert graph.index(compositor) < graph.index("setpts=PTS-STARTPTS")
    assert ("si=2" if kind == "text" else "[0:s:2]") in graph
    audio = graph if kind == "bitmap" and normalize else post[post.index("-af") + 1]
    assert "asetpts=PTS-STARTPTS" in audio
    assert (AUDIO_NORM in audio) is normalize
    assert "libx264" in post
