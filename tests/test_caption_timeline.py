"""Generated-media regressions: captions must follow the source, not a new seek.

No library media is used. A white cue and audio pulse occur at source 6–8s.
Inspect decoded pixels/samples, not just ffmpeg command spelling.
"""
from __future__ import annotations

import array
import json
import re
import shutil
import struct
import subprocess
from types import SimpleNamespace

import pytest

from tvguide.stream import hls, media, vod
from tvguide.stream.server import _ffmpeg_cmd


def _run(*args):
    result = subprocess.run(
        list(map(str, args)), capture_output=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    return result.stdout


def _probe(path):
    return json.loads(_run(
        "ffprobe", "-v", "error", "-show_streams", "-show_format",
        "-of", "json", path))


@pytest.fixture(scope="module")
def caption_sources(tmp_path_factory):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("generated caption fixtures require ffmpeg and ffprobe")
    root = tmp_path_factory.mktemp("caption-source")
    srt = root / "cue.srt"
    srt.write_text("1\n00:00:06,000 --> 00:00:08,000\nCAPTION TIMELINE\n")
    sources = {}
    for start in (0, 5):
        source = root / f"source-{start}.mkv"
        _run(
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
            "-f", "lavfi", "-i", "color=black:s=320x180:r=10:d=12",
            "-f", "lavfi", "-i",
            "aevalsrc=if(between(t\\,6\\,8)\\,0.2*sin(2*PI*440*t)\\,0):s=48000:d=12",
            "-i", srt, "-map", "0:v", "-map", "1:a", "-map", "2:s",
            "-c:v", "ffv1", "-c:a", "pcm_s16le", "-c:s", "srt",
            "-metadata:s:s:0", "language=eng", "-output_ts_offset", start,
            source)
        assert float(_probe(source)["format"]["start_time"]) == start
        sources[start] = source
    # An early subtitle can precede both A/V streams. It must not be mistaken
    # for the A/V origin when normalizing native VTT's clock.
    early_srt = root / "early.srt"
    early_srt.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nEARLY\n\n"
        "2\n00:00:11,000 --> 00:00:13,000\nCAPTION TIMELINE\n")
    early = root / "early.mkv"
    _run("ffmpeg", "-v", "error", "-copyts", "-i", sources[5],
         "-i", early_srt, "-map", "0:v", "-map", "0:a", "-map", "1:s",
         "-c", "copy", early)
    assert float(_probe(early)["format"]["start_time"]) == 5
    sources["early"] = early
    return sources


@pytest.fixture(scope="module")
def bitmap_sources(caption_sources, tmp_path_factory):
    """Make a tiny PGS display set directly; ffmpeg cannot encode text to PGS."""
    root = tmp_path_factory.mktemp("caption-bitmap")
    sup = root / "cue.sup"

    def packet(time, kind, payload):
        return (b"PG" + struct.pack(">IIBH", time * 90000, 0, kind, len(payload))
                + payload)

    def composition(time, number, visible):
        payload = struct.pack(">HHBHBBBB", 320, 180, 0x10, number,
                              0x80 if number == 0 else 0, 0, 0, int(visible))
        if visible:
            payload += struct.pack(">HBBHH", 0, 0, 0, 100, 140)
        return packet(time, 0x16, payload)

    # Opaque white rectangle against a transparent palette background.
    rle = bytes([0, 0xC0, 80, 1, 0, 0]) * 20
    object_data = struct.pack(">HBB", 0, 0, 0xC0)
    object_data += (len(rle) + 4).to_bytes(3, "big")
    object_data += struct.pack(">HH", 80, 20) + rle
    sup.write_bytes(
        composition(6, 0, True)
        + packet(6, 0x17, struct.pack(">BBHHHH", 1, 0, 100, 140, 80, 20))
        + packet(6, 0x14, bytes([0, 0, 0, 16, 128, 128, 0,
                               1, 235, 128, 128, 255]))
        + packet(6, 0x15, object_data) + packet(6, 0x80, b"")
        + composition(8, 1, False) + packet(8, 0x80, b""))
    sources = {}
    for start in (0, 5):
        source = root / f"bitmap-{start}.mkv"
        _run("ffmpeg", "-v", "error", "-copyts",
             "-i", caption_sources[0], "-i", sup,
             "-map", "0:v", "-map", "0:a", "-map", "1:s",
             "-c", "copy", "-output_ts_offset", start, source)
        assert media.english_subtitle(str(source)) == ("bitmap", 0)
        sources[start] = source
    return sources


def _caption_times(path, seek=0):
    # 320x180 greyscale: a black frame has no pixels above 100. The only
    # light object in this fixture is the libass cue.
    raw = _run("ffmpeg", "-v", "error", "-i", path, "-ss", seek, "-map", "0:v:0",
               "-vf", "setpts=PTS-STARTPTS,fps=10,scale=320:180", "-pix_fmt", "gray",
               "-f", "rawvideo", "pipe:1")
    size = 320 * 180
    return [i / 10 for i in range(len(raw) // size)
            if sum(value > 100 for value in raw[i * size:(i + 1) * size]) > 50]


def _assert_cue(path, expected, duration=2):
    times = _caption_times(path)
    assert times, "caption never appears in decoded video"
    assert times[0] == pytest.approx(expected, abs=0.15), times
    assert times[-1] == pytest.approx(expected + duration - 0.1, abs=0.15), times
    _assert_audio_pulse(path, expected, duration)


def _assert_audio_pulse(path, expected, duration=2):
    streams = _probe(path)["streams"]
    video_start = next(float(s["start_time"]) for s in streams
                       if s["codec_type"] == "video")
    # Preserve timestamp gaps while decoding audio. Fragmented MP4 can give
    # the AAC priming packet PTS 0 and the next packet PTS 0.2; simply joining
    # raw decoded samples would erase that gap and claim a false AV offset.
    raw = _run("ffmpeg", "-v", "error", "-copyts", "-i", path, "-map", "0:a:0",
               "-af", "aresample=async=1:first_pts=0",
               "-ac", "1", "-ar", "8000", "-f", "f32le", "pipe:1")
    samples = array.array("f", raw)
    audible = [i / 8000 for i, value in enumerate(samples) if abs(value) > 0.02]
    assert audible[0] - video_start == pytest.approx(expected, abs=0.12)
    assert audible[-1] - video_start == pytest.approx(expected + duration, abs=0.12)


@pytest.mark.parametrize("start", [0, 5])
@pytest.mark.parametrize("normalize", [False, True])
@pytest.mark.parametrize("seek", [4, 7])
def test_mp4_input_seek_uses_source_caption_time(
        caption_sources, tmp_path, start, normalize, seek):
    cmd = _ffmpeg_cmd(str(caption_sources[start]), seek, 0, True, subs=True,
                      tmpdir=str(tmp_path), normalize_audio=normalize)
    output = tmp_path / "seek.mp4"
    output.write_bytes(_run(*cmd))
    _assert_cue(output, max(0, 6 - seek), min(2, 8 - seek))


@pytest.mark.parametrize("start", [0, 5])
@pytest.mark.parametrize("normalize", [False, True])
def test_vod_burn_cue_after_scrub(caption_sources, tmp_path, start, normalize):
    cfg = SimpleNamespace(stream=SimpleNamespace(
        normalize_audio=normalize, vod_dir=str(tmp_path)))
    session = vod.VodSession("ep:1+subs", str(caption_sources[start]), 12, cfg)
    try:
        assert session.proc.wait(timeout=60) == 0
        _assert_cue(session.dir / "v.m3u8", 6)
        # Decode an actual seek into the completed VOD rendition, matching a
        # scrub within the already-transcoded HLS timeline.
        scrubbed = _caption_times(session.dir / "v.m3u8", seek=4)
        assert scrubbed[0] == pytest.approx(2, abs=0.15)
        assert scrubbed[-1] == pytest.approx(3.9, abs=0.15)
    finally:
        session.stop()


@pytest.mark.parametrize("start", [0, 5, "early"])
@pytest.mark.parametrize("normalize", [False, True])
def test_native_vtt_source_origin(caption_sources, tmp_path, start, normalize):
    cfg = SimpleNamespace(stream=SimpleNamespace(
        normalize_audio=normalize, vod_dir=str(tmp_path)))
    session = vod.VodSession("ep:1", str(caption_sources[start]), 12, cfg)
    try:
        assert session.proc.wait(timeout=60) == 0
        playlist = session.read_file("s.m3u8").decode()
        names = [line for line in playlist.splitlines()
                 if line and not line.startswith("#")]
        text = "\n".join(session.read_file(name).decode() for name in names)
        cue = re.search(
            r"(\d+):(\d+\.\d+) --> (\d+):(\d+\.\d+)\nCAPTION TIMELINE", text)
        assert cue, text
        begin = int(cue[1]) * 60 + float(cue[2])
        end = int(cue[3]) * 60 + float(cue[4])
        streams = _probe(session.dir / "v.m3u8")["streams"]
        video_start = next(float(s["start_time"]) for s in streams
                           if s["codec_type"] == "video")
        # With no timestamp map, WebVTT and MPEG-TS must share their origin.
        assert begin - video_start == pytest.approx(6, abs=0.03)
        assert end - video_start == pytest.approx(8, abs=0.03)
        _assert_audio_pulse(session.dir / "v.m3u8", 6)
    finally:
        session.stop()


@pytest.mark.parametrize("start", [0, 5])
@pytest.mark.parametrize("normalize", [False, True])
def test_live_hls_input_seek_caption_alignment(
        caption_sources, start, normalize):
    cfg = SimpleNamespace(stream=SimpleNamespace(
        normalize_audio=normalize, hls_list_size=10))
    program = SimpleNamespace(id=1, path=str(caption_sources[start]),
                              display_title="Generated timeline")
    session = hls.HlsSession("caption-test", program, 4, cfg, subs=True)
    try:
        assert session.proc.wait(timeout=45) == 0
        _assert_cue(session.playlist, 2)
    finally:
        session.stop()


@pytest.mark.parametrize("start", [0, 5])
@pytest.mark.parametrize("normalize", [False, True])
@pytest.mark.parametrize("seek", [4, 7])
def test_bitmap_input_seek_caption_alignment(
        bitmap_sources, tmp_path, start, normalize, seek):
    cmd = _ffmpeg_cmd(str(bitmap_sources[start]), seek, 0, True, subs=True,
                      tmpdir=str(tmp_path), normalize_audio=normalize)
    output = tmp_path / "bitmap.mp4"
    output.write_bytes(_run(*cmd))
    _assert_cue(output, max(0, 6 - seek), min(2, 8 - seek))


@pytest.mark.parametrize("start", [0, 5])
@pytest.mark.parametrize("normalize", [False, True])
def test_no_caption_timestamp_reset_is_unchanged(
        caption_sources, start, normalize, tmp_path):
    output = tmp_path / "no-captions.mp4"
    cmd = _ffmpeg_cmd(str(caption_sources[start]), 4, 0, True, subs=False,
                      normalize_audio=normalize)
    output.write_bytes(_run(*cmd))
    assert _caption_times(output) == []
    _assert_audio_pulse(output, 2)
