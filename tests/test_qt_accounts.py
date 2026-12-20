"""Headless Qt account behavior with real SQLite policy and a fake video device."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
from helpers import add_movie, add_series
from PySide6.QtCore import QObject, QPoint, Signal
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QWidget

from tvguide import accounts, repo
from tvguide.binge import account_playlist, playlist
from tvguide.db import get_meta, set_meta
from tvguide.schedule import rules as sched_rules
from tvguide.ui import library_view, mainwindow, player_panel
from tvguide.ui.account_dialog import ChangePinDialog, pin_is_set, profile_value


class FakeVideo(QWidget):
    positionChanged = Signal(float)
    durationChanged = Signal(float)
    pausedChanged = Signal(bool)
    endReached = Signal()
    fileLoaded = Signal()
    loadFailed = Signal(str)

    def __init__(self):
        super().__init__()
        self._pending = None
        self._mpv = SimpleNamespace(idle_active=False, eof_reached=False)
        self.played = []
        self.stopped = False
        self.paused = False

    def play(self, path, start=0):
        self.played.append((path, start))
        self.stopped = False

    def stop(self):
        self.stopped = True

    def shutdown(self):
        pass

    def is_paused(self):
        return self.paused

    def set_paused(self, paused):
        self.paused = paused
        self.pausedChanged.emit(paused)

    def toggle_pause(self):
        self.set_paused(not self.paused)

    def set_grayscale(self, _value):
        pass

    def set_volume(self, _value):
        pass


class FakeHealth(QWidget):
    def __init__(self, _cfg):
        super().__init__()

    def check(self):
        pass

    def shutdown(self):
        pass


class FakeWorker(QObject):
    progress = Signal(str, int, int)
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, cfg, task, label):
        super().__init__()
        self.cfg, self.task, self.label = cfg, task, label
        self.started = False

    def start(self):
        self.started = True

    def isRunning(self):
        return self.started


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def viewers(tmp_db, monkeypatch):
    # Test the normal enrollment implementation, with a fast iteration setting.
    monkeypatch.setattr(accounts, "PIN_ITERATIONS", 100)
    adult = accounts.create_account(tmp_db, "Fox", avatar="🦊")
    kid = accounts.create_account(tmp_db, "Bunny", role="kid", avatar="🐰")
    return adult, kid


@pytest.fixture
def catalog(tmp_db, media_root):
    movie = add_movie(tmp_db, media_root, "Grownup film")
    series = add_series(tmp_db, media_root, "Cartoons", "kids", 2)
    episodes = list(tmp_db.execute("SELECT id,file_id FROM episodes ORDER BY id"))
    now = time.time()
    for pos, slug in enumerate(("grownups", "kids")):
        tmp_db.execute(
            "INSERT INTO channels(slug,name,position,accent) VALUES(?,?,?,?)",
            (slug, slug.title(), pos, "#123456"))
    channels = repo.list_channels(tmp_db)
    movie_file = tmp_db.execute(
        "SELECT movie_file_id FROM titles WHERE id=?", (movie,)).fetchone()[0]
    for ch, tid, eid, fid in (
        (channels[0], movie, None, movie_file),
        (channels[1], series, episodes[0]["id"], episodes[0]["file_id"]),
    ):
        tmp_db.execute(
            "INSERT INTO programs(channel_id,start_ts,end_ts,duration_sec,kind,"
            "title_id,episode_id,file_id,display_title,subtitle) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (ch.id, now - 60, now + 172800, 172860, "episode" if eid else "movie",
             tid, eid, fid, "Scheduled metadata", "Trusted subtitle"))
    tmp_db.commit()
    return SimpleNamespace(movie=movie, series=series, episodes=episodes,
                           channels=channels)


@pytest.fixture
def window(app, tmp_db, cfg, monkeypatch, viewers, catalog):
    monkeypatch.setattr(mainwindow, "connect", lambda: tmp_db)
    monkeypatch.setattr(mainwindow, "HealthDots", FakeHealth)
    monkeypatch.setattr(player_panel, "MpvWidget", FakeVideo)
    win = mainwindow.MainWindow(cfg)
    monkeypatch.setattr(win, "_maybe_extend_schedule", lambda: None)
    win.clock_timer.stop()
    yield win
    win._show_account_picker = lambda: None
    if win._account_dialog:
        win._account_dialog.reject()
    win.close()


def sign_in(window, ident, pin="1234"):
    window._show_account_picker()
    dlg = window._account_dialog
    for idx in range(dlg.profiles.count()):
        if profile_value(dlg.profiles.itemData(idx), "id") == ident:
            dlg.profiles.setCurrentIndex(idx)
            break
    dlg.pin.setText(pin)
    if not pin_is_set(dlg.profiles.currentData()):
        dlg.confirm.setText(pin)
    dlg._submit()
    assert window.account_id == ident, dlg.message.text()


def test_profile_helpers_support_public_mapping_and_object():
    assert profile_value({"id": 8}, "id") == 8
    assert profile_value(SimpleNamespace(id=9), "id") == 9
    assert not pin_is_set({"pin_set": False})


def test_first_run_picker_requires_confirmation_and_keeps_no_pin(window, viewers, tmp_db):
    assert window.profile is None
    assert window._stack.currentIndex() == 2
    window._show_account_picker()
    dlg = window._account_dialog
    assert "🦊" in dlg.profiles.itemText(0)
    dlg.pin.setText("1234")
    dlg.confirm.setText("1235")
    dlg._submit()
    assert dlg.result() != QDialog.DialogCode.Accepted
    assert not dlg.pin.text() and not dlg.confirm.text()
    assert window.profile is None
    sign_in(window, viewers[0])
    assert get_meta(tmp_db, "qt_selected_account") == str(viewers[0])
    assert "1234" not in repr([tuple(row) for row in tmp_db.execute("SELECT * FROM meta")])
    assert accounts.get_account(tmp_db, viewers[0])["pin_set"]


def test_existing_pin_wrong_then_correct(window, viewers):
    sign_in(window, viewers[0])
    window._switch_account()
    window._show_account_picker()
    dlg = window._account_dialog
    dlg.pin.setText("9999")
    dlg._submit()
    assert window.profile is None
    assert not dlg.pin.text()
    sign_in(window, viewers[0])


def test_child_default_empty_filters_every_channel_and_binge(window, viewers, catalog):
    sign_in(window, viewers[1])
    assert window.channels == []
    assert window.current_channel is None
    window._select_channel(catalog.channels[0])
    window._on_program_clicked(1)
    window._surprise()
    window._tune_number(1)
    window._play(repo.get_program(window.conn, 1), live=False)
    assert not window.player.video.played
    roots = window.library.tree
    assert all(roots.topLevelItem(i).childCount() == 0
               for i in range(roots.topLevelItemCount()))


def test_kids_only_scheduled_episode_not_whole_series(window, viewers, catalog, tmp_db):
    accounts.set_kids_channel(tmp_db, "kids", True)
    sign_in(window, viewers[1])
    assert [ch.slug for ch in window.channels] == ["kids"]
    assert window._key_allowed(repo.episode_key(catalog.episodes[0]["id"]))
    assert not window._key_allowed(repo.episode_key(catalog.episodes[1]["id"]))
    tree = window.library.tree
    series = tree.topLevelItem(1).child(0)
    window.library._lazy_load(series)
    assert series.child(0).childCount() == 1
    window.library._add_node(series)
    stored = account_playlist.items(tmp_db, viewers[1])
    assert [it.episode_id for it in stored] == [catalog.episodes[0]["id"]]
    # A queue predating restrictions is also filtered at playback time.
    account_playlist.add(tmp_db, viewers[1], "episode", catalog.series,
                         episode_id=catalog.episodes[1]["id"])
    account_playlist.add(tmp_db, viewers[1], "film", catalog.movie)
    tmp_db.commit()
    window._set_mode(True)
    window._binge_play_from_top()
    assert len(window._binge_queue) == 1
    assert window._binge_queue[0].episode_id == catalog.episodes[0]["id"]


def test_numeric_last_surf_and_grid_respect_channels(window, viewers, catalog, tmp_db):
    accounts.set_kids_channel(tmp_db, "kids", True)
    sign_in(window, viewers[1])
    window._tune_number(1)
    assert window.current_channel.slug == "kids"
    window.prev_channel = catalog.channels[0]
    before = len(window.player.video.played)
    window._last_channel()
    assert len(window.player.video.played) == before
    window._surf(1)
    assert window.current_channel.slug == "kids"
    window._set_view(1)
    assert [ch.slug for ch in window.grid._channels] == ["kids"]


def test_switch_stops_clears_pending_private_state_and_does_not_delete_queue(
        window, viewers, catalog, tmp_db):
    sign_in(window, viewers[0])
    account_playlist.add(tmp_db, viewers[0], "film", catalog.movie)
    window._set_mode(True)
    window._binge_play_from_top()
    token = window.session_token
    window.player.video._pending = ("private.mkv", 80)
    window.library.search.setText("private search")
    window.status_lbl.setText("private synopsis")
    window._num_buffer = "12"
    window._switch_account()
    assert window.player.video.stopped
    assert window.player.video._pending is None
    assert window._binge_queue == [] and window._binge_history == []
    assert window.current_program is window.current_channel is window.prev_channel is None
    assert window._playback is None
    assert window._num_buffer == ""
    assert window.library.search.text() == window.status_lbl.text() == ""
    assert not window.library.queue_list.count()
    assert window.player.now_lbl.text() == "Nothing playing"
    assert accounts.session_account(tmp_db, token) is None
    assert len(account_playlist.items(tmp_db, viewers[0])) == 1
    sign_in(window, viewers[1])
    assert account_playlist.items(tmp_db, viewers[1]) == []


def test_ui_metadata_is_scoped_and_legacy_preferences_ignored(window, viewers, tmp_db):
    set_meta(tmp_db, "last_channel", "kids")
    set_meta(tmp_db, "hidden_channels", "grownups,kids")
    set_meta(tmp_db, "cat_filter", "kids")
    sign_in(window, viewers[0])
    assert len(window.channels) == 2
    window._set_view(1)
    window._set_ui_meta("layout", "compact")
    window._switch_account()
    sign_in(window, viewers[1])
    assert window._get_ui_meta("last_view") is None
    assert window._get_ui_meta("layout") is None
    window._switch_account()
    sign_in(window, viewers[0])
    assert window._get_ui_meta("last_view") == "1"
    assert window._resolve_layout() == "compact"
    assert window._layout_mode == "compact"
    assert not hasattr(window, "cat_btn")


@pytest.mark.parametrize("operation", ["disable", "archive", "logout"])
def test_revoked_session_tick_stops_and_returns_picker(
        window, viewers, tmp_db, operation):
    sign_in(window, viewers[0])
    window.go_live()
    if operation == "disable":
        accounts.set_enabled(tmp_db, viewers[0], False)
    elif operation == "archive":
        accounts.archive_account(tmp_db, viewers[0])
    else:
        accounts.logout(tmp_db, window.session_token)
    window._tick_count = 4
    window._tick()
    assert window.profile is None
    assert window._stack.currentIndex() == 2
    assert window.player.video.stopped


def test_own_pin_change_requires_old_pin_and_revokes_session(window, viewers, tmp_db):
    sign_in(window, viewers[0])
    dialog = ChangePinDialog(tmp_db, window.session_token, window)
    dialog.old.setText("9999")
    dialog.new.setText("5678")
    dialog.confirm.setText("5678")
    dialog._submit()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert all(not field.text() for field in (dialog.old, dialog.new, dialog.confirm))
    dialog.old.setText("1234")
    dialog.new.setText("5678")
    dialog.confirm.setText("5678")
    dialog._submit()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert accounts.session_account(tmp_db, window.session_token) is None
    assert not accounts.get_account(tmp_db, viewers[1])["pin_set"]


def test_binge_resume_and_actual_playback_history_are_per_viewer(
        window, viewers, catalog, tmp_db):
    sign_in(window, viewers[0])
    key = repo.film_key(catalog.movie)
    repo.set_watch(tmp_db, key, 900, 6000)
    accounts.set_watch(tmp_db, viewers[0], key, 120, 6000)
    account_playlist.add(tmp_db, viewers[0], "film", catalog.movie)
    window._set_mode(True)
    window._binge_play_from_top()
    assert window.player.video.played[-1][1] == 120
    window._record_progress()
    assert accounts.history(tmp_db, viewers[0]) == []
    window.player.video.fileLoaded.emit()
    window.player.video.pausedChanged.emit(False)
    window.player.video.durationChanged.emit(6000)
    window.player.video.positionChanged.emit(130)
    window._record_progress()
    history = accounts.history(tmp_db, viewers[0])
    assert len(history) == 1
    assert history[0]["title"] == "Grownup film"
    assert history[0]["position"] == 130
    window.player.video.set_paused(True)
    window.player.video.positionChanged.emit(500)
    window._record_progress()
    assert accounts.history(tmp_db, viewers[0])[0]["position"] == 130
    assert accounts.history(tmp_db, viewers[1]) == []
    assert repo.get_watch(tmp_db, key)[0] == 900


def test_legacy_queue_is_not_loaded(window, viewers, catalog, tmp_db):
    playlist.add(tmp_db, "film", catalog.movie)
    sign_in(window, viewers[0])
    window._set_mode(True)
    window._binge_play_from_top()
    assert window._binge_queue == []
    assert not window.player.video.played


def test_guide_history_uses_scheduled_database_metadata(window, viewers, tmp_db):
    sign_in(window, viewers[0])
    window.go_live()
    window.player.now_lbl.setText("Untrusted UI label")
    window.player.video.fileLoaded.emit()
    window.player.video.pausedChanged.emit(False)
    window.player.video.positionChanged.emit(80)
    window.player.video.durationChanged.emit(6000)
    window._record_progress()
    history = accounts.history(tmp_db, viewers[0])
    assert history[0]["title"] == "Scheduled metadata"
    assert history[0]["channel_slug"] == "grownups"


def test_kids_channel_policy_change_stops_playing(window, viewers, tmp_db):
    accounts.set_kids_channel(tmp_db, "kids", True)
    sign_in(window, viewers[1])
    window.go_live()
    accounts.set_kids_channel(tmp_db, "kids", False)
    window._tick_count = 4
    window._tick()
    assert window.player.video.stopped
    assert window.channels == []


@pytest.mark.parametrize("state", ["pending", "paused", "idle", "eof"])
def test_progress_rejects_nonplaying_states(window, viewers, tmp_db, state):
    sign_in(window, viewers[0])
    window.go_live()
    window.player.video.fileLoaded.emit()
    window.player.video.durationChanged.emit(6000)
    window.player.video.positionChanged.emit(100)
    if state == "pending":
        window.player.prepare_playback()
    elif state == "paused":
        window.player.video.set_paused(True)
    elif state == "idle":
        window.player.video._mpv.idle_active = True
    elif state == "eof":
        window.player.video._mpv.eof_reached = True
    window._record_progress()
    assert accounts.history(tmp_db, viewers[0]) == []


def test_queue_edits_and_saved_lists_do_not_touch_another_account(
        window, viewers, catalog, tmp_db, monkeypatch):
    sign_in(window, viewers[0])
    window.library._call("add", "film", catalog.movie)
    window.library._call("save_as", "Friday")
    window._switch_account()
    sign_in(window, viewers[1])
    assert window.library._call("list_saved") == []
    window.library._clear()
    assert len(account_playlist.items(tmp_db, viewers[0])) == 1
    assert account_playlist.list_saved(tmp_db, viewers[0])[0][0] == "Friday"
    assert playlist.items(tmp_db) == []


def test_no_viewers_picker_is_explicitly_empty(app, tmp_db):
    from tvguide.ui.account_dialog import AccountDialog

    dlg = AccountDialog(tmp_db)
    assert dlg.profiles.count() == 0
    assert "CLI" in dlg.message.text()
    dlg._submit()
    assert dlg.profile is None and dlg.token is None


def test_unset_pin_cannot_be_submitted_without_confirmation(window, viewers):
    window._show_account_picker()
    dialog = window._account_dialog
    dialog.pin.setText("1234")
    dialog._submit()
    assert window.profile is None
    assert not accounts.get_account(window.conn, viewers[0])["pin_set"]


def test_second_viewer_never_resumes_first_viewer_or_legacy_progress(
        window, viewers, catalog, tmp_db):
    sign_in(window, viewers[0])
    key = repo.film_key(catalog.movie)
    accounts.set_watch(tmp_db, viewers[0], key, 250, 6000)
    repo.set_watch(tmp_db, key, 900, 6000)
    second_adult = accounts.create_account(tmp_db, "Owl", avatar="🦉")
    window._switch_account()
    account_playlist.add(tmp_db, second_adult, "film", catalog.movie)
    sign_in(window, second_adult)
    window._set_mode(True)
    window._binge_play_from_top()
    assert window.player.video.played[-1][1] == 0
    assert accounts.get_watch(tmp_db, second_adult, key) is None


def _menu_texts(menu):
    texts = []
    for action in menu.actions():
        texts.append(action.text())
        if action.menu():
            texts.extend(_menu_texts(action.menu()))
    return texts


def _record_menus(monkeypatch):
    shown = []

    class RecordingMenu(QMenu):
        def exec(self, *_args):
            shown.extend(_menu_texts(self))

    # Shiboken's generated instance lookup bypasses patching QMenu.exec itself.
    monkeypatch.setattr(mainwindow, "QMenu", RecordingMenu)
    monkeypatch.setattr(library_view, "QMenu", RecordingMenu)
    return shown


def _rule_snapshot(conn):
    return {
        table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
        for table in ("channel_rules", "title_rules")
    }


def test_kids_browser_menu_has_no_rotation_or_channel_metadata(
        window, viewers, catalog, tmp_db, monkeypatch):
    accounts.set_kids_channel(tmp_db, "kids", True)
    sched_rules.set_start_season(tmp_db, catalog.series, 1)
    sched_rules.set_channel_rule(tmp_db, catalog.series, "grownups", "allow")
    tmp_db.commit()
    sign_in(window, viewers[1])
    node = window.library.tree.topLevelItem(1).child(0)
    window.library._lazy_load(node)
    season = node.child(0)
    monkeypatch.setattr(window.library.tree, "itemAt", lambda _pos: season)
    shown = _record_menus(monkeypatch)
    statements = []
    tmp_db.set_trace_callback(statements.append)
    try:
        window.library._browser_menu(QPoint())
    finally:
        tmp_db.set_trace_callback(None)
    assert shown == ["Add to my queue"]
    assert "Grownups" not in repr(shown)
    assert not any("FROM channels" in sql or "FROM channel_rules" in sql
                   or "FROM title_rules" in sql for sql in statements)


@pytest.mark.parametrize("state", ["kid", "signed_out", "revoked_adult"])
def test_rule_helpers_guard_direct_calls_before_reads_or_writes(
        window, viewers, catalog, tmp_db, state):
    sched_rules.set_start_season(tmp_db, catalog.series, 2)
    sched_rules.set_channel_rule(tmp_db, catalog.series, "grownups", "allow")
    tmp_db.commit()
    before = _rule_snapshot(tmp_db)
    if state == "kid":
        sign_in(window, viewers[1])
    elif state == "revoked_adult":
        sign_in(window, viewers[0])
        accounts.logout(tmp_db, window.session_token)
    menu = QMenu()
    statements = []
    tmp_db.set_trace_callback(statements.append)
    try:
        assert window.library._channel_rule_menus(menu, catalog.series) == {}
        assert menu.actions() == []
        for slug, mode in (("grownups", "block"), ("kids", "allow"), ("grownups", None)):
            window.library._apply_rule(catalog.series, "channel", slug, mode)
        window.library._apply_rule(catalog.series, "start", 5)
        window.library._apply_rule(catalog.series, "start", None)
    finally:
        tmp_db.set_trace_callback(None)
    assert _rule_snapshot(tmp_db) == before
    assert not any("FROM channels" in sql or "FROM channel_rules" in sql
                   or "FROM title_rules" in sql for sql in statements)
    assert not any(sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                   and ("channel_rules" in sql or "title_rules" in sql)
                   for sql in statements)


def test_adult_retains_channel_and_rotation_tools(
        window, viewers, catalog, tmp_db, monkeypatch):
    sign_in(window, viewers[0])
    node = window.library.tree.topLevelItem(1).child(0)
    window.library._lazy_load(node)
    season = node.child(0)
    monkeypatch.setattr(window.library.tree, "itemAt", lambda _pos: season)
    shown = _record_menus(monkeypatch)
    window.library._browser_menu(QPoint())
    assert "Pin to channel…" in shown and "Block from channel…" in shown
    assert "Grownups" in shown and "Kids" in shown
    assert "Start rotation at Season 1" in shown
    window.library._apply_rule(catalog.series, "channel", "grownups", "block")
    window.library._apply_rule(catalog.series, "start", 3)
    assert sched_rules.rules_for_title(tmp_db, catalog.series) == {"grownups": "block"}
    assert sched_rules.get_start_season(tmp_db, catalog.series) == 3


@pytest.mark.parametrize("state", ["kid", "signed_out", "revoked_adult"])
def test_manual_shared_management_is_denied_at_controls_and_entry_points(
        window, viewers, tmp_db, monkeypatch, state):
    if state == "kid":
        sign_in(window, viewers[1])
    elif state == "revoked_adult":
        sign_in(window, viewers[0])
        accounts.logout(tmp_db, window.session_token)

    def forbidden(*_args, **_kwargs):
        pytest.fail("Unauthorized viewer reached shared management implementation")

    monkeypatch.setattr(mainwindow, "AccountSettingsDialog", forbidden)
    monkeypatch.setattr(mainwindow, "Worker", forbidden)
    monkeypatch.setattr(window.cfg, "save", forbidden)
    window._open_settings()
    window._toggle_stream()
    window._start_setup(full=True)
    window._rebuild_schedule()
    for task in (mainwindow.task_scan, mainwindow.task_probe, mainwindow.task_enrich,
                 mainwindow.task_schedule, mainwindow.task_full_setup,
                 mainwindow.task_add_new, mainwindow.task_blurbs):
        window._run_task(task, "Manual request")
    window._enable_task_buttons()
    controls = (*window._management_task_buttons(), window.settings_btn, window.stream_btn)
    assert all(button.isHidden() and not button.isEnabled() for button in controls)
    for button in controls:
        button.click()
    assert window.worker is None
    assert window._stream_server is None


def test_due_automatic_schedule_extension_still_runs_for_child(
        window, viewers, tmp_db, monkeypatch):
    sign_in(window, viewers[1])
    tmp_db.execute("UPDATE programs SET end_ts=?", (time.time() + 120,))
    tmp_db.commit()
    monkeypatch.setattr(mainwindow, "Worker", FakeWorker)
    mainwindow.MainWindow._maybe_extend_schedule(window)
    assert window.worker.started
    assert window.worker.task is mainwindow.task_schedule
    assert window.worker.label == "Extending schedule"
    assert all(button.isHidden() for button in window._management_task_buttons())
    window.worker.started = False
    window._on_task_done("Updated")
    assert all(not button.isEnabled() for button in window._management_task_buttons())


def test_automatic_exception_cannot_run_other_tasks_or_early_rebuilds(
        window, viewers, tmp_db, monkeypatch):
    monkeypatch.setattr(mainwindow, "Worker", FakeWorker)
    sign_in(window, viewers[1])
    window._run_task(mainwindow.task_schedule, "Not due", automatic=True)
    assert window.worker is None
    tmp_db.execute("UPDATE programs SET end_ts=?", (time.time() + 120,))
    tmp_db.commit()
    window._run_task(mainwindow.task_full_setup, "Not maintenance", automatic=True)
    assert window.worker is None
    window._switch_account()
    window._run_task(mainwindow.task_schedule, "Signed out", automatic=True)
    assert window.worker is None


def test_adult_manual_tasks_survive_but_switch_does_not_restore_child_controls(
        window, viewers, monkeypatch):
    monkeypatch.setattr(mainwindow, "Worker", FakeWorker)
    sign_in(window, viewers[0])
    assert window.settings_btn.isEnabled() and not window.settings_btn.isHidden()
    assert all(button.isEnabled() for button in window._management_task_buttons())
    window._run_task(mainwindow.task_probe, "Probe")
    assert window.worker.started and window.worker.task is mainwindow.task_probe
    window._switch_account()
    sign_in(window, viewers[1])
    window.worker.started = False
    window._on_task_done("Probe finished")
    assert all(button.isHidden() and not button.isEnabled()
               for button in window._management_task_buttons())


def test_open_settings_cannot_save_after_session_revocation(
        window, viewers, tmp_db, monkeypatch):
    sign_in(window, viewers[0])
    dialog = mainwindow.AccountSettingsDialog(window.cfg, window)
    window._settings_dialog = dialog
    old_days = window.cfg.schedule.days
    dialog.days.setValue(old_days + 1)
    saved = []
    monkeypatch.setattr(window.cfg, "save", lambda: saved.append(True))
    accounts.logout(tmp_db, window.session_token)
    dialog._on_save()
    assert window.cfg.schedule.days == old_days
    assert not saved
    assert dialog.result() == QDialog.DialogCode.Rejected
    window._settings_dialog = None


def test_adult_settings_save_still_works(window, viewers, monkeypatch):
    sign_in(window, viewers[0])
    dialog = mainwindow.AccountSettingsDialog(window.cfg, window)
    old_days = window.cfg.schedule.days
    dialog.days.setValue(old_days + 1)
    saved = []
    monkeypatch.setattr(window.cfg, "save", lambda: saved.append(True))
    dialog._on_save()
    assert window.cfg.schedule.days == old_days + 1
    assert saved == [True]


@pytest.mark.parametrize("signed_in", [False, True])
def test_background_task_callbacks_do_not_restore_private_operator_details(
        window, viewers, monkeypatch, signed_in):
    from PySide6.QtWidgets import QMessageBox

    if signed_in:
        sign_in(window, viewers[1])

    def forbidden(*_args):
        pytest.fail("A non-adult viewer received an operator error dialog")

    monkeypatch.setattr(QMessageBox, "warning", forbidden)
    window._on_progress("/private/adult-library/secret.mkv", 1, 2)
    assert "secret" not in window.status_lbl.text()
    window._on_task_done("Loaded /private/adult-library/secret.mkv")
    assert "secret" not in window.status_lbl.text()
    assert "secret" not in window.setup_status.text()
    window._on_task_failed("Unreadable /private/adult-library/secret.mkv")
    assert "secret" not in window.status_lbl.text()
    assert all(button.isHidden() and not button.isEnabled()
               for button in window._management_task_buttons())
