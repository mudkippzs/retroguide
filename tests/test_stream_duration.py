"""Resetting caption timestamps must not extend a live programme's slot."""
import json
import shutil
import subprocess

import pytest

from tvguide.stream.server import _ffmpeg_cmd


pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="ffmpeg and ffprobe required",
)


@pytest.mark.parametrize("subs", [False, True])
@pytest.mark.parametrize("start", [0, 5])
def test_seeked_stream_respects_remaining_slot(tmp_path, subs, start):
    source = tmp_path / "source.mkv"
    captions = tmp_path / "captions.srt"
    captions.write_text("1\n00:00:06,000 --> 00:00:08,000\nCAPTION\n")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
         "color=black:s=160x90:r=10:d=12", "-f", "lavfi", "-i",
         "anullsrc=r=48000:cl=stereo", "-i", str(captions),
         "-map", "0:v", "-map", "1:a", "-map", "2:s", "-t", "12",
         "-c:v", "ffv1", "-c:a", "pcm_s16le", "-c:s", "srt",
         "-output_ts_offset", str(start), str(source)],
        check=True, capture_output=True, timeout=15,
    )
    command = _ffmpeg_cmd(str(source), 4, 3, True, subs=subs,
                          tmpdir=str(tmp_path), normalize_audio=False)
    result = subprocess.run(command, check=True, capture_output=True, timeout=15)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_packets", "-select_streams", "v",
         "-of", "json", "pipe:0"],
        input=result.stdout, check=True, capture_output=True, timeout=10,
    )
    packets = json.loads(probe.stdout)["packets"]
    # Packet count is independent of fragmented-MP4 AAC priming/start offsets.
    assert 29 <= len(packets) <= 31, f"Expected 3 seconds, got {len(packets)} video frames"
