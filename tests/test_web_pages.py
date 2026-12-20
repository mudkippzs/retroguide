"""Web surfaces: template injection and JS syntax (node --check when present).

A page whose script fails to parse renders chrome but never boots — exactly
the failure node --check catches and pytest alone can't see.
"""
from __future__ import annotations

import shutil
import subprocess

import pytest

from tvguide.stream import mobile, web

node = shutil.which("node")
needs_node = pytest.mark.skipif(node is None, reason="node not installed")


def _script(page: str) -> str:
    assert "<script>" in page and "</script>" in page
    return page.split("<script>", 1)[1].split("</script>", 1)[0]


def test_desktop_page_injects_tokens():
    page = web.render_app("cinema")
    assert "__TOKENS__" not in page and "__INITIAL__" not in page
    assert "--accent:#36e0c8" in page and '"cinema"' in page


def test_mobile_page_injects_tokens():
    page = mobile.render_mobile()
    assert "__TOKENS__" not in page and "__ERA__" not in page
    assert "--accent:#36e0c8" in page and "tab-binge" in page


def test_desktop_page_labels_air_times():
    page = web.render_app("cinema")
    assert "Program start, local clock time" in page
    assert "Started " in page
    assert "Ends " in page


def test_mobile_page_labels_air_times():
    page = mobile.render_mobile()
    assert "Program start, local clock time" in page
    assert "Started " in page
    assert "Ends " in page


def test_desktop_page_has_binge_mode():
    page = web.render_app("cinema")
    assert "id=binge" in page
    assert "id=bingepanel" in page
    assert "/api/catalog" in page
    assert "/api/queue" in page
    assert "playBinge" in page


def test_desktop_page_has_user_mode_and_categories():
    page = web.render_app("cinema")
    assert "id=catfilter" in page
    assert "id=usermode" in page
    assert "retro_hidden_ch" in page
    assert "adult-only" in page


def test_mobile_page_has_user_mode_and_categories():
    page = mobile.render_mobile()
    assert "id=catfilter" in page
    assert "id=usermode" in page
    assert "retro_hidden_ch" in page


def test_desktop_page_has_timeshift_controls():
    page = web.render_app("cinema")
    assert "id=golive" in page
    assert "id=startover" in page
    assert "enterTimeshift" in page
    assert "program_id" in page
    assert "/static/hls.min.js" in page


def test_mobile_page_has_timeshift_controls():
    page = mobile.render_mobile()
    assert "id=vb-start" in page
    assert "id=vb-live" in page
    assert "enterTimeshift" in page


def test_desktop_page_has_audio_output_controls():
    page = web.render_app("cinema")
    assert "id=audioout" in page
    assert "setSinkId" in page
    assert "selectAudioOutput" in page
    assert "webkitShowPlaybackTargetPicker" in page


def test_mobile_page_has_airplay_control():
    page = mobile.render_mobile()
    assert "id=vb-air" in page
    assert "webkitShowPlaybackTargetPicker" in page


def test_desktop_page_has_last_channel_control():
    page = web.render_app("cinema")
    assert "id=last" in page
    assert "retro_prev_ch" in page
    assert "function lastChannel" in page


def test_mobile_page_has_last_channel_control():
    page = mobile.render_mobile()
    assert "id=vb-last" in page
    assert "retro_prev_ch" in page
    assert "function lastChannel" in page


@needs_node
def test_desktop_page_js_parses(tmp_path):
    js = tmp_path / "web.js"
    js.write_text(_script(web.render_app(None)))
    subprocess.run([node, "--check", str(js)], check=True)


@needs_node
def test_mobile_page_js_parses(tmp_path):
    js = tmp_path / "mobile.js"
    js.write_text(_script(mobile.render_mobile()))
    subprocess.run([node, "--check", str(js)], check=True)
