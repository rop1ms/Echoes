# mix_editor.py
"""Редактор перехода «Микса»: две волны с битами, длина, пресеты, кривые, прослушивание."""
from __future__ import annotations

import base64
import copy

import numpy as np
from PyQt6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                             QVBoxLayout, QWidget)

import mix_core
import mix_ui

BLUE = "#6fb7ff"
PARAMS = (("volume", "Громкость"), ("low", "Низ"), ("mid", "Середина"), ("high", "Верх"), ("filter", "Фильтр"))
CURVE_MAX = 1.25                                               # верх шкалы громкости и полос


class WaveView(QWidget):
    """Волны конца A и начала B в общем времени: 0 — начало перехода. Тянуть волну — двигать трек."""
    moved = pyqtSignal(str, float)                             # дека, новая секунда исходника в начале перехода
    curve = pyqtSignal()
    edge = pyqtSignal(str, float, bool)                        # край, секунда в шкале плана на момент нажатия, свободно

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(250)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.a = self.b = None
        self.wave = {}
        self.plan, self.curves, self.param = None, None, "volume"
        self.zoom, self.head = 1.0, None
        self._drag, self._buf, self._hot = None, None, None
        self.editable = True
        self._frame = None                                     # пока тянут край, масштаб стоит на месте

    def set_tracks(self, a, b):
        self.a, self.b = a, b
        for d, x in (("a", a), ("b", b)):
            self.wave[d] = tuple(np.frombuffer(base64.b64decode(x.get(k, "")), np.uint8).astype(np.float32) / 255
                                 for k in ("wave", "wave_low")) + (float(x.get("wave_fps", 50)),)

    def show_plan(self, plan, curves):
        self.plan, self.curves, self._buf = plan, curves, None
        self.update()

    # время <-> пиксели
    def span(self):
        if self._frame:
            return self._frame
        ln = self.plan["length"] if self.plan else 0.0
        bar = self.bar()
        pad = 4 * bar / self.zoom
        return -pad, max(ln, 0.01) + pad

    def bar(self):
        g = mix_core.grid_of(self.a) or mix_core.grid_of(self.b)
        return 240.0 / max(50.0, g.bpm) if g else 2.0

    def x(self, t):
        t0, t1 = self.span()
        return (t - t0) / (t1 - t0) * self.width()

    def t(self, x):
        t0, t1 = self.span()
        return t0 + x / max(1, self.width()) * (t1 - t0)

    def lane(self, d) -> QRectF:
        h = (self.height() - 26) / 2
        return QRectF(0, 0 if d == "a" else h + 6, self.width(), h)

    def _src(self, d, o):
        p = self.plan
        if d == "a":
            return p["out_start"] + o
        w = p["warp"]
        return np.where(o < 0, p["in_start"] + o * p["rate"], np.interp(o, *self._map)) if self._map else p["in_start"] + o

    def _out(self, d, s):
        p = self.plan
        if d == "a":
            return s - p["out_start"]
        if not self._map:
            return s - p["in_start"]
        return (s - p["in_start"]) / p["rate"] if s < p["in_start"] else float(np.interp(s, self._map[1], self._map[0]))

    def _render(self):
        dpr = self.devicePixelRatioF()
        pm = QPixmap(int(self.width() * dpr), int(self.height() * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        yt = mix_ui._yt()
        acc = {"a": QColor(yt.YELLOW), "b": QColor(BLUE)}
        t0, t1 = self.span()
        w = self.plan["warp"]
        self._map = None
        if w.k:
            o = np.linspace(0, max(0.1, t1 + 1), 400)
            self._map = (o, np.array([w.src(v) for v in o]))
        x0, x1 = self.x(0), self.x(self.plan["length"])
        for d in "ab":
            r = self.lane(d)
            path = QPainterPath()
            path.addRoundedRect(r, 12, 12)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillPath(path, QColor(255, 255, 255, 12))
            p.setClipPath(path)
            if x1 - x0 > 1:
                p.fillRect(QRectF(x0, r.top(), x1 - x0, r.height()), QColor(255, 255, 255, 14))
            an = self.a if d == "a" else self.b
            # доли и первые доли
            g = mix_core.grid_of(an)
            if g:
                s0, s1 = float(self._src(d, np.float64(t0))), float(self._src(d, np.float64(t1)))
                i0, i1 = int(np.floor(g.index(s0))), int(g.index(s1)) + 1       # в пустоте сетка продолжается
                per = self.width() / max(1, i1 - i0)
                for i in range(i0, i1 + 1):
                    down = (i - g.phase) % 4 == 0
                    if not down and per < 5:
                        continue
                    x = self.x(self._out(d, g.time(i)))
                    p.fillRect(QRectF(x - .5, r.top(), 1, r.height()), QColor(255, 255, 255, (90 if down else 28) // (1 if 0 <= g.time(i) <= an["dur"] else 2)))
            # волна
            pk, lw, fps = self.wave[d]
            n = max(1, self.width() // 2)
            o = t0 + (np.arange(n) + .5) / n * (t1 - t0)
            s = np.asarray(self._src(d, o))
            step = max(1, int(np.ceil(fps * (t1 - t0) / n)))
            idx = (s * fps).astype(int)
            ok = (idx >= 0) & (idx < len(pk))
            mid, half = r.center().y(), r.height() * .40
            for arr, col in ((pk, QColor(255, 255, 255, 88)), (lw, QColor(acc[d].red(), acc[d].green(), acc[d].blue(), 170))):
                if not len(arr):
                    continue
                v = np.zeros(n, np.float32)
                for k in range(step):
                    v = np.maximum(v, np.where(ok, arr[np.clip(idx + k, 0, len(arr) - 1)], 0))
                for i in np.nonzero(v > .004)[0]:
                    h = max(1.0, float(v[i]) * half)
                    p.fillRect(QRectF(i * 2, mid - h, 1.4, 2 * h), col)
            # дропы
            p.setFont(yt.ya_font(10, QFont.Weight.Bold))
            for q in an.get("drops") or []:
                x = self.x(self._out(d, q["t"]))
                if -20 < x < self.width():
                    p.fillRect(QRectF(x - 1, r.top(), 2, r.height()), acc[d])
                    p.setPen(acc[d])
                    p.drawText(QPointF(x + 5, r.bottom() - 8), "дроп")
            p.setClipping(False)
        # шкала тактов
        p.setFont(yt.ya_font(10))
        p.setPen(QColor(yt.MUTED))
        bar = self.bar()
        k0, k1 = int(np.ceil(t0 / bar)), int(t1 / bar)
        every = max(1, int(np.ceil((k1 - k0) / 16)))
        for k in range(k0, k1 + 1):
            if k % every == 0:
                x = self.x(k * bar)
                p.drawText(QRectF(x - 24, self.height() - 17, 48, 16), Qt.AlignmentFlag.AlignCenter,
                           "0" if k == 0 else f"{k:+d}")
        for x in (x0, x1):
            p.fillRect(QRectF(x - 1, 0, 2, self.height() - 20), QColor(255, 255, 255, 190))
        if self.editable:                                      # ручки: края перехода можно тянуть
            y = self.lane("a").bottom() + 3
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(QColor("#141414"), 2))
            p.setBrush(QColor("#ffffff"))
            for x in (x0, x1):
                p.drawRoundedRect(QRectF(x - 5, y - 15, 10, 30), 5, 5)
        p.end()
        self._buf = pm

    # кривая: значение -> y внутри дорожки
    def _y(self, d, v):
        r = self.lane(d).adjusted(0, 10, 0, -10)
        f = (v + 1) / 2 if self.param == "filter" else v / CURVE_MAX
        return r.bottom() - f * r.height()

    def _v(self, d, y):
        r = self.lane(d).adjusted(0, 10, 0, -10)
        f = min(1.0, max(0.0, (r.bottom() - y) / r.height()))
        v = f * 2 - 1 if self.param == "filter" else f * CURVE_MAX
        rest = 0.0 if self.param == "filter" else 1.0
        return rest if abs(v - rest) < 0.03 else round(v, 3)

    def pts(self, d):
        c = self.curves.get(f"{self.param}_{d}") or []
        rest = 0.0 if self.param == "filter" else 1.0
        return c if c else [[0, rest], [1, rest]]

    def paintEvent(self, _):
        p = QPainter(self)
        yt = mix_ui._yt()
        if not self.plan:
            p.setPen(QColor(yt.MUTED))
            p.setFont(yt.ya_font(14))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       "Без микса: следующий трек начнётся сразу после этого")
            return
        if self._buf is None:
            self._render()
        p.drawPixmap(0, 0, self._buf)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ln = self.plan["length"]
        if ln > 0.02:
            for d in "ab":
                col = QColor(yt.YELLOW if d == "a" else BLUE)
                path = QPainterPath()
                pts = self.pts(d)
                first = pts[0]
                path.moveTo(self.x(0), self._y(d, first[1]))
                for t, v in pts:
                    path.lineTo(self.x(t * ln), self._y(d, v))
                path.lineTo(self.x(ln), self._y(d, pts[-1][1]))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(0, 0, 0, 150), 5))
                p.drawPath(path)
                p.setPen(QPen(col, 2.4))
                p.drawPath(path)
                if self.editable:
                    for k, (t, v) in enumerate(pts):
                        hot = self._hot == (d, k)
                        p.setPen(QPen(QColor("#141414"), 2))
                        p.setBrush(col)
                        p.drawEllipse(QPointF(self.x(t * ln), self._y(d, v)), 6.5 if hot else 5, 6.5 if hot else 5)
        if self._frame and ln:                                 # длина рядом с краем, пока его тянут
            text = self.length_text()
            p.setFont(yt.ya_font(12, QFont.Weight.Bold))
            w = p.fontMetrics().horizontalAdvance(text) + 20
            x = min(max(4.0, (self.x(0) + self.x(ln) - w) / 2), self.width() - w - 4)
            r = QRectF(x, self.lane("a").bottom() - 10, w, 26)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(20, 20, 20, 235))
            p.drawRoundedRect(r, 13, 13)
            p.setPen(QColor("#ffffff"))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
        if self.head is not None:
            x = self.x(self.head)
            p.fillRect(QRectF(x - 1, 0, 2, self.height() - 20), QColor("#ff5a5a"))

    # мышь
    def _point(self, pos):
        if not self.plan or self.plan["length"] < .02 or not self.editable:
            return None
        best = None
        for d in "ab":
            for k, (t, v) in enumerate(self.pts(d)):
                q = QPointF(self.x(t * self.plan["length"]), self._y(d, v)) - pos
                m = abs(q.x()) + abs(q.y())
                if m < 13 and (best is None or m < best[0]):
                    best = (m, d, k)
        return best and best[1:]

    def _edge(self, pos):
        """Край перехода под мышью. «cut» — точка: куда потянут, тот край и поедет."""
        if not self.plan or not self.editable or pos.y() > self.height() - 20:
            return None
        s, e = abs(pos.x() - self.x(0)), abs(pos.x() - self.x(self.plan["length"]))
        if min(s, e) > 8:
            return None
        return "cut" if self.plan["length"] < .02 else "start" if s < e else "end"

    def length_text(self):
        n = round(self.plan["beats"] / 4, 2)
        word = "такта" if n % 1 or n in (2, 3, 4, 22, 23, 24, 32) else "такт" if n in (1, 21, 31) else "тактов"
        return f"{n:g} {word}  ·  {self.plan['length']:.2f} с".replace(".", ",")

    def _own(self, d):
        key = f"{self.param}_{d}"
        if not self.curves.get(key):
            self.curves[key] = [list(x) for x in self.pts(d)]
        return self.curves[key]

    def mousePressEvent(self, e):
        if not self.plan or not self.editable:
            return
        pos = e.position()
        hit = self._point(pos)
        if e.button() == Qt.MouseButton.RightButton:
            if hit:
                c = self._own(hit[0])
                if 0 < hit[1] < len(c) - 1:
                    c.pop(hit[1])
                    self._hot = None
                    self.curve.emit()
                    self.update()
            return
        if hit:
            self._drag = ("pt",) + hit
            return
        side = self._edge(pos)
        if side and e.button() == Qt.MouseButton.LeftButton:
            self._frame = self.span()
            self._drag = ["edge", side, self.plan, self._frame, pos.x() - self.x(0 if side != "end" else self.plan["length"])]
            self.setCursor(Qt.CursorShape.SizeHorCursor)
            return
        d = "a" if pos.y() < self.lane("b").top() else "b"
        self._drag = ("wave", d, pos.x(), self.plan["out_start" if d == "a" else "in_start"])
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseDoubleClickEvent(self, e):
        if not self.plan or not self.editable or self.plan["length"] < .02 or e.button() != Qt.MouseButton.LeftButton:
            return
        t = self.t(e.position().x()) / self.plan["length"]
        d = "a" if e.position().y() < self.lane("b").top() else "b"
        if 0 < t < 1 and not self._point(e.position()):
            c = self._own(d)
            c.append([round(t, 4), self._v(d, e.position().y())])
            c.sort(key=lambda q: q[0])
            self._drag = None
            self.curve.emit()
            self.update()

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._drag is None:
            hot = self._point(pos)
            if hot != self._hot:
                self._hot = hot
                self.update()
            self.setCursor(Qt.CursorShape.PointingHandCursor if hot else Qt.CursorShape.SizeHorCursor if self._edge(pos) else Qt.CursorShape.OpenHandCursor
                           if self.plan and self.editable else Qt.CursorShape.ArrowCursor)
            return
        if self._drag[0] == "pt":
            _, d, k = self._drag
            c = self._own(d)
            t = self.t(pos.x()) / self.plan["length"]
            lo = 0.0 if k == 0 else c[k - 1][0] + .002
            hi = 1.0 if k == len(c) - 1 else c[k + 1][0] - .002
            c[k] = [0.0 if k == 0 else 1.0 if k == len(c) - 1 else round(min(hi, max(lo, t)), 4), self._v(d, pos.y())]
            self.curve.emit()
            self.update()
            return
        free = bool(e.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier))
        if self._drag[0] == "edge":
            _, side, p0, (t0, t1), grab = self._drag
            o = t0 + (pos.x() - grab) / max(1, self.width()) * (t1 - t0)
            if side == "cut":
                if abs(o) < 4 * (t1 - t0) / max(1, self.width()):
                    return
                side = self._drag[1] = "end" if o > 0 else "start"
            self.edge.emit(side, o, free)
            return
        _, d, x, s0 = self._drag
        t0, t1 = self.span()
        s = s0 - (pos.x() - x) / max(1, self.width()) * (t1 - t0) * (self.plan["rate"] if d == "b" else 1)
        an = self.a if d == "a" else self.b
        g = mix_core.grid_of(an)
        lo, hi = (0.0, an["dur"] + mix_core.GAP) if d == "a" else (-mix_core.GAP, an["dur"] - 1.0)
        s = min(max(lo, s), hi)
        if g and not free:
            s = min(max(lo, g.time(mix_core.snap(g, g.index(s)))), hi)
        if abs(s - self.plan["out_start" if d == "a" else "in_start"]) > 1e-4:
            self.moved.emit(d, s)

    def press_plan(self):
        """План на момент нажатия на край."""
        return self._drag[2] if self._drag and self._drag[0] == "edge" else None

    def edge_moved(self):
        """Начало перехода уехало — сдвинуть шкалу, чтобы картинка под мышью стояла на месте."""
        if self.press_plan() and self.plan:
            k, (t0, t1) = self.plan["out_start"] - self._drag[2]["out_start"], self._drag[3]
            self._frame, self._buf = (t0 - k, t1 - k), None
            self.update()

    def mouseReleaseEvent(self, _):
        self._drag = None
        if self._frame:
            self._frame = self._buf = None
            self.update()

    def wheelEvent(self, e):
        self.zoom = min(4.0, max(.3, self.zoom * (1.15 if e.angleDelta().y() > 0 else 1 / 1.15)))
        self._buf = None
        self.update()

    def resizeEvent(self, _):
        self._buf = None


class MixEditor(QDialog):
    def __init__(self, win, scope, ta, tb):
        super().__init__(win)
        yt = mix_ui._yt()
        from ya_fit import FitRow
        self.win, self.mix, self.scope, self.ta, self.tb = win, win.mix, scope, ta, tb
        self.a, self.b = self.mix.info(ta, True), self.mix.info(tb, True)
        self.setWindowTitle("Переход между треками")
        self.setObjectName("YaMixEditor")
        self.setStyleSheet("QDialog#YaMixEditor{background:#181818;}")
        self.resize(min(1060, win.width() - 40), min(660, win.height() - 40))
        self.setMinimumSize(720, 520)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 20, 24, 18)
        v.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(12)
        for t, an, col in ((ta, self.a, yt.YELLOW), (tb, self.b, BLUE)):
            box = QVBoxLayout()
            box.setSpacing(1)
            n = _Elide(yt.sanitize_title(t.get("title", "")) or "Без названия")
            n.setStyleSheet(f"font-size:17px;font-weight:800;color:{col};")
            i = _Elide("  ·  ".join(x for x in (t.get("artist") or "", f"{an['bpm']:.0f} BPM" if an["bpm"] else "темп не определён",
                                                an["camelot"]) if x))
            i.setObjectName("YaSub")
            box.addWidget(n)
            box.addWidget(i)
            head.addLayout(box, 1)
            if t is ta:
                ar = QLabel("→")
                ar.setObjectName("YaSub")
                ar.setStyleSheet("font-size:20px;")
                head.addWidget(ar)
        v.addLayout(head)

        self.presets, self.bars, self.params = {}, {}, {}
        top = QHBoxLayout()
        top.setSpacing(14)
        for k in ("auto",) + mix_core.PRESETS:
            self.presets[k] = self._chip(mix_core.PRESET_NAMES[k], lambda _=0, k=k: self._preset(k))
            self.presets[k].setToolTip(TIPS[k])
        top.addWidget(yt.seg_group(*self.presets.values()))
        self.b_off = self._chip("Без микса", lambda on: self._mode("off" if on else "custom" if self.spec else "auto"))
        self.b_off.setObjectName("YaChip")
        self.b_off.setFixedHeight(40)
        self.b_off.setToolTip("Не сводить эту пару: следующий трек начнётся сразу после конца этого")
        top.addWidget(self.b_off)
        top.addStretch(1)
        v.addLayout(top)

        self.view = WaveView()
        self.view.set_tracks(self.a, self.b)
        self.view.moved.connect(self._moved)
        self.view.curve.connect(self._curve)
        self.view.edge.connect(self._edge)
        self.view.setToolTip("Тяни волну или белые края перехода. С Ctrl — в любое место, без прилипания к битам")
        v.addWidget(self.view, 1)

        box = QWidget()                                        # узкое окно — кривые переносятся на вторую строку
        box.setObjectName("YaPageInner")
        mid = yt.FlowLayout(box, 14, 8)
        mid.setContentsMargins(0, 0, 0, 0)
        lb = self.l_bars = QLabel("Тактов")
        lb.setObjectName("YaSub")
        lb.setFixedSize(QFontMetrics(yt.ya_font(13)).horizontalAdvance("Тактов: 00,00") + 10, 44)     # место под дробную длину
        mid.addWidget(lb)
        for n in mix_core.BARS:
            self.bars[n] = self._chip(str(n), lambda _=0, n=n: self._bars(n))
        mid.addWidget(yt.seg_group(*self.bars.values()))
        for k, text in PARAMS:
            self.params[k] = self._chip(text, lambda _=0, k=k: self._param(k))
        mid.addWidget(yt.seg_group(*self.params.values()))
        v.addWidget(box)

        opt = QHBoxLayout()
        opt.setSpacing(12)
        self.sync = QCheckBox("Подогнать темп")
        self.sync.setToolTip("Второй трек на время перехода играет в темпе первого, высота звука не меняется")
        self.sync.clicked.connect(self._sync)
        self.after = QComboBox()
        self.after.addItem("Потом плавно вернуть родной темп за 16 тактов", "return")
        self.after.addItem("Потом оставить этот темп до конца трека", "hold")
        self.after.activated.connect(self._after)
        self.warn = QLabel("")
        self.warn.setWordWrap(True)
        self.warn.setStyleSheet("color:#ffb35c;")
        opt.addWidget(self.sync)
        opt.addWidget(self.after)
        opt.addWidget(self.warn, 1)
        v.addLayout(opt)

        def big(text, icon="", yellow=False, fn=None):
            b = QPushButton(("  " if icon else "") + text)
            if icon:
                b.setIcon(yt.ya_icon(icon, 18, "#000000" if yellow else "#ffffff"))
            if yellow:
                b.setObjectName("YaYellow")
            b.setMinimumHeight(40)
            b.setAutoDefault(False)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(fn)
            return b
        self.b_play = big("Прослушать", "play", False, self._listen)
        self.b_reset = big("Сбросить на Авто", "", False, lambda: self._mode("auto", True))
        self.b_save = big("Сохранить", "", True, self._save)
        self.b_cancel = big("Отмена", "", False, self.reject)
        bot = QHBoxLayout()
        bot.setSpacing(10)
        bot.addWidget(self.b_play)
        bot.addWidget(self.b_reset)
        bot.addStretch(1)
        bot.addWidget(self.b_cancel)
        bot.addWidget(self.b_save)
        v.addLayout(bot)

        old = self.mix.spec(scope, ta, tb) or {}
        self.mode = old.get("mode", "auto")
        self.spec = copy.deepcopy(old) if old.get("curves") else None
        self.touched = bool(self.spec and self.spec["curves"] != self._fresh(self.spec))
        self.view.param = "volume"
        self.tick = QTimer(self)
        self.tick.setInterval(33)
        self.tick.timeout.connect(self._tick)
        self.mix._ready.connect(self._analyzed)
        self._was_playing = False
        self.refresh()

    def _chip(self, text, fn):
        b = QPushButton(text)
        b.setCheckable(True)
        b.setAutoDefault(False)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(fn)
        return b

    # ── состояние ──
    def _fresh(self, s):
        p = mix_core.plan(self.a, self.b, dict(s, mode="custom", curves={}))
        return p["curves"] if p else {}

    def _plan(self):
        if self.mode == "off":
            return None
        return self.mix.plan(self.ta, self.tb, dict(self.spec, mode="custom") if self.mode == "custom" and self.spec else None)

    def _custom(self):
        """Любая правка превращает «Авто» в «Своё» — с того места, где стоит автоматический переход."""
        if self.spec is None or self.mode != "custom":
            p = self._plan() if self.mode != "off" else self.mix.plan(self.ta, self.tb)
            if self.mode == "off" and self.spec:
                p = None
            if p:
                self.spec, self.touched = mix_core.spec_from_plan(p), False
                if not p["bars"] and p["length"]:              # Fade 4 с без сетки: дальше — в тактах
                    self.spec["bars"] = 2
            elif self.spec is None:
                end = self.a.get("end") or self.a["dur"]
                self.spec = {"version": 1, "mode": "custom", "preset": "fade", "bars": 2, "out_start_sec": max(0.0, end - 4),
                             "in_start_sec": float(self.b.get("start", 0)), "handoff": .5, "tempo_sync": True,
                             "tempo_after": "return", "curves": {}}
        self.mode = "custom"

    def _recurve(self):
        if not self.touched:
            self.spec["curves"] = {}

    def _mode(self, k, wipe=False):
        if k == "custom":
            self._custom()
        else:
            self.mode = k
            if wipe:
                self.spec, self.touched = None, False
        self.refresh()

    def _preset(self, k):
        if k == "auto":
            return self._mode("auto", True)
        self._custom()
        s = self.spec
        s["preset"], self.touched, s["curves"] = k, False, {}
        s["handoff"] = 1.0 if k in ("drop", "cut") else .5
        if k in ("drop", "cut"):                               # дроп считает целыми тактами
            s.pop("beats", None)
        if k == "cut":
            s["bars"] = 0
        elif not s["bars"]:
            s["bars"] = 4
        if k == "drop":                                        # дроп B — на первую долю в конце перехода
            self._drop_align()
        self.refresh()

    def _drop_align(self):
        ga, gb = mix_core.grid_of(self.a), mix_core.grid_of(self.b)
        d = mix_core.best_drop(self.b, 1.0, 0.3)
        if d is None or not ga or not gb:
            return
        r, m = mix_core.tempo_ratio(ga.bpm, gb.bpm)
        k = m if self.spec.get("tempo_sync") and abs(r - 1) <= mix_core.SYNC_MANUAL else 1.0
        while self.spec["bars"] > 1 and gb.time(gb.index(d) - self.spec["bars"] * 4 * k) < 0:
            self.spec["bars"] //= 2
        self.spec["in_start_sec"] = max(0.0, gb.time(gb.index(d) - self.spec["bars"] * 4 * k))
        self.spec["out_start_sec"] = max(0.0, ga.downbeat(self.spec["out_start_sec"]))

    def _bars(self, n):
        self._custom()
        old, self.spec["bars"] = self.spec.pop("beats", self.spec["bars"] * 4) / 4, n
        if n == 0:
            self.spec["preset"], self.touched = "cut", False
        elif self.spec["preset"] == "cut":
            self.spec["preset"], self.touched = "fade", False
        if self.spec["preset"] == "drop" and old != n:
            ga = mix_core.grid_of(self.a)
            if ga:                                             # конец перехода остаётся на месте, меняется начало
                end = ga.index(self.spec["out_start_sec"]) + old * 4
                self.spec["out_start_sec"] = max(0.0, ga.time(end - n * 4))
            self._drop_align()
        self._recurve()
        self.refresh()

    def _param(self, k):
        self.view.param = k
        self.refresh()

    def _sync(self, on):
        self._custom()
        self.spec["tempo_sync"] = bool(on)
        self.refresh()

    def _after(self, _):
        self._custom()
        self.spec["tempo_after"] = self.after.currentData()
        self.refresh()

    def _moved(self, d, s):
        self._custom()
        self.spec["out_start_sec" if d == "a" else "in_start_sec"] = round(float(s), 4)
        self.refresh()

    def _edge(self, side, o, free):
        p = self.view.press_plan()
        if not p:
            return
        self._custom()
        if self.spec["preset"] == "cut":
            self.spec["preset"], self.spec["handoff"], self.touched = "fade", .5, False
        self.spec.update(mix_core.move_edge(self.a, self.b, p, side, o, free))
        self._recurve()
        self.refresh()
        self.view.edge_moved()

    def _curve(self):
        cur = copy.deepcopy(self.view.curves)
        self._custom()
        self.spec["curves"], self.touched = cur, True
        self.view.curves = self.spec["curves"]
        self._marks()
        self._stop()

    def _marks(self):
        p = self.view.plan
        self.b_off.setChecked(self.mode == "off")
        for k, b in self.presets.items():
            b.setChecked(k == ("auto" if self.mode == "auto" else self.spec["preset"] if self.mode == "custom" else ""))
        for n, b in self.bars.items():
            b.setChecked(bool(p) and (abs(p["beats"] - n * 4) < .01 if p.get("free") else n == p["bars"])
                         and (p["length"] > 0) == (n > 0))
        odd = bool(p) and p.get("free") and not any(b.isChecked() for b in self.bars.values())
        self.l_bars.setText("Тактов: " + f"{round(p['beats'] / 4, 2):g}".replace(".", ",") if odd else "Тактов")
        for k, b in self.params.items():
            b.setChecked(k == self.view.param)

    def refresh(self):
        self._stop()
        p = self._plan()
        self.view.show_plan(p, copy.deepcopy(p["curves"]) if p else {})
        if self.mode == "custom" and p and not self.spec.get("curves"):
            self.spec["curves"] = copy.deepcopy(p["curves"])
        self._marks()
        off = self.mode == "off"
        for w in (*self.params.values(), *self.bars.values(), *self.presets.values(), self.sync, self.after):
            w.setEnabled(not off)
        self.b_play.setEnabled(bool(p))
        s = self.spec if self.mode == "custom" and self.spec else {}
        self.sync.setChecked(bool(s.get("tempo_sync", p["sync"] if p else True)))
        self.after.setCurrentIndex(1 if (s.get("tempo_after") or "return") == "hold" else 0)
        self.after.setVisible(self.sync.isChecked())
        w = list(p["warnings"]) if p else []
        if self.mode == "auto" and not p:
            w = ["Трек слишком короткий — следующий начнётся сразу после него"]
        if self.a.get("none") or self.b.get("none"):
            w = ["Треки ещё анализируются — биты появятся через несколько секунд"] if self.mix.an.pending() else \
                ["Трек не удалось разобрать — переход без битов"]
        self.warn.setText("\n".join(w))

    def _analyzed(self, _):
        if self.a.get("none") or self.b.get("none"):
            QTimer.singleShot(0, self._reload)

    def _reload(self):
        self.a, self.b = self.mix.info(self.ta), self.mix.info(self.tb)
        self.view.set_tracks(self.a, self.b)
        self.refresh()

    # ── прослушивание: 4 такта до и 4 после ──
    def _listen(self):
        if self.tick.isActive():
            return self._stop()
        p = self.view.plan
        if not p:
            return
        if self.mode == "custom":
            p = dict(p, curves=self.view.curves)
        bar = self.view.bar()
        if not self.mix.preview_start(self.ta, self.tb, p, 4 * bar, 4 * bar):
            self.warn.setText("Не удалось включить прослушивание")
            return
        self.b_play.setText("  Стоп")
        self.b_play.setIcon(mix_ui._yt().ya_icon("pause", 18, "#ffffff"))
        self.tick.start()

    def _tick(self):
        t = self.mix.preview_pos()
        if t is None:
            return self._stop()
        self.view.head = t
        self.view.update()

    def _stop(self):
        if self.tick.isActive():
            self.tick.stop()
            self.mix.preview_stop()
            self.view.head = None
            self.b_play.setText("  Прослушать")
            self.b_play.setIcon(mix_ui._yt().ya_icon("play", 18, "#ffffff"))
            self.view.update()

    def _save(self):
        if self.mode == "auto":
            self.mix.set_spec(self.scope, self.ta, self.tb, None)
        elif self.mode == "off":
            self.mix.set_spec(self.scope, self.ta, self.tb, dict(self.spec or {}, mode="off"))
        else:
            s = dict(self.spec, mode="custom")
            p = self.view.plan
            if p:
                s.update({k: v for k, v in mix_core.spec_from_plan(p).items() if k in ("bars", "beats", "out_start_sec", "in_start_sec")})
            self.mix.set_spec(self.scope, self.ta, self.tb, s)
        self.accept()

    def done(self, r):
        self._stop()
        try:
            self.mix._ready.disconnect(self._analyzed)
        except TypeError:
            pass
        super().done(r)


TIPS = {"auto": "Переход подбирается сам: темп, тональность и дроп",
        "fade": "Первый трек плавно затихает, второй плавно вступает",
        "blend": "Долго звучат оба, бас меняется местами на середине",
        "rise": "Первый уходит вверх, второй раскрывается фильтром",
        "drop": "Короткая яма — и второй трек вступает со своего дропа",
        "cut": "Мгновенное переключение на первой доле"}


class _Elide(QLabel):
    """Подпись, которая укорачивается многоточием, а не режется краем."""

    def __init__(self, text):
        super().__init__()
        self._full = text
        self.setToolTip(text)
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setText(text)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.setText(QFontMetrics(self.font()).elidedText(self._full, Qt.TextElideMode.ElideRight, self.width()))


def open_for(win, scope, a, b):
    d = MixEditor(win, scope, a, b)
    d.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    d.open()
    return d
