"""RetroGuide main window: channels, guide, embedded player and setup flow."""
from __future__ import annotations

import logging
import random
import uuid
from datetime import datetime, timedelta

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import accounts, repo
from ..binge import account_playlist
from ..config import Config
from ..db import connect, get_meta, init_db, set_meta
from ..stream.access import allowed_key, allowed_program
from . import theme
from .account_dialog import AccountDialog, ChangePinDialog, profile_value
from .guide_view import GridView, MagazineView
from .health import HealthDots
from .library_view import LibraryPanel
from .player_panel import PlayerPanel
from .settings_dialog import SettingsDialog
from .workers import (
    Worker,
    task_add_new,
    task_blurbs,
    task_enrich,
    task_full_setup,
    task_probe,
    task_scan,
    task_schedule,
)

# Sleep-timer options in minutes (0 = off), cycled by the Sleep key/button.
_SLEEP_STEPS = (0, 30, 60, 90, 120)

_log = logging.getLogger("tvguide.ui")


class AccountSettingsDialog(SettingsDialog):
    """Recheck the opening adult session before persisting shared configuration."""

    def __init__(self, cfg, owner):
        self.owner = owner
        self._opening_token = owner.session_token
        super().__init__(cfg, owner)

    def _on_save(self) -> None:
        if self.owner.session_token == self._opening_token and self.owner._can_manage():
            super()._on_save()
        else:
            self.reject()


class AccountLibraryPanel(LibraryPanel):
    """Reuse library chrome without ever touching the legacy shared queue.

    Kept here because the account client owns this adaptation, not LibraryPanel's
    existing standalone API. Catalog references are filtered by concrete media
    keys, not by title/category; only scheduled kids media can pass the policy.
    """

    def __init__(self, conn, owner):
        self.owner = owner
        super().__init__(conn)

    @property
    def account_id(self):
        return self.owner.account_id

    def _active(self) -> bool:
        return self.owner._valid_session()

    def _call(self, name, *args, **kwargs):
        if not self._active():
            return None
        try:
            result = getattr(account_playlist, name)(
                self.conn, self.account_id, *args, **kwargs)
        except (ValueError, KeyError) as exc:
            self.owner.status_lbl.setText(str(exc))
            return None
        self.conn.commit()
        return result

    def reload(self) -> None:
        if not self.owner.profile:
            self.tree.clear()
            self.queue_list.clear()
            self.play_btn.setEnabled(False)
            return
        super().reload()

    def _populate_tree(self) -> None:
        super()._populate_tree()
        role = Qt.ItemDataRole.UserRole
        for root_idx in range(self.tree.topLevelItemCount()):
            root = self.tree.topLevelItem(root_idx)
            for idx in reversed(range(root.childCount())):
                node = root.child(idx)
                kind, title_id, _season, _ep = node.data(0, role)
                if kind == "film":
                    permitted = self.owner._key_allowed(repo.film_key(title_id))
                else:
                    count = sum(self.owner._key_allowed(repo.episode_key(r["id"]))
                                for r in self.conn.execute(
                                    "SELECT id FROM episodes WHERE title_id=?", (title_id,)))
                    permitted = count > 0
                    name = self.conn.execute(
                        "SELECT name FROM titles WHERE id=?", (title_id,)).fetchone()["name"]
                    node.setText(0, f"{name} · {count} available eps")
                if not permitted:
                    root.takeChild(idx)

    def _lazy_load(self, node) -> None:
        if not node.data(0, Qt.ItemDataRole.UserRole):
            return
        super()._lazy_load(node)
        if node.data(0, Qt.ItemDataRole.UserRole)[0] != "series":
            return
        for s in reversed(range(node.childCount())):
            season = node.child(s)
            for e in reversed(range(season.childCount())):
                ep = season.child(e)
                data = ep.data(0, Qt.ItemDataRole.UserRole)
                if not data or not self.owner._key_allowed(repo.episode_key(data[3])):
                    season.takeChild(e)
            if not season.childCount():
                node.takeChild(s)

    def refresh_queue(self) -> None:
        from PySide6.QtWidgets import QListWidgetItem

        self.queue_list.clear()
        its = [item for item in (self._call("items") or []) if self._item_allowed(item)]
        for item in its:
            row = QListWidgetItem(item.label)
            row.setData(Qt.ItemDataRole.UserRole, item.id)
            row.setToolTip("This viewer's queue entry; playback rechecks media access.")
            self.queue_list.addItem(row)
        self.queue_head.setText(f"MY QUEUE · {len(its)} items")
        self.play_btn.setEnabled(bool(its))
        self.queueChanged.emit()

    def _item_allowed(self, item) -> bool:
        if item.kind == "film":
            return self.owner._key_allowed(repo.film_key(item.title_id))
        if item.kind == "episode":
            return self.owner._key_allowed(repo.episode_key(item.episode_id))
        sql = "SELECT id FROM episodes WHERE title_id=?"
        params = [item.title_id]
        if item.kind == "season":
            sql += " AND season=?"
            params.append(item.season)
        return any(self.owner._key_allowed(repo.episode_key(row["id"]))
                   for row in self.conn.execute(sql, params))

    def _add_node(self, node) -> None:
        data = node.data(0, Qt.ItemDataRole.UserRole)
        if not data or data[0] == "root":
            return
        kind, title_id, season, episode_id = data
        if (kind in ("series", "season")
                and profile_value(self.owner.profile, "role") != "adult"):
            sql = "SELECT id FROM episodes WHERE title_id=?"
            params = [title_id]
            if kind == "season":
                sql += " AND season=?"
                params.append(season)
            sql += " ORDER BY season, episode"
            for row in self.conn.execute(sql, params).fetchall():
                if self.owner._key_allowed(repo.episode_key(row["id"])):
                    self._call("add", "episode", title_id, episode_id=row["id"])
        elif kind in ("series", "season") or self.owner._key_allowed(
                repo.episode_key(episode_id) if episode_id else repo.film_key(title_id)):
            self._call("add", kind, title_id, season=season, episode_id=episode_id)
        self.refresh_queue()

    def _move(self, delta: int) -> None:
        iid = self._selected_item_id()
        if iid is not None:
            self._call("move", iid, delta)
            self.refresh_queue()

    def _remove(self) -> None:
        iid = self._selected_item_id()
        if iid is not None:
            self._call("remove", iid)
            self.refresh_queue()

    def _shuffle(self) -> None:
        self._call("shuffle")
        self.refresh_queue()

    def _clear(self) -> None:
        self._call("clear")
        self.refresh_queue()

    def _theme_random(self) -> None:
        n, ok = QInputDialog.getInt(self, "Surprise queue", "Number of picks:", 5, 1, 50)
        if ok:
            if profile_value(self.owner.profile, "role") == "adult":
                self._call("theme_random", n=n)
            else:
                # The storage facade isolates ownership, not content permissions.
                pool = [
                    ("film", row["id"], None)
                    for row in self.conn.execute("SELECT id FROM titles WHERE kind='movie'")
                    if self.owner._key_allowed(repo.film_key(row["id"]))]
                pool.extend(
                    ("episode", row["title_id"], row["id"])
                    for row in self.conn.execute("SELECT id,title_id FROM episodes")
                    if self.owner._key_allowed(repo.episode_key(row["id"])))
                for kind, title_id, ep in random.sample(pool, min(n, len(pool))):
                    self._call("add", kind, title_id, episode_id=ep)
            self.refresh_queue()

    def _save(self) -> None:
        name, ok = QInputDialog.getText(self, "Save my playlist", "Playlist name:")
        if ok and name.strip():
            self._call("save_as", name.strip())

    def _load(self) -> None:
        saved = self._call("list_saved") or []
        if not saved:
            return
        names = [entry[0] for entry in saved]
        name, ok = QInputDialog.getItem(self, "My playlists", "Playlist:", names, 0, False)
        if ok:
            self._call("load", name)
            self.refresh_queue()

    def _browser_menu(self, pos) -> None:
        if not self._active():
            return
        if self.owner._can_manage():
            super()._browser_menu(pos)
            return
        # Child viewers can enqueue permitted media, never inspect scheduler rules.
        node = self.tree.itemAt(pos)
        data = node.data(0, Qt.ItemDataRole.UserRole) if node is not None else None
        if not data or data[0] in (None, "root") or data[1] is None:
            return
        menu = QMenu(self)
        action = menu.addAction("Add to my queue")
        action.setToolTip("Add permitted media to this viewer's private queue.")
        if menu.exec(self.tree.viewport().mapToGlobal(pos)) == action:
            self._add_node(node)

    def _channel_rule_menus(self, menu: QMenu, title_id: int) -> dict:
        # Guard the inherited entry point before it reads any channel metadata.
        if not self.owner._can_manage():
            return {}
        return super()._channel_rule_menus(menu, title_id)

    def _apply_rule(self, title_id: int, scope: str, *args) -> None:
        # Revalidate after QMenu.exec(): a session can expire while a menu is open.
        if not self.owner._can_manage():
            return
        super()._apply_rule(title_id, scope, *args)
        self.conn.commit()


class MainWindow(QWidget):
    def __init__(self, cfg: Config):
        super().__init__()
        self.cfg = cfg
        self.conn = connect()
        init_db(self.conn)
        self.profile = None
        self.session_token = None
        self._account_dialog = None
        self._settings_dialog = None
        self._playback = None
        self._closing = False
        self.setObjectName("root")
        self.setWindowTitle("RetroGuide")
        self.resize(1480, 920)

        self.channels: list[repo.ChannelInfo] = []
        self._channel_buttons: dict[int, QPushButton] = {}
        self.current_channel: repo.ChannelInfo | None = None
        self.prev_channel: repo.ChannelInfo | None = None
        self.current_program: repo.Program | None = None
        self._timeshift = False
        self.day_index = 0
        self.origin_ts = 0.0
        self.worker: Worker | None = None
        self._stream_server = None
        # "wide" | "compact" — resolved from cfg.ui.layout (+ auto aspect).
        self._layout_mode: str | None = None
        self._body_layout: QHBoxLayout | QVBoxLayout | None = None

        # Remote-style multi-digit tuning: digits buffer briefly before tuning.
        self._num_buffer = ""
        self._num_timer = QTimer(self)
        self._num_timer.setSingleShot(True)
        self._num_timer.timeout.connect(self._commit_number)
        # Sleep timer.
        self._sleep_deadline: float | None = None
        self._sleep_idx = 0

        self._stack = QStackedWidget(self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._stack)

        self._build_main_page()
        self._build_setup_page()
        self._build_signed_out_page()
        self._update_management_controls()

        self.clock_timer = QTimer(self)
        self.clock_timer.timeout.connect(self._tick)
        self.clock_timer.start(1000)
        self._tick_count = 0

        self._stack.setCurrentIndex(2)
        QTimer.singleShot(0, self._show_account_picker)

    # ====================================================================
    # Layout
    # ====================================================================
    def _build_main_page(self) -> None:
        page = QWidget()
        page.setObjectName("root")
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 14, 16, 16)
        v.setSpacing(12)

        self.topbar = QWidget()
        self.topbar.setLayout(self._build_topbar())
        v.addWidget(self.topbar)

        self.sidebar = self._build_sidebar()
        self.player = PlayerPanel()
        self.player.prevProgram.connect(self._play_prev)
        self.player.nextProgram.connect(self._play_next)
        self.player.goLive.connect(self.go_live)
        self.player.startOver.connect(self.start_over)
        self.player.timeshifted.connect(self._enter_timeshift)
        self.player.fullscreenToggled.connect(self._toggle_fullscreen)
        self.player.video.endReached.connect(self._on_end_reached)
        self.player.video.loadFailed.connect(self._on_play_error)
        self.player.apply_skin(self.cfg.ui.crt, self.cfg.ui.bw)
        self.guide_panel = self._build_guide_panel()
        self.library = AccountLibraryPanel(self.conn, self)
        self.library.playRequested.connect(self._binge_play_from_top)
        self.library.ruleChanged.connect(self.status_lbl.setText)
        # Binge playback state: expanded queue + cursor, active in Binge mode.
        self._binge_mode = False
        self._binge_queue: list = []
        self._binge_idx = -1
        self._binge_played: set[int] = set()
        self._binge_history: list[int] = []
        self._binge_watch_key: str | None = None

        # Body host is re-laid-out between wide (side-by-side) and compact
        # (stacked) without destroying the child widgets.
        self.body_host = QWidget()
        self.body_host.setSizePolicy(QSizePolicy.Policy.Expanding,
                                     QSizePolicy.Policy.Expanding)
        v.addWidget(self.body_host, 1)
        self._stack.addWidget(page)
        self._apply_layout(force=True)

    def _build_topbar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        brand = QLabel()
        brand.setObjectName("brand")
        brand.setText("RETRO<span style='color:%s'>GUIDE</span>" % theme.ACCENT)
        brand.setTextFormat(Qt.TextFormat.RichText)
        self._tagline = QLabel("YOUR LIBRARY, ON A SCHEDULE")
        self._tagline.setObjectName("tagline")
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(brand)
        col.addWidget(self._tagline)
        bar.addLayout(col)
        bar.addStretch()

        self.view_mag_btn = QPushButton("Magazine")
        self.view_grid_btn = QPushButton("Grid")
        self.view_mag_btn.setCheckable(True)
        self.view_grid_btn.setCheckable(True)
        self.view_mag_btn.setChecked(True)
        vg = QButtonGroup(self)
        vg.setExclusive(True)
        vg.addButton(self.view_mag_btn)
        vg.addButton(self.view_grid_btn)
        self.view_mag_btn.clicked.connect(lambda: self._set_view(0))
        self.view_grid_btn.clicked.connect(lambda: self._set_view(1))
        bar.addWidget(self.view_mag_btn)
        bar.addWidget(self.view_grid_btn)
        bar.addSpacing(6)

        self.mode_tv_btn = QPushButton("TV")
        self.mode_binge_btn = QPushButton("Binge")
        for b in (self.mode_tv_btn, self.mode_binge_btn):
            b.setCheckable(True)
        self.mode_tv_btn.setChecked(True)
        self.mode_tv_btn.setToolTip("Broadcast mode — channels and the guide (T)")
        self.mode_binge_btn.setToolTip(
            "Binge mode — build a queue from the library and play it (T)")
        mg = QButtonGroup(self)
        mg.setExclusive(True)
        mg.addButton(self.mode_tv_btn)
        mg.addButton(self.mode_binge_btn)
        self.mode_tv_btn.clicked.connect(lambda: self._set_mode(False))
        self.mode_binge_btn.clicked.connect(lambda: self._set_mode(True))
        bar.addWidget(self.mode_tv_btn)
        bar.addWidget(self.mode_binge_btn)
        bar.addSpacing(6)

        self.layout_btn = QPushButton("Compact")
        self.layout_btn.setCheckable(True)
        self.layout_btn.setToolTip(
            "Compact / vertical layout for portrait displays (V)")
        self.layout_btn.clicked.connect(self._toggle_compact)
        bar.addWidget(self.layout_btn)
        bar.addSpacing(10)

        self.surprise_btn = QPushButton("\U0001f3b2")
        self.surprise_btn.setToolTip("Surprise me \u2014 tune to a random channel (R)")
        self.surprise_btn.clicked.connect(self._surprise)
        bar.addWidget(self.surprise_btn)

        self.last_btn = QPushButton("LAST")
        self.last_btn.setToolTip(
            "Last channel \u2014 flip between this channel and the previous one (Backspace)")
        self.last_btn.clicked.connect(self._last_channel)
        bar.addWidget(self.last_btn)

        self.user_btn = QPushButton("Sign in")
        self.user_btn.setToolTip(
            "Switch viewer or sign out; playback and private state are cleared first.")
        self.user_btn.clicked.connect(self._switch_account)
        bar.addWidget(self.user_btn)
        self.pin_btn = QPushButton("My PIN")
        self.pin_btn.setToolTip("Change only your own PIN using your current PIN.")
        self.pin_btn.clicked.connect(self._change_own_pin)
        bar.addWidget(self.pin_btn)

        self.sleep_btn = QPushButton("\U0001f319 Sleep")
        self.sleep_btn.setToolTip("Sleep timer: cycle 30/60/90/120 min / off (S)")
        self.sleep_btn.clicked.connect(self._cycle_sleep)
        bar.addWidget(self.sleep_btn)
        bar.addSpacing(16)

        self.rebuild_btn = QPushButton("\u21bb Rebuild")
        self.rebuild_btn.clicked.connect(self._rebuild_schedule)
        bar.addWidget(self.rebuild_btn)
        self.addnew_btn = QPushButton("\u2795 Add New")
        self.addnew_btn.setToolTip("Scan for newly added files and fold them into the schedule")
        self.addnew_btn.clicked.connect(lambda: self._run_task(task_add_new, "Add new"))
        bar.addWidget(self.addnew_btn)
        self.blurb_btn = QPushButton("\u2728 Blurbs")
        self.blurb_btn.setToolTip("Write retro-voice teasers for the week with your local model")
        self.blurb_btn.clicked.connect(lambda: self._run_task(task_blurbs, "Writing blurbs"))
        bar.addWidget(self.blurb_btn)
        self.refresh_btn = QPushButton("Refresh Library")
        self.refresh_btn.clicked.connect(lambda: self._start_setup(full=True))
        bar.addWidget(self.refresh_btn)
        self.stream_btn = QPushButton("\U0001f4e1 Stream")
        self.stream_btn.setCheckable(True)
        self.stream_btn.setToolTip("Broadcast the live channels to your LAN")
        self.stream_btn.clicked.connect(self._toggle_stream)
        bar.addWidget(self.stream_btn)
        self.settings_btn = QPushButton("\u2699")
        self.settings_btn.setToolTip("Settings")
        self.settings_btn.clicked.connect(self._open_settings)
        bar.addWidget(self.settings_btn)
        bar.addSpacing(16)

        self.health = HealthDots(self.cfg)
        bar.addWidget(self.health)
        bar.addSpacing(16)

        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet(f"color:{theme.ACCENT}; font-size:11px;")
        self.status_lbl.setMaximumWidth(260)
        bar.addWidget(self.status_lbl)
        bar.addSpacing(8)

        self.clock = QLabel("--:--:--")
        self.clock.setObjectName("clock")
        bar.addWidget(self.clock)
        return bar

    def _build_sidebar(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("panel")
        v = QVBoxLayout(frame)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(6)
        self.sidebar_head = QLabel("CHANNELS")
        self.sidebar_head.setStyleSheet(
            f"color:{theme.MUTED}; font-size:11px; font-weight:800; letter-spacing:2px;")
        v.addWidget(self.sidebar_head)
        self.channel_scroll = QScrollArea()
        self.channel_scroll.setWidgetResizable(True)
        self.channel_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.channel_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }")
        self.channel_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.channel_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.channel_inner = QWidget()
        self.channel_inner.setStyleSheet("background: transparent;")
        self.channel_box = QVBoxLayout(self.channel_inner)
        self.channel_box.setContentsMargins(2, 2, 2, 2)
        self.channel_box.setSpacing(8)
        self.channel_scroll.setWidget(self.channel_inner)
        v.addWidget(self.channel_scroll, 1)
        self.channel_group = QButtonGroup(self)
        self.channel_group.setExclusive(True)
        return frame

    def _build_guide_panel(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("panel")
        v = QVBoxLayout(frame)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)

        self.guide_title = QLabel("GUIDE")
        self.guide_title.setStyleSheet(
            f"color:{theme.TEXT}; font-size:15px; font-weight:800; letter-spacing:1px;")
        v.addWidget(self.guide_title)

        self.day_bar = QHBoxLayout()
        self.day_bar.setSpacing(4)
        self.day_group = QButtonGroup(self)
        self.day_group.setExclusive(True)
        v.addLayout(self.day_bar)

        self.guide_stack = QStackedWidget()
        self.magazine = MagazineView()
        self.magazine.programActivated.connect(self._on_program_clicked)
        self.grid = GridView()
        self.grid.programActivated.connect(self._on_program_clicked)
        self.guide_stack.addWidget(self.magazine)
        self.guide_stack.addWidget(self.grid)
        v.addWidget(self.guide_stack, 1)
        return frame

    def _build_setup_page(self) -> None:
        page = QWidget()
        page.setObjectName("root")
        v = QVBoxLayout(page)
        v.addStretch()
        box = QFrame()
        box.setObjectName("panel")
        box.setMaximumWidth(640)
        bl = QVBoxLayout(box)
        bl.setContentsMargins(40, 36, 40, 36)
        bl.setSpacing(16)
        title = QLabel("RETRO<span style='color:%s'>GUIDE</span>" % theme.ACCENT)
        title.setTextFormat(Qt.TextFormat.RichText)
        title.setObjectName("brand")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bl.addWidget(title)
        sub = QLabel("Let's build your channels. This scans your drives, reads "
                     "runtimes, fetches metadata and programs a week of TV.")
        sub.setWordWrap(True)
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setStyleSheet(f"color:{theme.MUTED};")
        bl.addWidget(sub)

        self.setup_status = QLabel("Ready when you are.")
        self.setup_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setup_status.setStyleSheet(f"color:{theme.ACCENT}; font-weight:600;")
        bl.addWidget(self.setup_status)
        self.setup_bar = QProgressBar()
        self.setup_bar.setRange(0, 0)
        self.setup_bar.hide()
        bl.addWidget(self.setup_bar)

        self.setup_btn = QPushButton("Build my TV  \u25b6")
        self.setup_btn.setObjectName("accent")
        self.setup_btn.clicked.connect(lambda: self._start_setup(full=True))
        bl.addWidget(self.setup_btn)
        self._setup_task_buttons = [self.setup_btn]

        row = QHBoxLayout()
        for label, fn in (("Scan", task_scan), ("Probe", task_probe),
                          ("Enrich", task_enrich), ("Schedule", task_schedule)):
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, f=fn, n=label: self._run_task(f, n))
            self._setup_task_buttons.append(b)
            row.addWidget(b)
        bl.addLayout(row)

        wrap = QHBoxLayout()
        wrap.addStretch()
        wrap.addWidget(box)
        wrap.addStretch()
        v.addLayout(wrap)
        v.addStretch()
        self._stack.addWidget(page)

    # ====================================================================
    # Data loading
    # ====================================================================
    @property
    def account_id(self):
        return profile_value(self.profile, "id") if self.profile else None

    def _meta_key(self, name: str) -> str:
        if self.account_id is None:
            raise PermissionError("No signed-in viewer")
        return f"account:{self.account_id}:qt:{name}"

    def _get_ui_meta(self, name: str):
        return get_meta(self.conn, self._meta_key(name))

    def _set_ui_meta(self, name: str, value: str) -> None:
        if self.profile:
            set_meta(self.conn, self._meta_key(name), value)
            self.conn.commit()

    def _build_signed_out_page(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addStretch()
        label = QLabel("Choose who's watching to open your guide and private queue.")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(label)
        button = QPushButton("Who's watching?")
        button.setToolTip("Sign in with a configured viewer and PIN; no PIN is remembered.")
        button.clicked.connect(self._show_account_picker)
        layout.addWidget(button)
        layout.addStretch()
        self._stack.addWidget(page)

    def _show_account_picker(self) -> None:
        if self._closing or self.profile or self._account_dialog is not None:
            return
        dialog = AccountDialog(
            self.conn, self, selected_id=get_meta(self.conn, "qt_selected_account"))
        self._account_dialog = dialog
        dialog.accepted.connect(self._account_signed_in)
        dialog.finished.connect(self._picker_finished)
        dialog.open()

    def _picker_finished(self, _result) -> None:
        dialog, self._account_dialog = self._account_dialog, None
        if dialog is not None:
            dialog.deleteLater()

    def _account_signed_in(self) -> None:
        dialog = self._account_dialog
        if dialog is None or not dialog.token or dialog.profile is None:
            return
        self.session_token, self.profile = dialog.token, dialog.profile
        set_meta(self.conn, "qt_selected_account", str(self.account_id))
        self.conn.commit()
        self.user_btn.setText(
            f"{profile_value(self.profile, 'avatar', '🐱')} "
            f"{profile_value(self.profile, 'name', 'Viewer')} · Switch")
        self.reload()
        self._apply_layout(force=True)

    def _valid_session(self) -> bool:
        if not self.session_token:
            return False
        current = accounts.session_account(self.conn, self.session_token)
        if current is None:
            self._switch_account()
            return False
        self.profile = current
        return True

    def _can_manage(self) -> bool:
        """Shared desktop tools require a live adult session, not a cached role."""
        return self._valid_session() and profile_value(self.profile, "role") == "adult"

    def _management_task_buttons(self) -> tuple:
        return (self.rebuild_btn, self.refresh_btn, self.blurb_btn, self.addnew_btn,
                *self._setup_task_buttons)

    def _update_management_controls(self) -> None:
        adult = bool(self.profile and profile_value(self.profile, "role") == "adult")
        idle = not (self.worker and self.worker.isRunning())
        for button in self._management_task_buttons():
            button.setVisible(adult)
            button.setEnabled(adult and idle)
        for button in (self.settings_btn, self.stream_btn):
            button.setVisible(adult)
            button.setEnabled(adult)

    def _switch_account(self) -> None:
        token, self.session_token = self.session_token, None
        # Clear identity before stop() emits queued transport callbacks.
        self.profile = None
        if self._settings_dialog is not None:
            self._settings_dialog.reject()
        for menu in self.library.findChildren(QMenu):
            menu.close()
        self._update_management_controls()
        self._playback = None
        self._binge_watch_key = None
        self.current_program = self.current_channel = self.prev_channel = None
        self._timeshift = False
        self._binge_queue.clear()
        self._binge_played.clear()
        self._binge_history.clear()
        self._binge_idx = -1
        self._num_timer.stop()
        self._num_buffer = ""
        self._sleep_deadline = None
        self._sleep_idx = 0
        self.sleep_btn.setText("🌙 Sleep")
        self.player.clear_private_state()
        self.status_lbl.clear()
        self.setup_status.clear()
        self.channels = []
        self._populate_channels()
        self.magazine.populate([], datetime.now().timestamp())
        self.magazine._last_now_row = None
        self.grid.populate([], {}, 0, 0, datetime.now().timestamp())
        self.guide_title.setText("GUIDE")
        self.library.search.clear()
        self.library.tree.clear()
        self.library.queue_list.clear()
        self.library.queue_head.setText("MY QUEUE")
        self.library.play_btn.setEnabled(False)
        self.library.repeat_btn.setChecked(False)
        self.library.random_btn.setChecked(False)
        self.user_btn.setText("Sign in")
        self.guide_stack.setCurrentIndex(0)
        self.view_mag_btn.setChecked(True)
        self._binge_mode = False
        self.mode_tv_btn.setChecked(True)
        for control in (self.view_mag_btn, self.view_grid_btn, self.surprise_btn,
                        self.player.live_btn):
            control.show()
        self._apply_layout(force=True)
        if self.isFullScreen():
            self._toggle_fullscreen()
        self._stack.setCurrentIndex(2)
        if token:
            accounts.logout(self.conn, token)
            self.conn.commit()
        QTimer.singleShot(0, self._show_account_picker)

    def _change_own_pin(self) -> None:
        if self._valid_session():
            ChangePinDialog(self.conn, self.session_token, self).exec()
            # A PIN change may invalidate every session, including this one.
            self._valid_session()

    def _key_allowed(self, key: str) -> bool:
        return bool(self.profile and allowed_key(self.conn, self.profile, key))

    def _program_allowed(self, program: repo.Program) -> bool:
        return bool(self.profile and allowed_program(self.conn, self.profile, program))

    def reload(self) -> None:
        if not self._valid_session():
            return
        self.conn.commit()
        self.health.check()
        self.library.reload()
        self._update_management_controls()
        if not repo.has_schedule(self.conn):
            if not self._can_manage():
                self.setup_status.setText(
                    "The schedule is not ready. An adult can prepare the library.")
            self._stack.setCurrentIndex(1)
            return
        self._stack.setCurrentIndex(0)
        self.channels = [ch for ch in repo.list_channels(self.conn)
                         if self._channel_visible(ch)]
        if self.current_channel not in self.channels:
            self.current_channel = None
        bounds = repo.schedule_bounds(self.conn)
        if bounds:
            self.origin_ts = bounds[0]
        # Open on today's page rather than the first day of the grid.
        self.day_index = self._today_index()
        # Restore the last-watched channel across restarts (falls back to #1).
        if self.channels and self.current_channel is None:
            last = self._get_ui_meta("last_channel")
            self.current_channel = next(
                (c for c in self.channels if c.slug == last), None) or self.channels[0]
        prev = self._get_ui_meta("prev_channel")
        self.prev_channel = next(
            (c for c in self.channels if c.slug == prev), None)
        if (self.prev_channel and self.current_channel
                and self.prev_channel.id == self.current_channel.id):
            self.prev_channel = None
        self._populate_channels()
        self._populate_days()
        # Restore the last guide view (magazine vs grid).
        last_view = self._get_ui_meta("last_view")
        if last_view in ("0", "1"):
            idx = int(last_view)
            (self.view_mag_btn if idx == 0 else self.view_grid_btn).setChecked(True)
            self.guide_stack.setCurrentIndex(idx)
        self._refresh_guide()
        self._maybe_extend_schedule()

    # ====================================================================
    # Layout modes (wide vs compact / portrait)
    # ====================================================================
    def _resolve_layout(self) -> str:
        pref = ((self._get_ui_meta("layout") if self.profile else None)
                or self.cfg.ui.layout or "auto").strip().lower()
        if pref in ("compact", "vertical", "portrait"):
            return "compact"
        if pref in ("wide", "landscape", "horizontal"):
            return "wide"
        # auto: portrait-ish windows get the stacked chrome.
        w, h = max(1, self.width()), max(1, self.height())
        if h >= w * 1.12:
            return "compact"
        if w >= h * 1.12:
            return "wide"
        return self._layout_mode or "wide"

    def _apply_layout(self, force: bool = False) -> None:
        mode = self._resolve_layout()
        if not force and mode == self._layout_mode and self._body_layout is not None:
            return
        self._layout_mode = mode
        compact = mode == "compact"

        # Detach children from the previous body layout without deleting them.
        if self._body_layout is not None:
            while self._body_layout.count():
                self._body_layout.takeAt(0)
            # Orphan the old layout so Qt can dispose it.
            QWidget().setLayout(self._body_layout)
            self._body_layout = None

        if self._binge_mode:
            # Binge posture: no channels, no guide — player + library/queue.
            lay = QHBoxLayout(self.body_host)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(12)
            lay.addWidget(self.player, 3)
            lay.addWidget(self.library, 2)
        elif compact:
            lay = QVBoxLayout(self.body_host)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(10)
            lay.addWidget(self.player, 5)
            lay.addWidget(self.sidebar, 0)
            lay.addWidget(self.guide_panel, 3)
        else:
            lay = QHBoxLayout(self.body_host)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(12)
            lay.addWidget(self.sidebar, 0)
            lay.addWidget(self.player, 3)
            lay.addWidget(self.guide_panel, 2)
        self._body_layout = lay
        self.sidebar.setVisible(not self._binge_mode)
        self.guide_panel.setVisible(not self._binge_mode)
        self.library.setVisible(self._binge_mode)

        self._style_sidebar(compact)
        self._rebuild_channel_box(compact)
        self.player.setMinimumHeight(200 if compact else 280)
        if hasattr(self, "_tagline"):
            self._tagline.setVisible(not compact)
        if hasattr(self, "status_lbl"):
            self.status_lbl.setMaximumWidth(140 if compact else 260)
        if hasattr(self, "layout_btn"):
            self.layout_btn.blockSignals(True)
            self.layout_btn.setChecked(compact)
            self.layout_btn.setText("Wide" if compact else "Compact")
            self.layout_btn.blockSignals(False)
        if self.channels:
            self._populate_channels()

    def _style_sidebar(self, compact: bool) -> None:
        self.sidebar_head.setVisible(not compact)
        if compact:
            self.sidebar.setMinimumWidth(0)
            self.sidebar.setMaximumWidth(16777215)
            self.sidebar.setFixedHeight(78)
            self.channel_scroll.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            self.channel_scroll.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        else:
            self.sidebar.setMinimumHeight(0)
            self.sidebar.setMaximumHeight(16777215)
            self.sidebar.setFixedWidth(220)
            self.channel_scroll.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.channel_scroll.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    def _rebuild_channel_box(self, compact: bool) -> None:
        """Swap the channel strip between vertical and horizontal layouts."""
        want_h = compact
        have_h = isinstance(self.channel_box, QHBoxLayout)
        if want_h == have_h and self.channel_box is not None:
            # Orientation already correct — just clear children for repopulate.
            while self.channel_box.count():
                item = self.channel_box.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.deleteLater()
            self.channel_box.addStretch()
            return
        while self.channel_box.count():
            item = self.channel_box.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        # Replace the layout on the inner widget.
        QWidget().setLayout(self.channel_box)
        if compact:
            self.channel_box = QHBoxLayout(self.channel_inner)
            self.channel_box.setContentsMargins(4, 4, 4, 4)
            self.channel_box.setSpacing(6)
        else:
            self.channel_box = QVBoxLayout(self.channel_inner)
            self.channel_box.setContentsMargins(2, 2, 2, 2)
            self.channel_box.setSpacing(8)
        self.channel_box.addStretch()

    def _set_mode(self, binge: bool) -> None:
        if not self._valid_session():
            return
        if binge == self._binge_mode:
            return
        self._playback = None
        self._binge_watch_key = None
        self.current_program = None
        self.player.clear_private_state()
        self._binge_mode = binge
        # Context-aware chrome: guide controls only make sense on TV.
        for w in (self.view_mag_btn, self.view_grid_btn, self.surprise_btn):
            w.setVisible(not binge)
        self.player.live_btn.setVisible(not binge)
        self._binge_queue = []
        self._binge_idx = -1
        self._binge_played = set()
        self._binge_history = []
        if binge:
            self.library.reload()
            self.player.set_now_playing("BINGE", "Build a queue and press ▶ Play", "")
            self.player.set_next("")
        else:
            self.go_live()
        self._apply_layout(force=True)

    # ====================================================================
    # Binge playback
    # ====================================================================
    def _save_binge_watch(self, position: float) -> None:
        # Compatibility entry point; progress comes from actual player telemetry,
        # not a seek/loading signal's unverified argument.
        self._record_progress()

    def _binge_play_from_top(self) -> None:
        if not self._valid_session():
            return
        queue = [item for item in account_playlist.expand(self.conn, self.account_id)
                 if self._key_allowed(repo.episode_key(item.episode_id) if item.episode_id
                                      else repo.film_key(item.title_id))]
        self.conn.commit()
        if not queue:
            self.player.show_error("Queue is empty — add something from the library")
            return
        self._binge_queue = queue
        self._binge_played = set()
        self._binge_history = []
        self._binge_idx = -1
        self._binge_advance(1)

    def _play_binge(self, idx: int) -> None:
        if not self._valid_session() or not self._binge_queue:
            return
        idx = max(0, min(len(self._binge_queue) - 1, idx))
        if self._binge_idx >= 0 and self._binge_idx != idx:
            self._binge_history.append(self._binge_idx)
        self._binge_idx = idx
        self._binge_played.add(idx)
        qi = self._binge_queue[idx]
        self.current_program = None
        self.player.static_wipe()
        key = (repo.episode_key(qi.episode_id) if qi.episode_id
               else repo.film_key(qi.title_id))
        if not self._key_allowed(key):
            self._playback = None
            self.player.clear_private_state()
            self.player.show_error("This item is no longer available to this viewer")
            return
        start_sec = 0.0
        watched = accounts.get_watch(self.conn, self.account_id, key)
        if watched and not repo.is_watched(*watched) and watched[0] > 30:
            start_sec = watched[0]
        self._binge_watch_key = key
        self._begin_playback(key, qi.display_title, qi.subtitle, None)
        self.player.video.play(qi.path, start_sec)
        self.player.set_now_playing("BINGE", qi.display_title, qi.subtitle)
        nxt_idx = self._binge_peek_next()
        nxt = (self._binge_queue[nxt_idx].display_title
               if nxt_idx is not None else "")
        self.player.set_next(nxt)
        self.player.flash_osd(f"QUEUE {idx + 1}/{len(self._binge_queue)}")

    def _binge_peek_next(self) -> int | None:
        """What advance(1) would play, without mutating state."""
        from ..binge import playlist
        return playlist.next_index(
            set(self._binge_played), len(self._binge_queue),
            randomize=self.library.random_btn.isChecked(),
            repeat=self.library.repeat_btn.isChecked())

    def _binge_advance(self, delta: int) -> None:
        from ..binge import playlist
        if not self._binge_queue:
            return
        if delta < 0:
            # Back through what actually played (random-aware), else linear.
            if self._binge_history:
                self._play_binge(self._binge_history.pop())
            elif self._binge_idx > 0:
                self._play_binge(self._binge_idx - 1)
            return
        nxt = playlist.next_index(
            self._binge_played, len(self._binge_queue),
            randomize=self.library.random_btn.isChecked(),
            repeat=self.library.repeat_btn.isChecked())
        if nxt is None:
            self.player.flash_osd("Queue finished", ms=3000)
        else:
            self._play_binge(nxt)

    def _toggle_compact(self) -> None:
        self._set_ui_meta("layout", "wide" if self._layout_mode == "compact" else "compact")
        self._apply_layout(force=True)

    def resizeEvent(self, event):  # noqa: ANN001
        super().resizeEvent(event)
        if (self.cfg.ui.layout or "auto").strip().lower() == "auto":
            self._apply_layout()

    def _populate_channels(self) -> None:
        compact = self._layout_mode == "compact"
        # Drop existing buttons but keep the trailing stretch.
        while self.channel_box.count():
            item = self.channel_box.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._channel_buttons = {}
        insert_at = 0
        for num, ch in enumerate(self.channels, start=1):
            if not self._channel_visible(ch):
                continue
            if compact:
                btn = QPushButton(f"{num}  {ch.name}")
                btn.setObjectName("channelCompact")
                btn.setMinimumHeight(48)
                btn.setMaximumHeight(56)
                btn.setMinimumWidth(108)
                btn.setMaximumWidth(168)
                btn.setToolTip(ch.tagline or ch.name)
                if ch.logo:
                    btn.setIcon(QIcon(ch.logo))
                    btn.setIconSize(QSize(22, 22))
                btn.setStyleSheet(
                    f"QPushButton#channelCompact:checked {{ border:1px solid {ch.accent}; }}")
            else:
                btn = QPushButton(f"{num}   {ch.name}\n")
                btn.setObjectName("channel")
                if ch.logo:
                    btn.setIcon(QIcon(ch.logo))
                    btn.setIconSize(QSize(26, 26))
                label = QLabel(ch.tagline, btn)
                label.move(40, 30)
                label.setStyleSheet(
                    f"color:{theme.MUTED}; font-size:10px; font-weight:400;")
                btn.setMinimumHeight(54)
                btn.setStyleSheet(
                    f"QPushButton#channel:checked {{ border:1px solid {ch.accent}; }}")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, c=ch: self._select_channel(c))
            self.channel_group.addButton(btn)
            self.channel_box.insertWidget(insert_at, btn)
            insert_at += 1
            self._channel_buttons[ch.id] = btn
            if self.current_channel and ch.id == self.current_channel.id:
                btn.setChecked(True)
        self.channel_box.addStretch()

    def _populate_days(self) -> None:
        while self.day_bar.count():
            item = self.day_bar.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for b in list(self.day_group.buttons()):
            self.day_group.removeButton(b)
        for i in range(self.cfg.schedule.days):
            day = datetime.fromtimestamp(self.origin_ts) + timedelta(days=i)
            btn = QPushButton(day.strftime("%a %d"))
            btn.setObjectName("day")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if i == self.day_index:
                btn.setChecked(True)
            btn.clicked.connect(lambda _=False, idx=i: self._select_day(idx))
            self.day_group.addButton(btn)
            self.day_bar.addWidget(btn)
        self.day_bar.addStretch()

    def _day_window(self) -> tuple[float, float]:
        start = self.origin_ts + self.day_index * 86400
        return start, start + 86400

    def _refresh_guide(self) -> None:
        if not self.current_channel or not self._channel_visible(self.current_channel):
            self.magazine.populate([], datetime.now().timestamp())
            self.grid.populate([], {}, 0, 0, datetime.now().timestamp())
            return
        now = datetime.now().timestamp()
        if self.guide_stack.currentIndex() == 0:
            start, end = self._day_window()
            programs = [p for p in repo.programs_for(
                self.conn, self.current_channel.id, start, end) if self._program_allowed(p)]
            self.magazine.set_accent(self.current_channel.accent)
            self.magazine.populate(programs, now)
            self.guide_title.setText(f"{self.current_channel.name.upper()}  \u2022  GUIDE")
            cur = self.magazine.refresh_now(now)
            if cur and self.day_index == self._today_index():
                token = self.session_token
                QTimer.singleShot(
                    60, lambda: self.magazine.scroll_to(cur)
                    if self.session_token == token and cur in self.magazine._rows else None)
        else:
            bounds = repo.schedule_bounds(self.conn)
            if not bounds:
                return
            visible = [ch for ch in self.channels if self._channel_visible(ch)]
            by_ch = {ch.id: [p for p in repo.programs_for(
                self.conn, ch.id, bounds[0], bounds[1]) if self._program_allowed(p)]
                     for ch in visible}
            self.grid.populate(visible, by_ch, bounds[0], bounds[1], now)
            self.guide_title.setText("ALL CHANNELS  \u2022  GRID")
            QTimer.singleShot(60, self.grid.scroll_to_now)

    def _today_index(self) -> int:
        now = datetime.now().timestamp()
        idx = int((now - self.origin_ts) // 86400)
        return max(0, min(self.cfg.schedule.days - 1, idx))

    # ====================================================================
    # Selection
    # ====================================================================
    def _remember_channel(self, ch: repo.ChannelInfo) -> None:
        """Keep the previous slug so LAST can flip between two channels."""
        if self.current_channel is not None and self.current_channel.id != ch.id:
            self.prev_channel = self.current_channel
            self._set_ui_meta("prev_channel", self.prev_channel.slug)
        self.current_channel = ch
        self._set_ui_meta("last_channel", ch.slug)

    def _select_channel(self, ch: repo.ChannelInfo) -> None:
        if not self._valid_session() or not self._channel_visible(ch):
            return
        self._remember_channel(ch)
        self._check_channel_button(ch.id)
        self._refresh_guide()
        # A quick burst of static on the switch, like an old set retuning.
        self.player.static_wipe()
        # Pressing a channel button always tunes you in live to whatever is
        # airing right now, mid-show -- even re-pressing the current channel
        # (just like hitting the number on an old remote).
        self._timeshift = False
        self.go_live()

    def _check_channel_button(self, channel_id: int) -> None:
        btn = getattr(self, "_channel_buttons", {}).get(channel_id)
        if btn is not None:
            btn.setChecked(True)

    def _surf(self, delta: int) -> None:
        """Channel up/down, wrapping around the lineup."""
        if not self.channels:
            return
        idx = 0
        if self.current_channel is not None:
            idx = next((i for i, c in enumerate(self.channels)
                        if c.id == self.current_channel.id), 0)
        vis = [c for c in self.channels if self._channel_visible(c)]
        if not vis:
            return
        idx = next((i for i, c in enumerate(vis)
                    if self.current_channel and c.id == self.current_channel.id), 0)
        self._select_channel(vis[(idx + delta) % len(vis)])

    def _tune_number(self, num: int) -> None:
        if 1 <= num <= len(self.channels):
            self._select_channel(self.channels[num - 1])

    def _push_digit(self, digit: int) -> None:
        """Buffer digits so channels 10+ are reachable by number (e.g. 1 then 2
        tunes 12). A leading 0 is ignored; the number commits when no longer
        number could extend it, on Enter, or after a short pause."""
        if not self._num_buffer and digit == 0:
            return
        self._num_buffer += str(digit)
        self.player.flash_osd(f"CH {self._num_buffer}")
        total = len(self.channels)
        n = int(self._num_buffer)
        can_extend = any(
            str(k).startswith(self._num_buffer) and len(str(k)) > len(self._num_buffer)
            for k in range(1, total + 1))
        if n > total or not can_extend:
            self._commit_number()
        else:
            self._num_timer.start(1100)

    def _commit_number(self) -> None:
        self._num_timer.stop()
        if not self._num_buffer:
            return
        num = int(self._num_buffer)
        self._num_buffer = ""
        self._tune_number(num)

    def _channel_visible(self, ch: repo.ChannelInfo) -> bool:
        return bool(self.profile and accounts.channel_allowed(self.conn, self.profile, ch.slug))

    def _last_channel(self) -> None:
        """Flip to the previous channel; pressing again flips back."""
        if self._binge_mode or not self.prev_channel:
            return
        prev = next((c for c in self.channels if c.id == self.prev_channel.id), None)
        if prev is None or not self._channel_visible(prev):
            self.prev_channel = None
            return
        self.player.flash_osd("LAST  " + prev.name)
        self._select_channel(prev)

    def _surprise(self) -> None:
        """Tune to a random channel (other than the current one, if possible)."""
        if not self.channels:
            return
        pool = [c for c in self.channels
                if self._channel_visible(c)
                and (not self.current_channel or c.id != self.current_channel.id)]
        if not pool:
            pool = [c for c in self.channels if self._channel_visible(c)]
        if not pool:
            return
        pick = random.choice(pool)
        self.player.flash_osd("\U0001f3b2 Surprise")
        self._select_channel(pick)

    def _cycle_sleep(self) -> None:
        """Cycle the sleep timer through the presets (last step wraps to off)."""
        self._sleep_idx = (self._sleep_idx + 1) % len(_SLEEP_STEPS)
        minutes = _SLEEP_STEPS[self._sleep_idx]
        if minutes:
            self._sleep_deadline = datetime.now().timestamp() + minutes * 60
            self.sleep_btn.setText(f"\U0001f319 {minutes}m")
            self.player.flash_osd(f"\U0001f319 Sleep {minutes} min")
        else:
            self._sleep_deadline = None
            self.sleep_btn.setText("\U0001f319 Sleep")
            self.player.flash_osd("\U0001f319 Sleep off")

    def _maybe_extend_schedule(self) -> None:
        """Roll a fresh week when the grid is about to run dry, so the guide
        never dead-ends. Only fires when idle and on the main page."""
        if self.worker and self.worker.isRunning():
            return
        if self._stack.currentIndex() != 0:
            return
        bounds = repo.schedule_bounds(self.conn)
        if not bounds:
            return
        now = datetime.now().timestamp()
        if bounds[1] - now < 86400:   # less than a day of programming left
            _log.info("schedule within a day of running out - auto-extending")
            self._run_task(task_schedule, "Extending schedule", automatic=True)

    def _select_day(self, idx: int) -> None:
        self.day_index = idx
        self._refresh_guide()

    def _set_view(self, idx: int) -> None:
        self.guide_stack.setCurrentIndex(idx)
        self._set_ui_meta("last_view", str(idx))
        self._refresh_guide()

    # ====================================================================
    # Playback
    # ====================================================================
    def _on_program_clicked(self, program_id: int) -> None:
        if not self._valid_session():
            return
        prog = repo.get_program(self.conn, program_id)
        if not prog or not self._program_allowed(prog):
            return
        ch = next((c for c in self.channels if c.id == prog.channel_id), None)
        if ch:
            self._remember_channel(ch)
            self._check_channel_button(ch.id)
        # If you click the slot that's on the air right now, you join it live
        # (already in progress); past/future picks preview from the start.
        now = datetime.now().timestamp()
        live = prog.start_ts <= now < prog.end_ts
        self._play(prog, live=live)

    def _enter_timeshift(self) -> None:
        if self.profile and not self._binge_mode:
            self._timeshift = True

    def go_live(self) -> None:
        if not self._valid_session() or not self.current_channel:
            return
        self._timeshift = False
        now = datetime.now().timestamp()
        prog = repo.program_at(self.conn, self.current_channel.id, now)
        if prog:
            self._play(prog, live=True)

    def start_over(self) -> None:
        if self._binge_mode or not self.current_program:
            return
        self._timeshift = True
        self._play(self.current_program, live=False)

    def _play(self, prog: repo.Program, live: bool) -> None:
        if not self._valid_session() or not self._program_allowed(prog):
            return
        # Skip programs whose file is missing, partial, or failed probe.
        if prog and (not prog.playable or not prog.path):
            prog = repo.next_playable(self.conn, prog.channel_id, prog.end_ts)
        if not prog or not prog.path:
            self.player.show_error("Nothing playable on this channel right now")
            return
        if not self._program_allowed(prog):
            return
        start_sec = 0.0
        if live:
            now = datetime.now().timestamp()
            start_sec = max(0.0, now - prog.start_ts)
        self.current_program = prog
        ch = next((c for c in self.channels if c.id == prog.channel_id), None)
        key = repo.episode_key(prog.episode_id) if prog.episode_id else (
            repo.film_key(prog.title_id) if prog.title_id else None)
        self._begin_playback(key, prog.display_title, prog.subtitle, ch.slug if ch else None)
        self.player.video.play(prog.path, start_sec)
        self.player.set_now_playing(ch.name if ch else "", prog.display_title, prog.subtitle)
        nxt = repo.next_playable(self.conn, prog.channel_id, prog.end_ts)
        self.player.set_next(nxt.display_title if nxt and self._program_allowed(nxt) else "")
        self._show_details(prog)

    def _begin_playback(self, key, title, subtitle, channel_slug) -> None:
        self.player.prepare_playback()
        self._playback = {
            "key": key, "title": title, "subtitle": subtitle,
            "channel_slug": channel_slug, "playback_id": uuid.uuid4().hex,
        }

    def _record_progress(self) -> None:
        if not self._playback or not self._valid_session():
            return
        info = self._playback
        key = info["key"]
        permitted = (self._program_allowed(self.current_program) if self.current_program
                     else bool(key and self._key_allowed(key)))
        if not permitted:
            self._playback = None
            self.player.clear_private_state()
            return
        if not key:
            return
        progress = self.player.playback_progress()
        if not progress:
            return
        position, duration = progress
        if position <= 0 or duration <= 0:
            return
        # Metadata is resolved from the local server database at play time, never
        # supplied by editable UI text or an external client.
        try:
            accounts.record_history(
                self.conn, self.account_id, key, title=info["title"],
                subtitle=info["subtitle"], channel_slug=info["channel_slug"],
                position=position, duration=duration, event="client_progress",
                playback_id=info["playback_id"])
            self.conn.commit()
        except accounts.AccountError:
            if self._valid_session():
                _log.warning("Invalid Qt playback progress discarded")

    def _show_details(self, prog: repo.Program) -> None:
        """Push synopsis + cast into the status line / OSD when available."""
        if not prog.title_id:
            return
        details = repo.get_title_details(self.conn, prog.title_id, prog.episode_id)
        if not details:
            return
        bits: list[str] = []
        if details.cast:
            bits.append("Starring " + ", ".join(details.cast[:4]))
        ov = details.episode_overview or details.overview or details.blurb
        if ov:
            bits.append(ov.strip().split(". ")[0][:160])
        if bits:
            self.status_lbl.setText("  ·  ".join(bits))

    def _on_play_error(self, reason: str) -> None:
        if not self.profile or not self._playback:
            return
        self.player.show_error(f"{reason} \u2014 skipping")
        self.status_lbl.setText(reason)
        if self._binge_mode:
            self._binge_advance(1)
            return
        # Auto-advance past a dead file so the channel never sticks on black.
        if self.current_program:
            nxt = repo.next_playable(
                self.conn, self.current_program.channel_id,
                self.current_program.end_ts)
            if nxt:
                self._play(nxt, live=False)

    def _on_end_reached(self) -> None:
        if not self.profile or not self._playback or not self.player._loaded:
            return
        if self._binge_mode:
            self._binge_advance(1)
            return
        if not self.current_program:
            return
        if self._timeshift:
            # The delayed show finished. Catch up to whatever is airing now.
            self.go_live()
            return
        nxt = repo.next_playable(self.conn, self.current_program.channel_id,
                                 self.current_program.end_ts)
        if nxt:
            self._play(nxt, live=False)

    def _play_next(self) -> None:
        if self._binge_mode:
            self._binge_advance(1)
            return
        if not self.current_program:
            return
        nxt = repo.next_playable(self.conn, self.current_program.channel_id,
                                 self.current_program.end_ts)
        if nxt:
            self._play(nxt, live=False)

    def _play_prev(self) -> None:
        if self._binge_mode:
            self._binge_advance(-1)
            return
        if not self.current_program:
            return
        prev = self.conn.execute(
            "SELECT id FROM programs WHERE channel_id=? AND start_ts<? "
            "ORDER BY start_ts DESC LIMIT 1",
            (self.current_program.channel_id, self.current_program.start_ts),
        ).fetchone()
        if prev:
            p = repo.get_program(self.conn, prev["id"])
            if p:
                self._play(p, live=False)

    def _toggle_fullscreen(self) -> None:
        entering = not self.isFullScreen()
        # Cinema mode: hide the chrome so the video fills the screen.
        self.topbar.setVisible(not entering)
        tv_chrome = not entering and not self._binge_mode
        self.sidebar.setVisible(tv_chrome)
        self.guide_panel.setVisible(tv_chrome)
        self.library.setVisible(not entering and self._binge_mode)
        if entering:
            self.showFullScreen()
        else:
            self.showNormal()

    def keyPressEvent(self, event):  # noqa: ANN001
        if not self.profile:
            super().keyPressEvent(event)
            return
        key = event.key()
        if key == Qt.Key.Key_Escape and self.isFullScreen():
            self._toggle_fullscreen()
        elif key == Qt.Key.Key_F:
            self._toggle_fullscreen()
        elif key == Qt.Key.Key_Space:
            self.player.video.toggle_pause()
        elif key == Qt.Key.Key_T:
            self._set_mode(not self._binge_mode)
            (self.mode_binge_btn if self._binge_mode
             else self.mode_tv_btn).setChecked(True)
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_PageUp):
            if not self._binge_mode:
                self._surf(-1)
        elif key in (Qt.Key.Key_Down, Qt.Key.Key_PageDown):
            if not self._binge_mode:
                self._surf(1)
        elif key == Qt.Key.Key_Left:
            self.player.nudge_seek(-30)
        elif key == Qt.Key.Key_Right:
            self.player.nudge_seek(30)
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.player.bump_volume(5)
        elif key == Qt.Key.Key_Minus:
            self.player.bump_volume(-5)
        elif key == Qt.Key.Key_M:
            self.player.toggle_mute()
        elif key == Qt.Key.Key_Backspace:
            if not self._binge_mode:
                self._last_channel()
        elif key == Qt.Key.Key_R:
            self._surprise()
        elif key == Qt.Key.Key_S:
            self._cycle_sleep()
        elif key == Qt.Key.Key_V:
            self._toggle_compact()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._commit_number()
        elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
            if not self._binge_mode:
                self._push_digit(key - Qt.Key.Key_0)
        else:
            super().keyPressEvent(event)

    # ====================================================================
    # Tick
    # ====================================================================
    def _tick(self) -> None:
        now = datetime.now()
        self.clock.setText(now.strftime("%a %d %b   %H:%M:%S"))
        self._tick_count += 1
        now_ts = now.timestamp()
        if not self.profile:
            return
        if self._tick_count % 5 == 0:
            if not self._valid_session():
                return
            self._record_progress()
            permitted = [ch for ch in repo.list_channels(self.conn)
                         if self._channel_visible(ch)]
            if [ch.id for ch in permitted] != [ch.id for ch in self.channels]:
                self.reload()
        # Keep the live ON-AIR markers moving without a click every few seconds.
        if self._tick_count % 5 == 0:
            if self.guide_stack.currentIndex() == 0:
                self.magazine.refresh_now(now_ts)
            else:
                self.grid.update_now(now_ts)
        # Sleep timer: pause playback once the deadline passes.
        if self._sleep_deadline is not None and now_ts >= self._sleep_deadline:
            self._sleep_deadline = None
            self._sleep_idx = 0
            self.sleep_btn.setText("\U0001f319 Sleep")
            self.player.video.set_paused(True)
            self.player.flash_osd("\U0001f319 Sleeping", ms=4000)
        # Every few minutes: refresh health dots and top up the schedule.
        if self._tick_count % 300 == 0:
            self.health.check()
            self._maybe_extend_schedule()

    # ====================================================================
    # Setup / pipeline
    # ====================================================================
    def _start_setup(self, full: bool) -> None:
        self._run_task(task_full_setup, "Setup")

    def _rebuild_schedule(self) -> None:
        self._run_task(task_schedule, "Rebuild schedule")

    def _open_settings(self) -> None:
        if not self._can_manage():
            return
        dlg = AccountSettingsDialog(self.cfg, self)
        self._settings_dialog = dlg
        try:
            if dlg.exec() and self._can_manage():
                self.status_lbl.setText("Settings saved")
                self.player.apply_skin(self.cfg.ui.crt, self.cfg.ui.bw)
                self._apply_layout(force=True)
        finally:
            self._settings_dialog = None
            dlg.deleteLater()

    def _toggle_stream(self) -> None:
        if not self._can_manage():
            return
        from PySide6.QtWidgets import QMessageBox

        from ..stream import StreamServer
        if self._stream_server is not None and self._stream_server.running:
            self._stream_server.stop()
            self._stream_server = None
            self.stream_btn.setChecked(False)
            self.status_lbl.setText("LAN stream stopped")
            _log.info("LAN stream stopped by user")
            return
        try:
            self._stream_server = StreamServer(self.cfg)
            url = self._stream_server.start()
        except OSError as exc:
            self._stream_server = None
            self.stream_btn.setChecked(False)
            _log.error("could not start stream server: %s", exc)
            QMessageBox.warning(
                self, "Stream", f"Couldn't start the stream server:\n{exc}\n\n"
                "Is the port already in use? Change it in Settings.")
            return
        self.stream_btn.setChecked(True)
        self.status_lbl.setText("Streaming \u2192 LAN")
        QMessageBox.information(
            self, "RetroGuide is on the air",
            f"Open this address from any device on your network:\n\n{url}\n\n"
            "Pick a channel and you'll join whatever is airing right now.")

    def _run_task(self, task, label: str, *, automatic: bool = False) -> None:
        if automatic:
            # Only due schedule maintenance may bypass the adult-only manual UI.
            if (task is not task_schedule or not self._valid_session()
                    or self._stack.currentIndex() != 0):
                return
            bounds = repo.schedule_bounds(self.conn)
            if not bounds or bounds[1] - datetime.now().timestamp() >= 86400:
                return
        elif not self._can_manage():
            return
        if self.worker and self.worker.isRunning():
            return
        for button in self._management_task_buttons():
            button.setEnabled(False)
        self.setup_bar.show()
        self.setup_status.setText(f"{label}...")
        self.status_lbl.setText(f"{label}...")
        self.worker = Worker(self.cfg, task, label)
        self.worker.progress.connect(self._on_progress)
        self.worker.done.connect(self._on_task_done)
        self.worker.failed.connect(self._on_task_failed)
        self.worker.start()

    def _enable_task_buttons(self) -> None:
        self._update_management_controls()

    def _on_progress(self, msg: str, cur: int, total: int) -> None:
        # A task started by an adult may finish after a viewer switch.
        if not self.profile or profile_value(self.profile, "role") != "adult":
            return
        self.setup_status.setText(msg)
        pct = f" {int(cur/total*100)}%" if total else ""
        self.status_lbl.setText(f"{msg[:40]}{pct}")
        if total:
            self.setup_bar.setRange(0, total)
            self.setup_bar.setValue(cur)
        else:
            self.setup_bar.setRange(0, 0)

    def _on_task_done(self, msg: str) -> None:
        adult = self.profile and profile_value(self.profile, "role") == "adult"
        notice = msg if adult else "Schedule updated" if self.profile else ""
        self.setup_status.setText(notice)
        self.status_lbl.setText(notice)
        self.setup_bar.hide()
        self._enable_task_buttons()
        self.reload()

    def _on_task_failed(self, msg: str) -> None:
        _log.error("task failed:\n%s", msg)
        self.setup_bar.hide()
        self._enable_task_buttons()
        if not self.profile or profile_value(self.profile, "role") != "adult":
            notice = "Schedule update failed" if self.profile else ""
            self.status_lbl.setText(notice)
            self.setup_status.setText(notice)
            return
        self.setup_status.setText(msg.splitlines()[0])
        self.status_lbl.setText("Error \u2014 see console")
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.warning(self, "Task failed", msg.splitlines()[0])

    def closeEvent(self, event):  # noqa: ANN001
        self._closing = True
        self._record_progress()
        if self.session_token:
            accounts.logout(self.conn, self.session_token)
            self.conn.commit()
        self.session_token = self.profile = None
        if self._stream_server is not None:
            try:
                self._stream_server.stop()
            except Exception:
                _log.exception("error stopping stream server on close")
            self._stream_server = None
        try:
            self.health.shutdown()
        except Exception:
            _log.exception("error stopping health check")
        try:
            self.player.video.shutdown()
        except Exception:
            _log.exception("error shutting down player")
        super().closeEvent(event)
