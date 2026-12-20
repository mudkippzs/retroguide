"""Viewer sign-in and own-PIN dialogs; account administration stays in the CLI."""
from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
)

from .. import accounts


def profile_value(profile, name: str, default=None):
    """Read public profiles, whether supplied as a mapping or a dataclass."""
    if isinstance(profile, Mapping):
        return profile.get(name, default)
    return getattr(profile, name, default)


def pin_is_set(profile) -> bool:
    return bool(profile_value(profile, "pin_set",
                              profile_value(profile, "has_pin", True)))


class AccountDialog(QDialog):
    """Authenticate a configured profile; never retain a PIN after submission."""

    def __init__(self, conn, parent=None, selected_id=None):
        super().__init__(parent)
        self.conn = conn
        self.token = None
        self.profile = None
        self.setWindowTitle("Who's watching?")
        self.setModal(True)
        layout = QFormLayout(self)
        self.profiles = QComboBox()
        self.profiles.setToolTip(
            "Choose a configured viewer; each viewer has private progress and queues.")
        for profile in accounts.list_profiles(conn):
            avatar = profile_value(profile, "avatar", "🐱")
            name = profile_value(profile, "name", "Viewer")
            self.profiles.addItem(f"{avatar}  {name}", profile)
            if str(profile_value(profile, "id")) == str(selected_id):
                self.profiles.setCurrentIndex(self.profiles.count() - 1)
        self.pin = self._pin_field("Your PIN is used only to sign in, never remembered.")
        self.confirm = self._pin_field("Repeat the new PIN to prevent a typing mistake.")
        self.confirm_label = QLabel("Confirm new PIN")
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setToolTip(
            "Sign in to this viewer only; a new PIN must match its confirmation.")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setToolTip(
            "Stay signed out; playback and private content remain unavailable.")
        self.buttons.accepted.connect(self._submit)
        self.buttons.rejected.connect(self.reject)
        layout.addRow("Viewer", self.profiles)
        layout.addRow("PIN", self.pin)
        layout.addRow(self.confirm_label, self.confirm)
        layout.addRow(self.message)
        layout.addRow(self.buttons)
        self.profiles.currentIndexChanged.connect(self._selection_changed)
        self._selection_changed()

    @staticmethod
    def _pin_field(tooltip: str) -> QLineEdit:
        field = QLineEdit()
        field.setEchoMode(QLineEdit.EchoMode.Password)
        field.setInputMethodHints(Qt.InputMethodHint.ImhDigitsOnly
                                  | Qt.InputMethodHint.ImhSensitiveData)
        field.setToolTip(tooltip)
        return field

    def _selection_changed(self) -> None:
        self.pin.clear()
        self.confirm.clear()
        profile = self.profiles.currentData()
        setup = profile is not None and not pin_is_set(profile)
        self.confirm.setVisible(setup)
        self.confirm_label.setVisible(setup)
        self.message.setText(
            "Choose and confirm a PIN for this viewer." if setup else
            "Enter this viewer's PIN." if profile is not None else
            "No active viewers are configured. Configure accounts with the local CLI.")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(
            profile is not None)

    def _submit(self) -> None:
        profile = self.profiles.currentData()
        if profile is None:
            return
        pin, confirmation = self.pin.text(), self.confirm.text()
        self.pin.clear()
        self.confirm.clear()
        setup = not pin_is_set(profile)
        if setup and pin != confirmation:
            self.message.setText("The new PINs do not match. Try again.")
            return
        try:
            token = accounts.authenticate(
                self.conn, profile_value(profile, "id"), pin,
                setup=setup, client_key="qt")
            if not token:
                raise ValueError("Sign-in failed.")
            current = accounts.session_account(self.conn, token)
            if current is None:
                raise ValueError("This viewer is unavailable.")
            self.conn.commit()
        except (ValueError, PermissionError) as exc:
            self.message.setText(str(exc) or "Sign-in failed.")
            return
        self.token, self.profile = token, current
        self.accept()

    def done(self, result: int) -> None:
        self.pin.clear()
        self.confirm.clear()
        super().done(result)


class ChangePinDialog(QDialog):
    """Change only the signed-in viewer's PIN, with current-PIN authentication."""

    def __init__(self, conn, token, parent=None):
        super().__init__(parent)
        self.conn, self.token = conn, token
        self.setWindowTitle("Change my PIN")
        form = QFormLayout(self)
        self.old = AccountDialog._pin_field("Authenticate with this viewer's current PIN.")
        self.new = AccountDialog._pin_field("Choose a new PIN for this viewer only.")
        self.confirm = AccountDialog._pin_field("Repeat the new PIN before saving it.")
        self.message = QLabel()
        form.addRow("Current PIN", self.old)
        form.addRow("New PIN", self.new)
        form.addRow("Confirm new PIN", self.confirm)
        form.addRow(self.message)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setToolTip(
            "Change only this viewer's PIN after checking the current PIN.")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setToolTip(
            "Keep the current PIN unchanged.")
        buttons.accepted.connect(self._submit)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _submit(self) -> None:
        old, new, confirmation = self.old.text(), self.new.text(), self.confirm.text()
        for field in (self.old, self.new, self.confirm):
            field.clear()
        if new != confirmation:
            self.message.setText("The new PINs do not match.")
            return
        try:
            profile = accounts.session_account(self.conn, self.token)
            if profile is None:
                raise PermissionError("Sign in again before changing your PIN.")
            accounts.change_pin(self.conn, profile_value(profile, "id"), old, new)
            self.conn.commit()
        except (ValueError, PermissionError) as exc:
            self.message.setText(str(exc))
            return
        self.accept()

    def done(self, result: int) -> None:
        for field in (self.old, self.new, self.confirm):
            field.clear()
        super().done(result)
