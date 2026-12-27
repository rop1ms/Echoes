# trim_ui.py
"""Окно «Обрезать трек»: волна с двумя ручками, точное время, прослушивание куска. Работа с файлами — track_trim."""
from __future__ import annotations

import html
import threading

from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLineEdit, QSizePolicy, QVBoxLayout, QWidget

import track_trim as TT
from flac_upgrade import _btn, _lab, _ph

BARS = 900


def _accent() -> QColor:
    try:
        import yamusic_theme
        return QColor(yamusic_theme.YELLOW)
    except Exception:                                      # noqa: BLE001
        return QColor("#ffdb1a")


def peaks(path) -> list:
    import numpy as np
    from daw_dsp import decode
    x = np.abs(decode(path, sr=4000, channels=1, timeout=90)[:, 0])
    m = max(1, x.size // BARS)
    v = x[: x.size // m * m].reshape(-1, m).max(axis=1)[:BARS]
    return [float(a) for a in np.clip(v / max(1e-6, float(np.percentile(v, 99))), 0, 1) ** 0.8]


class Wave(QWidget):
    """Волна трека. Ручки двигаются мышью, колёсико над ручкой — по 0,1 с; щелчок по волне — слушать отсюда."""
    changed = pyqtSignal()
    listen = pyqtSignal(float)

    def __init__(self, dur, parent=None):
        super().__init__(parent)
        self.dur, self.a, self.b = dur, 0.0, dur
        self.v, self.head, self.drag, self.note = [], None, "", "Читаю волну…"
        self.setMinimumHeight(150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)

    PAD = 12

    def x(self, sec) -> float:
        return self.PAD + sec / self.dur * (self.width() - 2 * self.PAD)

    def sec(self, x) -> float:
        return min(self.dur, max(0.0, (x - self.PAD) / max(1, self.width() - 2 * self.PAD) * self.dur))

    def set_range(self, a, b, moved="a"):
        a, b = min(max(0.0, a), self.dur), min(max(0.0, b), self.dur)
        gap = min(TT.MIN_LEN, self.dur)
        if b - a < gap:                                    # ручки не сходятся ближе секунды: упирается та, что двигают
            if moved == "a":
                a = max(0.0, b - gap)
                b = max(b, a + gap)
            else:
                b = min(self.dur, a + gap)
                a = min(a, b - gap)
        self.a, self.b = a, b
        self.update()
        self.changed.emit()

    def near(self, x) -> str:
        da, db = abs(x - self.x(self.a)), abs(x - self.x(self.b))
        if min(da, db) > 14:
            return ""
        return "a" if da < db or da == db and x < self.x(self.a) else "b"

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        x = e.position().x()
        self.drag = self.near(x)
        if not self.drag:
            self.listen.emit(min(max(self.sec(x), self.a), self.b))

    def mouseMoveEvent(self, e):
        x = e.position().x()
        if self.drag == "a":
            self.set_range(self.sec(x), self.b, "a")
        elif self.drag == "b":
            self.set_range(self.a, self.sec(x), "b")
        else:
            self.setCursor(Qt.CursorShape.SizeHorCursor if self.near(x) else Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, _e):
        self.drag = ""

    def wheelEvent(self, e):
        k = self.near(e.position().x())
        if not k or not e.angleDelta().y():
            e.ignore()
            return
        d = 0.1 if e.angleDelta().y() > 0 else -0.1
        self.set_range(self.a + (d if k == "a" else 0), self.b + (d if k == "b" else 0), k)
        e.accept()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h, acc = self.width(), self.height(), _accent()
        box = QRectF(0, 0, w, h - 18)
        bg = QPainterPath()
        bg.addRoundedRect(box, 14, 14)
        p.fillPath(bg, QColor(255, 255, 255, 12))
        xa, xb, mid = self.x(self.a), self.x(self.b), box.center().y()
        p.save()
        p.setClipPath(bg)
        p.fillRect(QRectF(xa, 0, xb - xa, box.height()), QColor(acc.red(), acc.green(), acc.blue(), 26))
        p.restore()
        if self.v:
            step = 4.0
            n = int((w - 2 * self.PAD) / step)
            L = len(self.v)
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(n):
                a, b = i * L // n, max(i * L // n + 1, (i + 1) * L // n)
                x = self.PAD + i * step
                y = max(1.5, max(self.v[a:b]) * (box.height() / 2 - 12))
                p.setBrush(acc if xa <= x + 1.5 <= xb else QColor(255, 255, 255, 46))
                p.drawRoundedRect(QRectF(x, mid - y, 2.6, y * 2), 1.3, 1.3)
        else:
            p.setPen(QColor(255, 255, 255, 120))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, self.note)
        if self.head is not None:
            p.setPen(QPen(QColor(255, 255, 255, 230), 1.4))
            x = self.x(self.head)
            p.drawLine(QPointF(x, 4), QPointF(x, box.height() - 4))
        for x in (xa, xb):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255))
            p.drawRoundedRect(QRectF(x - 1.2, 0, 2.4, box.height()), 1.2, 1.2)
            p.drawRoundedRect(QRectF(x - 5, mid - 16, 10, 32), 5, 5)
            p.setBrush(QColor(0, 0, 0, 120))
            p.drawRoundedRect(QRectF(x - 0.8, mid - 7, 1.6, 14), 0.8, 0.8)
        p.setPen(QColor(255, 255, 255, 110))
        f = self.font()
        f.setPixelSize(11)
        p.setFont(f)
        r = QRectF(self.PAD, h - 16, w - 2 * self.PAD, 16)
        p.drawText(r, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "0:00")
        p.drawText(r, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, TT.fmt(self.dur, False))
        p.end()


class Ear:
    """Прослушивание куска своим маленьким плеером: основной ставится на паузу и потом продолжает."""

    def __init__(self, win):
        self.win, self.inst, self.pl, self.end, self.resume = win, None, None, 0.0, False

    def play(self, path, a, b) -> bool:
        import vlc
        try:
            if self.inst is None:
                self.inst = vlc.Instance("--quiet --no-video")
                self.pl = self.inst.media_player_new()
            m = self.inst.media_new(path)
            m.add_option(f":start-time={a:.3f}")
            m.add_option(f":stop-time={b:.3f}")
            self.pl.stop()
            self.pl.set_media(m)
            if self.win.engine.is_playing():
                self.win.engine.pause()
                self.win._set_playing_ui(False)
                self.resume = True
            self.pl.audio_set_volume(int(self.win.settings.get("volume", 80)))
            return self.pl.play() == 0
        except Exception as e:                             # noqa: BLE001
            print("[trim] play:", e)
            return False

    def pos(self):
        """Где сейчас, сек; None — уже не играет."""
        if self.pl is None:
            return None
        st = str(self.pl.get_state())
        if any(x in st for x in ("Ended", "Stopped", "Error")):
            return None
        return max(0, self.pl.get_time()) / 1000

    def stop(self):
        if self.pl is not None:
            self.pl.stop()

    def close(self, resume=True):
        if self.pl is not None:
            self.pl.stop()
            self.pl.release()
            self.inst.release()
            self.pl = self.inst = None
        if self.resume and resume:
            self.win.engine.play()
            self.win._set_playing_ui(True)
        self.resume = False


class _Bus(QObject):
    peaks = pyqtSignal(object)


class TrimDialog(QDialog):
    def __init__(self, win, t):
        super().__init__(win)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.win, self.t, self.path = win, t, str(t.get("path", ""))
        self.dur = max(0.1, TT.duration(self.path) or float(t.get("duration") or 0))
        self.ear, self.busy, self.gone = Ear(win), False, False
        self.setWindowTitle("Обрезать трек")
        self.resize(780, 500)
        ph, _pw = _ph()
        if ph is not None and win.settings.get("ya_layout", "phantom") == "phantom":
            self.setStyleSheet(ph.app_qss() + ph.qss() + f"QDialog{{background:{ph.BG_RAISED};}}")
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 20, 22, 18)
        v.setSpacing(12)
        v.addWidget(_lab(html.escape(t.get("title") or "Трек"), "PhHeading"))
        if t.get("artist"):
            v.addWidget(_lab(html.escape(t["artist"])))
        self.wave = Wave(self.dur)
        v.addWidget(self.wave, 1)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.e_a, self.e_b = self._time(row, "Начало", "a"), None
        row.addStretch(1)
        self.b_play = _btn("Слушать кусок")
        self.b_play.clicked.connect(self._toggle)
        row.addWidget(self.b_play)
        b = _btn("Слушать конец", "ghost")
        b.setToolTip("Последние три секунды куска")
        b.clicked.connect(lambda: self._listen(max(self.wave.a, self.wave.b - 3)))
        row.addWidget(b)
        row.addStretch(1)
        self.e_b = self._time(row, "Конец", "b")
        v.addLayout(row)
        self.info = _lab("")
        v.addWidget(self.info)
        name = QHBoxLayout()
        name.addWidget(_lab("Название копии"))
        self.e_name = QLineEdit(f"{t.get('title') or 'Трек'} (фрагмент)")
        self.e_name.setObjectName("PhInput")
        self.e_name.setMaxLength(200)
        name.addWidget(self.e_name, 1)
        v.addLayout(name)
        bot = QHBoxLayout()
        self.b_back = _btn("Вернуть до обрезки", "ghost")
        self.b_back.setVisible(TT.backup_of(self.path) is not None)
        self.b_back.clicked.connect(self._restore)
        bot.addWidget(self.b_back)
        b = _btn("Сбросить", "ghost")
        b.clicked.connect(lambda: self.wave.set_range(0.0, self.dur))
        bot.addWidget(b)
        bot.addStretch(1)
        self.b_copy = _btn("Сохранить как копию")
        self.b_copy.clicked.connect(self._copy)
        bot.addWidget(self.b_copy)
        self.b_rep = _btn("Заменить трек", "primary")
        self.b_rep.setToolTip("Прежний трек сохранится, вернуть его можно в меню трека")
        self.b_rep.clicked.connect(self._replace)
        bot.addWidget(self.b_rep)
        v.addLayout(bot)
        self.wave.changed.connect(self._moved)
        self.wave.listen.connect(self._listen)
        self.finished.connect(self._closed)
        self.tm = QTimer(self)
        self.tm.setInterval(50)
        self.tm.timeout.connect(self._tick)
        self._moved()
        self._bus = bus = _Bus()
        bus.peaks.connect(self._peaks)
        path = self.path

        def work():
            try:
                r = peaks(path)
            except Exception as e:                         # noqa: BLE001
                print("[trim] peaks:", e)
                r = []
            try:
                bus.peaks.emit(r)
            except RuntimeError:                           # окно уже закрыли
                pass
        threading.Thread(target=work, name="echoes-trim-wave", daemon=True).start()

    def _time(self, row, text, k):
        row.addWidget(_lab(text))
        m = _btn("−", "small")
        e = QLineEdit()
        e.setObjectName("PhInput")
        e.setFixedWidth(84)
        e.setAlignment(Qt.AlignmentFlag.AlignCenter)
        p = _btn("+", "small")
        for b, d in ((m, -0.1), (p, 0.1)):
            b.setToolTip("На 0,1 секунды")
            b.setAutoRepeat(True)
            b.clicked.connect(lambda _=False, d=d: self._nudge(k, d))
        e.editingFinished.connect(lambda: self._typed(k, e))
        for w in (m, e, p):
            row.addWidget(w)
        return e

    def _nudge(self, k, d):
        w = self.wave
        w.set_range(w.a + (d if k == "a" else 0), w.b + (d if k == "b" else 0), k)

    def _typed(self, k, e):
        x, w = TT.parse(e.text()), self.wave
        if x is None or e.text() == TT.fmt(w.a if k == "a" else w.b):
            self._moved()
            return
        w.set_range(x if k == "a" else w.a, x if k == "b" else w.b, k)

    def _peaks(self, v):
        if not v:
            self.wave.note = "Волна не прочиталась, но резать можно"
        self.wave.v = v
        self.wave.update()

    def _moved(self):
        a, b = self.wave.a, self.wave.b
        self.e_a.setText(TT.fmt(a))
        self.e_b.setText(TT.fmt(b))
        same = a < 0.05 and self.dur - b < 0.05
        self.info.setText("Двигайте ручки по краям волны. Щелчок по волне включает с этого места."
                          if same else f"Останется {TT.fmt(b - a)} из {TT.fmt(self.dur)}")
        for x in (self.b_copy, self.b_rep):
            x.setEnabled(not same and not self.busy)

    # ── слушать ── #

    def _toggle(self):
        if self.tm.isActive():
            self._stop()
        else:
            self._listen(self.wave.a)

    def _listen(self, at):
        if self.busy:
            return
        if at >= self.wave.b - 0.05:
            at = self.wave.a
        if self.ear.play(self.path, at, self.wave.b):
            self.wave.head = at
            self.b_play.setText("Стоп")
            self.tm.start()

    def _stop(self):
        self.tm.stop()
        self.ear.stop()
        self.wave.head = None
        self.wave.update()
        self.b_play.setText("Слушать кусок")

    def _tick(self):
        p = self.ear.pos()
        if p is None or p >= self.wave.b:
            self._stop()
            return
        if p:
            self.wave.head = p
            self.wave.update()

    # ── сделать ── #

    def _work(self, text):
        self.busy = True
        self._stop()
        self.ear.close(resume=False)
        for x in (self.b_copy, self.b_rep, self.b_back):
            x.setEnabled(False)
        self.info.setText(text)

    def _fail(self, err):
        """Не вышло: окно остаётся, выбранный кусок на месте. True — это была ошибка."""
        if not err:
            return False
        if self.gone:
            self.win._toast(f"Не получилось: {err}")
            return True
        self.busy = False
        self._moved()
        self.b_back.setEnabled(True)
        self.info.setText(f"Не получилось: {err}")
        return True

    def _finish(self, text):
        self.win._toast(text)
        if not self.gone:
            self.accept()

    def _replace(self):
        self._work("Обрезаю…")
        a, b = self.wave.a, self.wave.b
        TT.replace(self.win, self.path, a, b, lambda err: self._fail(err) or
                   self._finish("Трек обрезан. Вернуть можно в меню трека: «Вернуть до обрезки»"))

    def _copy(self):
        self._work("Сохраняю копию…")
        title = " ".join(self.e_name.text().split()) or f"{self.t.get('title') or 'Трек'} (фрагмент)"
        TT.save_copy(self.win, self.path, self.wave.a, self.wave.b, title,
                     lambda err, _new: self._fail(err) or self._finish(f"Копия в коллекции: {title}"))

    def _restore(self):
        self._work("Возвращаю…")
        TT.restore(self.win, self.path, lambda err: self._fail(err) or self._finish("Трек снова целый"))

    def _closed(self, _r=0):
        self.gone = True
        self.tm.stop()
        self.ear.close()
