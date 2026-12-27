# yandex_ui.py
"""Карточка «Яндекс Музыка» в Настройках → Медиатека: вход, что он даёт, перенос лайков и плейлистов, выход."""
from __future__ import annotations

import threading

from PyQt6.QtCore import QUrl, Qt, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout

import settings_inline as si
import yandex_account as A

ABOUT = (
    ("Как войти", "Откроется окошко с настоящей страницей Яндекса. Войдите там как обычно и разрешите доступ — "
                  "окошко закроется само. Пароль вводится только у Яндекса, ECHOES его не видит."),
    ("Что это даёт", "Ваши лайки и плейлисты, в том числе закрытые. Перенесённые плейлисты могут сами пополняться раз в день."),
    ("Чего не будет", "Звук Яндекса, в том числе FLAC по подписке. Яндекс отдаёт его только своим приложениям. "
                      "Перенесённые треки играют из вашей коллекции, а если их там нет — с YouTube Music и SoundCloud."),
    ("О чём помнить", "У Яндекса нет официального входа для сторонних плееров, поэтому на странице согласия будет "
                      "указана сама Яндекс Музыка. Вход может перестать работать в любой день, а Яндекс — ограничить "
                      "аккаунт. ECHOES только читает списки и ничего в аккаунте не меняет."),
    ("Где ключ", "Ключ доступа хранится зашифрованным на этом компьютере. «Выйти» стирает его здесь; закрыть доступ "
                 "совсем можно в Яндекс ID."),
)


class YandexCard(QFrame):
    _login = pyqtSignal(object, str)
    _lists = pyqtSignal(object, str)

    def __init__(self, win, icon, accent="#ffdb1a"):
        super().__init__()
        self.win = win
        self.setObjectName("InlineSection")
        self.setStyleSheet(si.QSS)
        self.setMaximumWidth(760)
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 14)
        v.setSpacing(10)
        h = QHBoxLayout()
        h.setSpacing(12)
        h.addWidget(si._IconTile(icon, accent))
        col = QVBoxLayout()
        col.setSpacing(1)
        col.addWidget(self._lab("Яндекс Музыка", "InlineTitle"))
        self.state = self._lab("", "InlineSub")
        col.addWidget(self.state)
        h.addLayout(col, 1)
        v.addLayout(h)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.b_in = self._btn("Зайти в аккаунт Яндекс Музыки", self.sign_in)
        self.b_lists = self._btn("Перенести лайки и плейлисты", self.lists)
        self.b_out = self._btn("Выйти", self.sign_out)
        self.b_id = self._btn("Доступы в Яндекс ID", self._manage)
        for b in (self.b_in, self.b_lists, self.b_id, self.b_out):
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        for t, s in ABOUT:
            c = QVBoxLayout()
            c.setSpacing(1)
            a = self._lab(t, "InlineSub")
            a.setStyleSheet("font-weight:700;color:#d6d6dc;")
            c.addWidget(a)
            c.addWidget(self._lab(s, "InlineSub"))
            v.addLayout(c)
        self._busy = ""
        self._login.connect(self._signed)
        self._lists.connect(self._got_lists)
        self.refresh()

    @staticmethod
    def _lab(text, name):
        w = QLabel(text)
        w.setObjectName(name)
        w.setWordWrap(True)
        w.setTextFormat(Qt.TextFormat.PlainText)
        return w

    @staticmethod
    def _btn(text, fn):
        b = QPushButton(text)
        b.setObjectName("InlineAct")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(fn)                                 # метод, не замыкание: иначе карточка держит сама себя
        # и удаляется после Qt (падало при выходе)
        return b

    def _manage(self, _=False):
        QDesktopServices.openUrl(QUrl(A.MANAGE))

    def refresh(self, note=""):
        i = A.info()
        ok = bool(i) and not i["stale"]
        self.b_in.setVisible(not ok)
        self.b_in.setText("Отменить вход" if self._busy == "login" else "Зайти в аккаунт Яндекс Музыки")
        self.b_lists.setVisible(ok)
        self.b_lists.setEnabled(not self._busy)
        self.b_out.setVisible(bool(i))
        self.b_id.setVisible(bool(i))
        if note:
            s = note
        elif self._busy == "login":
            s = "Войдите в открывшемся окошке Яндекса…"
        elif ok:
            s = f"Вы вошли: {i['name']}" + (" · подписка Плюс есть" if i["plus"] else " · подписки Плюс нет")
        elif i:
            s = "Вход устарел — войдите ещё раз"
        else:
            s = "Вы не вошли. Вход нужен только для лайков и закрытых плейлистов"
        self.state.setText(s)

    # ── вход ── #
    def sign_in(self, _=False):
        if self._busy == "login":
            A.cancel_login()
            return
        self._busy = "login"
        g = self.win.frameGeometry()
        k = self.win.devicePixelRatioF()                       # окошко меряет экран в настоящих пикселях

        def done(res, err):
            try:
                self._login.emit(res, err)
            except RuntimeError:                               # настройки уже перестроены
                pass
        started = A.login(done, (g.x() * k, g.y() * k, g.width() * k, g.height() * k))
        if not started:
            self._busy = ""
        else:
            self.refresh()

    def _signed(self, res, err):
        self._busy = ""
        self.refresh(err)
        if res:
            self.win._toast(f"Яндекс Музыка: вы вошли как {res['name']}")
            self.lists()

    def sign_out(self, _=False):
        if QMessageBox.question(self.win, "Выйти из Яндекс Музыки",
                                "ECHOES забудет ключ доступа. Перенесённые плейлисты останутся, но свои закрытые "
                                "плейлисты и лайки больше не будут пополняться.") == QMessageBox.StandardButton.Yes:
            A.logout()
            self.refresh()

    # ── лайки и плейлисты ── #
    def lists(self, _=False):
        if self._busy:
            return
        self._busy = "lists"
        self.refresh("Читаю список плейлистов…")

        def work():
            try:
                res, err = A.playlists(), ""
            except Exception as e:                             # noqa: BLE001
                res, err = None, str(e)
            try:
                self._lists.emit(res, err)
            except RuntimeError:
                pass
        threading.Thread(target=work, daemon=True, name="yandex-lists").start()

    def _got_lists(self, res, err):
        self._busy = ""
        if res is None or not res:
            self.refresh(err or "В аккаунте пока нет ни лайков, ни плейлистов")
            return
        self.refresh()
        from spotify_import import SpotifyImportDialog
        d = SpotifyImportDialog(self.win, provider="yandex")
        d.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        d.setWindowTitle("Перенести из Яндекс Музыки")
        d.show_account(A.info()["name"], res)
        d.show()
