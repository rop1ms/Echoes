# ph_minibar.py
"""
Полоска плеера внизу меню (вид Phantom): пока открыто меню, сам плеер под ним не виден — играющий трек,
перемотка и все кнопки остаются под рукой, как в сервисах с музыкой.

Слева — обложка (клик — свернуть меню к плееру), название, исполнитель, ♥; в центре — ⇄ ⏮ ▶ ⏭ ↻ и перемотка
со временем; справа — текст, очередь и громкость. Правый клик по полоске — меню трека. На узкой панели
(альбом, очередь) остаётся главное. Ведёт её PhantomLayout.tick — меняется только то, что изменилось.
"""
from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

import ph_style as ph
import ph_widgets as pw


class _Cover(QWidget):
    """Обложка 44×44 со скруглением; клик — свернуть меню."""

    def __init__(self, on_click):
        super().__init__()
        self.setFixedSize(ph.px(44), ph.px(44))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Свернуть меню — к плееру")
        self._pm, self._click = QPixmap(), on_click

    def set_image(self, img):
        self._pm = QPixmap()
        if img is not None and not img.isNull():
            d = self.devicePixelRatioF()
            s = int(self.width() * d)
            im = img.scaled(s, s, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                            Qt.TransformationMode.SmoothTransformation)
            self._pm = QPixmap.fromImage(im.copy((im.width() - s) // 2, (im.height() - s) // 2, s, s))
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._click()
        else:
            e.ignore()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(r, ph.px(8), ph.px(8))
        p.fillPath(path, ph.white(.08))
        if not self._pm.isNull():
            p.setClipPath(path)
            p.drawPixmap(r, self._pm, QRectF(self._pm.rect()))
        p.end()


class PhMiniBar(QWidget):
    def __init__(self, lay, parent=None):
        super().__init__(parent)
        self.lay = lay
        sh, win = lay.shell, lay.win
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedHeight(ph.px(58))
        self._state: dict = {}
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(ph.px(12))

        # ── слева: что играет ── #
        self.left = QWidget()
        lh = QHBoxLayout(self.left)
        lh.setContentsMargins(0, 0, 0, 0)
        lh.setSpacing(ph.px(10))
        self.cover = _Cover(lambda: lay.close_overlay())
        lh.addWidget(self.cover)
        tc = QVBoxLayout()
        tc.setSpacing(0)
        tc.addStretch(1)
        self.title = pw.label("—", "PhBody", font=ph.font(ph.TEXT_SM, 650))
        self.artist = pw.label("", "PhSub", font=ph.font(ph.TEXT_XS, 550))
        for lb in (self.title, self.artist):
            lb.setMinimumWidth(1)
            tc.addWidget(lb)
        self.artist.setCursor(Qt.CursorShape.PointingHandCursor)
        self.artist.mousePressEvent = self._artist_click
        tc.addStretch(1)
        lh.addLayout(tc, 1)
        self.b_like = pw.icon_button("heart", "ghost", "sm", 15, "Мне нравится")
        self.b_like.clicked.connect(lambda: sh.current_track() and sh.toggle_like(sh.current_track()))
        lh.addWidget(self.b_like)
        self.left.resizeEvent = lambda e: self._elide()
        row.addWidget(self.left, 3)

        # ── центр: кнопки над перемоткой ── #
        self.mid = QWidget()
        mv = QVBoxLayout(self.mid)
        mv.setContentsMargins(0, 0, 0, 0)
        mv.setSpacing(ph.px(2))
        ctr = QHBoxLayout()
        ctr.setSpacing(ph.px(6))
        self.b_shuffle = pw.icon_button("shuffle", "ghost", "sm", 14, "Перемешать", checkable=True)
        self.b_shuffle.clicked.connect(lambda: win.btn_shuffle.click())
        self.b_prev = pw.icon_button("skip-back", "ghost", "sm", 15, "Предыдущий")
        self.b_prev.clicked.connect(win.prev_track)
        self.b_play = pw.icon_button("play", "solid", "sm", 14, "Играть / пауза")
        self.b_play.clicked.connect(win.toggle_play)
        self.b_next = pw.icon_button("skip-forward", "ghost", "sm", 15, "Следующий")
        self.b_next.clicked.connect(win.next_track)
        self.b_repeat = pw.icon_button("repeat", "ghost", "sm", 14, "Повтор", checkable=True)
        self.b_repeat.clicked.connect(win._cycle_repeat)
        ctr.addStretch(1)
        for b in (self.b_shuffle, self.b_prev, self.b_play, self.b_next, self.b_repeat):
            ctr.addWidget(b)
        ctr.addStretch(1)
        mv.addLayout(ctr)
        sk = QHBoxLayout()
        sk.setSpacing(ph.px(8))
        tf = ph.font(ph.TEXT_2XS, 600, tnum=True)
        self.t_pos, self.t_dur = pw.label("0:00", "PhSub", font=tf), pw.label("0:00", "PhSub", font=tf)
        for lb, al in ((self.t_pos, Qt.AlignmentFlag.AlignRight), (self.t_dur, Qt.AlignmentFlag.AlignLeft)):
            lb.setFixedWidth(ph.px(44))
            lb.setAlignment(al | Qt.AlignmentFlag.AlignVCenter)
        self.seek = pw.PhSeek()
        self.seek.released.connect(sh._seek_frac)
        self.seek.moved.connect(lambda f: self.t_pos.setText(_fmt(f * self._state.get("dur", 0.0))))
        sk.addWidget(self.t_pos)
        sk.addWidget(self.seek, 1)
        sk.addWidget(self.t_dur)
        mv.addLayout(sk)
        row.addWidget(self.mid, 5)

        # ── справа: текст, очередь, громкость ── #
        self.right = QWidget()
        rh = QHBoxLayout(self.right)
        rh.setContentsMargins(0, 0, 0, 0)
        rh.setSpacing(ph.px(4))
        rh.addStretch(1)
        self.b_text = pw.icon_button("mic-vocal", "ghost", "sm", 15, "Текст песни")
        self.b_text.clicked.connect(lambda: sh.show_page("lyrics"))
        self.b_queue = pw.icon_button("list-music", "ghost", "sm", 15, "Очередь")
        self.b_queue.clicked.connect(self._queue)
        self.b_vol = pw.icon_button("volume-1", "ghost", "sm", 15, "Выключить / включить звук")
        self.b_vol.clicked.connect(lambda: sh._toggle_mute())
        self.vol = pw.PhSeek(always_thumb=True)
        self.vol.setFixedWidth(ph.px(96))
        self.vol.moved.connect(lambda f: win.vol.setValue(int(round(f * 100))))
        self.vol.released.connect(lambda f: win.vol.setValue(int(round(f * 100))))
        for b in (self.b_text, self.b_queue, self.b_vol, self.vol):
            rh.addWidget(b)
        self.right.wheelEvent = self._wheel
        row.addWidget(self.right, 3)
        self.set_track(sh.current_track())

    # ── действия ── #
    def _artist_click(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.lay.shell._open_current_artist()
        else:
            e.ignore()

    def _queue(self):
        sh = self.lay.shell
        if sh._cur_page == "queue":
            sh.go_back()
        else:
            sh.show_page("queue")

    def _wheel(self, e):
        v = self.lay.win.vol
        v.setValue(max(0, min(100, v.value() + (5 if e.angleDelta().y() > 0 else -5))))
        e.accept()

    def contextMenuEvent(self, e):
        t = self.lay.shell.current_track()
        if t:
            self.lay.shell.track_menu(t, e.globalPos())

    # ── данные ── #
    def set_track(self, t):
        from ph_shell import _artist, _title
        self._names = (_title(t) if t else "Ничего не играет", _artist(t) if t else "")
        self._state.pop("like", None)
        self._elide()

    def set_cover(self, img):
        self.cover.set_image(img)

    def _elide(self):
        if not hasattr(self, "_names"):
            return
        w = self.left.width() - self.cover.width() - self.b_like.width() - ph.px(24)
        for lb, text in zip((self.title, self.artist), self._names):
            lb.setText(lb.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, max(ph.px(40), w)))
            lb.setToolTip(text)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        W = self.width()
        narrow = W < ph.px(720)                                # альбом/очередь открыты узкой панелью
        for b in (self.b_shuffle, self.b_repeat, self.b_text, self.vol):
            b.setVisible(not narrow)
        self.layout().setStretch(0, 3)
        self.layout().setStretch(1, 4 if narrow else 5)
        self.layout().setStretch(2, 0 if narrow else 3)
        self.layout().activate()
        self._elide()

    def sync(self):
        """Меню открывается: показать то, что сейчас, не дожидаясь часов плеера."""
        sh = self.lay.shell
        try:
            e = self.lay.win.engine
            self.set_track(sh.current_track())
            self.tick(bool(e.is_playing()), float(e.get_position() or 0), float(e.duration or 0))
        except Exception as ex:                                # noqa: BLE001
            print("[ph] bar:", ex)

    def tick(self, playing: bool, pos: float, dur: float):
        from ph_shell import _heart_icon
        sh, w, st = self.lay.shell, self.lay.win, self._state
        if st.get("play") != playing:
            st["play"] = playing
            self.b_play.setIcon(ph.icon("pause" if playing else "play", 14, (5, 5, 5, 1.0), (5, 5, 5, 1.0)))
        st["dur"] = dur
        self.seek.set_value(pos / dur if dur > 0 else 0.0)
        sec = (int(pos), int(dur))
        if st.get("sec") != sec and not self.seek._drag:
            st["sec"] = sec
            self.t_pos.setText(_fmt(pos))
            self.t_dur.setText(_fmt(dur))
        shuf, rm = bool(w.shuffle), int(getattr(w, "repeat_mode", 0))
        if st.get("shuf") != shuf:
            st["shuf"] = shuf
            self.b_shuffle.setChecked(shuf)
        if st.get("rm") != rm:
            st["rm"] = rm
            self.b_repeat.setChecked(rm != 0)
            self.b_repeat.setIcon(ph.icon("repeat-1" if rm == 2 else "repeat", 14, ph.TEXT_SECONDARY,
                                          ph.TEXT_PRIMARY))
        t = sh.current_track()
        liked = bool(t and sh.is_liked(t))
        if st.get("like") != liked:
            st["like"] = liked
            self.b_like.setIcon(_heart_icon(15) if liked else ph.icon("heart", 15))
        vol = w.vol.value()
        if st.get("vol") != vol:
            st["vol"] = vol
            self.vol.set_value(vol / 100.0)
            self.b_vol.setIcon(ph.icon("volume-x" if vol == 0 else "volume-1" if vol < 50 else "volume-2", 15))


def _fmt(sec) -> str:
    sec = max(0, int(float(sec or 0)))
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"
