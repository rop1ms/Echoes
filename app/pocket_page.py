# pocket_page.py
"""
Раздел «Плеер»: маленький плеер (телефон с ECHOES Lite) и его карта памяти — как iPod в iTunes.

Слева нарисованный телефон: на экране обложки того, что поедет, корпус залит цветом настолько, насколько занята карта;
на него можно бросать плитки. Справа — что переносить, что уже на карте, что изменится, дневник прогулок и гравировка.
Вся работа с картой — card_sync / card_mix / card_back / card_engrave, здесь только экран.
"""
from __future__ import annotations

import datetime
import os
import shutil
import threading
import time
from pathlib import Path

from PyQt6.QtCore import (QAbstractListModel, QEvent, QMimeData, QModelIndex, QPointF, QRect, QRectF, QSize, Qt, QTimer,
                          QVariantAnimation, pyqtSignal)
from PyQt6.QtGui import QColor, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLineEdit, QListView,
                             QScrollArea, QSizePolicy, QStackedWidget, QStyle, QStyledItemDelegate, QToolTip,
                             QVBoxLayout, QWidget)

import card_back
import card_engrave
import card_sync as cs
import flac_badge
import ph_style as ph
import ph_widgets as pw

ROLE = Qt.ItemDataRole.UserRole
MIME = "application/x-echoes-pocket"
SEL = ("pl", "al", "ar", "tr")
KINDS = (("pl", "Плейлисты"), ("al", "Альбомы"), ("ar", "Артисты"), ("tr", "Треки"))
TABS = (("music", "Музыка"), ("card", "На карте"), ("diff", "Изменения"), ("diary", "Дневник"),
        ("grave", "Гравировка"), ("more", "Ещё"))


def enabled(win) -> bool:
    """Есть ли у человека маленький плеер. Кто уже переносил музыку на карту — у того есть."""
    s = win.settings
    if "pocket_on" not in s:
        s["pocket_on"] = bool(s.get("card_sync"))
    return bool(s["pocket_on"])


def T(s: str, *a) -> str:
    """Строка интерфейса на выбранном языке."""
    try:
        import i18n
        s = i18n.tr(s)
    except Exception:                                                 # noqa: BLE001
        pass
    return s.format(*a) if a else s


def _tracks(n: int) -> str:
    return T(cs.tracks_word(n))


def _cover(path, px, r, view, seed=""):
    from yamusic_theme import cover_pixmap
    return cover_pixmap(str(path or ""), px, r, seed=seed, lazy=view)


def _hms(sec: int) -> str:
    m = max(1, round(sec / 60))
    return T("{0} ч {1} мин", m // 60, f"{m % 60:02d}") if m >= 60 else T("{0} мин", m)


# ── список ─────────────────────────────────────────────────────────────────

class Model(QAbstractListModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.items: list[dict] = []

    def rowCount(self, _p=QModelIndex()):
        return len(self.items)

    def data(self, i, role=Qt.ItemDataRole.DisplayRole):
        if not i.isValid() or i.row() >= len(self.items):
            return None
        it = self.items[i.row()]
        if role == ROLE:
            return it
        return it.get("t") if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole) else None

    def flags(self, i):
        f = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        return f | Qt.ItemFlag.ItemIsDragEnabled if i.isValid() and "k" in self.items[i.row()] else f

    def mimeTypes(self):
        return [MIME]

    def mimeData(self, idx):
        m = QMimeData()
        m.setData(MIME, "\n".join(self.items[i.row()]["k"] for i in idx if "k" in self.items[i.row()]).encode("utf-8"))
        return m

    def put(self, items):
        self.beginResetModel()
        self.items = items
        self.endResetModel()

    def touch(self):
        if self.items:
            self.dataChanged.emit(self.index(0), self.index(len(self.items) - 1))


def _tick(p: QPainter, r: QRectF, on: bool, soft=False):
    """Кружок выбора: белый с галочкой или пустой."""
    p.setPen(QPen(QColor(255, 255, 255, 40 if on else 150), 1.4))
    p.setBrush(QColor(255, 255, 255, 120 if soft else 245) if on else QColor(0, 0, 0, 110))
    p.drawEllipse(r)
    if on:
        p.setPen(QPen(QColor(8, 8, 8), max(1.8, r.width() / 11), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        a = r.width()
        p.drawPolyline([QPointF(r.x() + a * .29, r.y() + a * .52), QPointF(r.x() + a * .44, r.y() + a * .67),
                        QPointF(r.x() + a * .72, r.y() + a * .36)])


class Tiles(QStyledItemDelegate):
    S = 132

    def sizeHint(self, _o, _i):
        return QSize(self.S, self.S + 44)

    def paint(self, p, o, i):
        it = i.data(ROLE)
        r, s = QRect(o.rect), self.S
        x, y = r.x() + (r.width() - s) // 2, r.y() + 2
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        all_ = self.parent().all_mode
        on = it["on"] or all_
        p.setOpacity(1 if on or o.state & QStyle.StateFlag.State_MouseOver else .62)
        p.drawPixmap(QRect(x, y, s, s), _cover(it["c"], s, 12, o.widget.viewport(), it["t"]))
        if on:
            p.setPen(QPen(QColor(255, 255, 255, 90 if all_ else 225), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(x + 1, y + 1, s - 2, s - 2), 11, 11)
        _tick(p, QRectF(x + s - 31, y + 8, 23, 23), on, all_)
        f = ph.font(ph.TEXT_SM, 600)
        p.setFont(f)
        p.setPen(ph.qcolor(ph.TEXT_PRIMARY))
        p.drawText(QRect(x, y + s + 6, s, 18), Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(f).elidedText(it["t"], Qt.TextElideMode.ElideRight, s))
        f = ph.font(ph.TEXT_XS, 450)
        p.setFont(f)
        p.setPen(ph.qcolor(ph.TEXT_TERTIARY))
        p.drawText(QRect(x, y + s + 23, s, 16), Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(f).elidedText(it["s"], Qt.TextElideMode.ElideRight, s))
        p.restore()


class Rows(QStyledItemDelegate):
    """Строка трека или заголовок раздела («h»)."""

    def sizeHint(self, _o, i):
        return QSize(100, 38 if "h" in (i.data(ROLE) or {}) else 50)

    def paint(self, p, o, i):
        it, r = i.data(ROLE), QRect(o.rect)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if "h" in it:
            p.setFont(ph.font(ph.TEXT_SM, 650))
            p.setPen(ph.qcolor(ph.TEXT_PRIMARY))
            p.drawText(r.adjusted(4, 10, -4, 0), Qt.AlignmentFlag.AlignVCenter, it["h"])
            w = p.fontMetrics().horizontalAdvance(it["h"])
            p.setFont(ph.font(ph.TEXT_XS, 450))
            p.setPen(ph.qcolor(ph.TEXT_TERTIARY))
            p.drawText(r.adjusted(14 + w, 11, -4, 0), Qt.AlignmentFlag.AlignVCenter, it.get("s", ""))
            p.restore()
            return
        if o.state & QStyle.StateFlag.State_MouseOver:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 14))
            p.drawRoundedRect(QRectF(r).adjusted(0, 1, -6, -1), 10, 10)
        if it.get("dim"):
            p.setOpacity(.5)
        x = r.x() + 8
        if "on" in it:
            _tick(p, QRectF(x, r.center().y() - 9, 19, 19), it["on"] or self.parent().all_mode, self.parent().all_mode)
            x += 32
        p.drawPixmap(QRect(x, r.y() + 6, 38, 38), _cover(it.get("c"), 38, 6, o.widget.viewport(), it["t"]))
        x += 50
        right = r.right() - 16
        flac = it.get("tag") == "FLAC"
        if flac:
            right -= 40                                               # метка у названия, размеры остаются столбиком
        for text, col in ((None if flac else it.get("tag"), it.get("col") or ph.TEXT_SECONDARY), (it.get("size"), ph.TEXT_TERTIARY)):
            if text:
                p.setFont(ph.font(ph.TEXT_XS, 500))
                p.setPen(ph.qcolor(col))
                w = p.fontMetrics().horizontalAdvance(text) + 2
                p.drawText(QRect(right - w, r.y(), w, r.height()), Qt.AlignmentFlag.AlignVCenter, text)
                right -= w + 18
        w = max(20, right - x)
        for text, f, col, dy in ((it["t"], ph.font(ph.TEXT_SM, 600), ph.TEXT_PRIMARY, 7),
                                 (it.get("s", ""), ph.font(ph.TEXT_XS, 450), ph.TEXT_TERTIARY, 25)):
            p.setFont(f)
            p.setPen(ph.qcolor(col))
            flac_badge.title(p, QRect(x, r.y() + dy, w, 18), text, flac and dy == 7)
        p.restore()


class Walks(QStyledItemDelegate):
    """Прогулка в дневнике: лента, где ширина трека — сколько он звучал; пропуски — тонкие засечки."""
    H = 58

    def sizeHint(self, _o, _i):
        return QSize(100, 134)

    @staticmethod
    def blocks(walk, r: QRect):
        """[(прослушивание, x, ширина)]"""
        skips = [card_back.skipped(e) for e in walk]
        room = r.width() - 3 * (len(walk) - 1) - 4 * sum(skips)
        total = max(1, sum(e["sec"] for e, s in zip(walk, skips) if not s))
        x, out = float(r.x()), []
        for e, s in zip(walk, skips):
            w = 4.0 if s else max(4.0, room * e["sec"] / total)
            out.append((e, x, w, s))
            x += w + 3
        k = r.width() / max(1.0, x - 3 - r.x())
        return [(e, r.x() + (a - r.x()) * k, w * k, s) for e, a, w, s in out] if k < 1 else out

    @staticmethod
    def strip(rect) -> QRect:
        return QRect(rect.x() + 4, rect.y() + 58, rect.width() - 14, Walks.H)

    def paint(self, p, o, i):
        it, r = i.data(ROLE), QRect(o.rect)
        walk, s = it["walk"], it["sum"]
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(ph.font(ph.TEXT_MD, 650))
        p.setPen(ph.qcolor(ph.TEXT_PRIMARY))
        p.drawText(r.adjusted(4, 12, 0, 0), Qt.AlignmentFlag.AlignTop, it["t"])
        f = ph.font(ph.TEXT_XS, 450)
        p.setFont(f)
        p.setPen(ph.qcolor(ph.TEXT_SECONDARY))
        p.drawText(r.adjusted(4, 34, -10, 0), Qt.AlignmentFlag.AlignTop,
                   QFontMetrics(f).elidedText(it["s"], Qt.TextElideMode.ElideRight, r.width() - 16))
        top = s["top"].get("path") or s["top"]["f"]
        q = self.strip(r)
        for e, x, w, skip in self.blocks(walk, q):
            b = QRectF(x, q.y(), w, q.height())
            if skip:
                p.fillRect(QRectF(x, q.y() + q.height() * .62, w, q.height() * .38), QColor(255, 255, 255, 70))
                continue
            cl = QPainterPath()
            cl.addRoundedRect(b, min(8, w / 2), min(8, w / 2))
            p.save()
            p.setClipPath(cl)
            pm = _cover(it["covers"].get(e.get("path")), q.height(), 0, o.widget.viewport(), e["t"])
            c = _tone(it["covers"].get(e.get("path")), e["t"])
            p.fillRect(b, c.darker(150))
            main = (e.get("path") or e["f"]) == top
            p.setOpacity(1 if main else .8)
            p.drawPixmap(QRectF(x, q.y(), q.height(), q.height()), pm, QRectF(pm.rect()))
            p.setOpacity(1)
            if w > q.height() + 46:
                f = ph.font(ph.TEXT_XS, 600)
                p.setFont(f)
                p.setPen(QColor(255, 255, 255, 235))
                ww = int(w - q.height() - 14)
                p.drawText(QRectF(x + q.height() + 8, q.y() + 10, ww, 18), Qt.AlignmentFlag.AlignVCenter,
                           QFontMetrics(f).elidedText(e["t"], Qt.TextElideMode.ElideRight, ww))
                p.setPen(QColor(255, 255, 255, 170))
                p.drawText(QRectF(x + q.height() + 8, q.y() + 28, ww, 18), Qt.AlignmentFlag.AlignVCenter,
                           QFontMetrics(f).elidedText(e["a"], Qt.TextElideMode.ElideRight, ww))
            p.restore()
            if main:
                p.setPen(QPen(QColor(255, 255, 255, 235), 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(b.adjusted(1, 1, -1, -1), min(7, w / 2), min(7, w / 2))
        p.restore()

    def helpEvent(self, ev, view, o, i):
        if ev.type() == QEvent.Type.ToolTip and i.isValid():
            for e, x, w, skip in self.blocks(i.data(ROLE)["walk"], self.strip(o.rect)):
                if x - 2 <= ev.pos().x() <= x + w + 2:
                    at = datetime.datetime.fromtimestamp(e["at"]).strftime("%H:%M")
                    QToolTip.showText(ev.globalPos(), f"{at} · {e['a']} — {e['t']}\n" + (
                        T("пропуск на {0}-й секунде", e["sec"]) if skip else T("звучал {0}", _hms(e["sec"]))), view)
                    return True
        QToolTip.hideText()
        return False


_TONES: dict = {}


def _tone(path, seed="") -> QColor:
    """Главный цвет обложки."""
    k = str(path or "") or "·" + str(seed)
    if k not in _TONES:
        im = QImage(str(path)) if path else QImage()
        if im.isNull():
            _TONES[k] = QColor.fromHsv(sum(map(ord, str(seed))) * 37 % 360, 90, 130)
        else:
            c = im.scaled(24, 24, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            px = [c.pixelColor(x, y) for x in range(0, 24, 3) for y in range(0, 24, 3)]
            v = max(px, key=lambda q: q.hsvSaturationF() * q.valueF())
            _TONES[k] = QColor.fromHsvF(max(0, v.hsvHueF()), min(.7, v.hsvSaturationF()), min(.85, max(.45, v.valueF())))
    return _TONES[k]


# ── телефон ────────────────────────────────────────────────────────────────

class Phone(QWidget):
    """Нарисованный плеер. На экране — обложки выбранного, корпус залит настолько, насколько занята карта."""
    dropped = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setMinimumSize(120, 120)
        self.covers: list[str] = []
        self.level = self._lv = 0.0
        self.text, self.style_, self.hint = "", "line", ""
        self.sync = -1.0
        self.preview: dict | None = None
        self.alive = False
        self._hot = False
        self._fly = None                                              # (картинка, откуда, доля)
        self._wall = None
        self._a = QVariantAnimation(self)
        self._a.setEasingCurve(ph.ease_out())
        self._a.valueChanged.connect(self._step)
        self._f = QVariantAnimation(self)
        self._f.setStartValue(0.0)
        self._f.setEndValue(1.0)
        self._f.setEasingCurve(ph.ease_in_out())
        self._f.valueChanged.connect(self._fly_step)
        self._f.finished.connect(self._fly_end)

    def show_state(self, covers, level, alive):
        covers = covers[:12]
        if covers != self.covers:
            self.covers, self._wall = covers, None
        self.alive = alive
        if abs(level - self.level) > 1e-4:
            self.level = level
            self._a.stop()
            self._a.setStartValue(self._lv)
            self._a.setEndValue(float(level))
            self._a.setDuration(ph.duration(700))
            self._a.start()
        self.update()

    def _step(self, v):
        self._lv = float(v)
        self.update()

    def _fly_step(self, v):
        if self._fly:
            self._fly[2] = float(v)
            self.update()

    def _fly_end(self):
        self._fly = None
        self.update()

    def set_sync(self, f):
        self.sync = f
        self.update()

    def body(self) -> QRectF:
        h = min(self.height() - 8, (self.width() - 8) * 1.86)
        w = h / 1.86
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def screen(self, b=None) -> QRectF:
        b = b or self.body()
        w = b.width() * .84
        return QRectF(b.x() + (b.width() - w) / 2, b.y() + b.height() * .115, w, w * 4 / 3)

    def _collage(self, s: QRectF) -> QPixmap:
        dpr = self.devicePixelRatioF()
        size = QSize(round(s.width() * dpr), round(s.height() * dpr))
        if self._wall is None or self._wall[0] != size:
            pm = QPixmap(size)
            pm.fill(QColor("#0a0a0a"))
            n = len(self.covers)
            cols = 1 if n == 1 else 2 if n <= 4 else 3
            cell = size.width() / cols
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            top = (size.height() - cell * -(-n // cols)) / 2 if n else 0
            for i, c in enumerate(self.covers):
                im = QImage(c)
                if not im.isNull():
                    q = min(im.width(), im.height())
                    im = im.copy((im.width() - q) // 2, (im.height() - q) // 2, q, q).scaled(
                        round(cell) + 1, round(cell) + 1, Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)
                    p.drawImage(QPointF(i % cols * cell, max(0, top) + i // cols * cell), im)
            p.end()
            pm.setDevicePixelRatio(dpr)
            self._wall = (size, pm)
        return self._wall[1]

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        b = self.body()
        if self._hot:
            b.adjust(-3, -4, 3, 4)
        k, s = b.width() / 200, self.screen(b)
        shape = QPainterPath()
        shape.addRoundedRect(b, 26 * k, 26 * k)
        g = QLinearGradient(b.topLeft(), b.bottomRight())
        for at, c in ((0, "#3a3c41"), (.45, "#1c1d20"), (1, "#101113")):
            g.setColorAt(at, QColor(c))
        p.fillPath(shape, g)
        p.save()                                                      # место на карте — уровень в корпусе
        p.setClipPath(shape)
        if self._lv > 0:
            tone = _tone(self.covers[0], "") if self.covers else QColor("#7d8590")
            y = b.bottom() - b.height() * min(1.0, self._lv)
            fill = QLinearGradient(0, y, 0, b.bottom())
            fill.setColorAt(0, tone.lighter(118))
            fill.setColorAt(1, tone.darker(150))
            p.fillRect(QRectF(b.x(), y, b.width(), b.bottom() - y), fill)
            p.fillRect(QRectF(b.x(), y, b.width(), 1.4), QColor(255, 255, 255, 120))
        p.restore()
        p.setPen(QPen(QColor(255, 255, 255, 235 if self._hot else 60), 2 if self._hot else 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(shape)
        p.setPen(Qt.PenStyle.NoPen)                                   # динамик и кнопка
        p.setBrush(QColor(0, 0, 0, 150))
        p.drawRoundedRect(QRectF(b.center().x() - 20 * k, b.y() + 19 * k, 40 * k, 4 * k), 2 * k, 2 * k)
        p.setPen(QPen(QColor(255, 255, 255, 70), 1.2))
        p.setBrush(QColor(0, 0, 0, 90))
        low = QRectF(b.x(), s.bottom(), b.width(), b.bottom() - s.bottom())
        p.drawRoundedRect(QRectF(low.center().x() - 24 * k, low.bottom() - 30 * k, 48 * k, 15 * k), 6 * k, 6 * k)
        if self.text:                                                 # гравировка на корпусе
            f = card_engrave.font(self.style_, max(7, round(12 * k)))
            p.setFont(f)
            r = QRectF(low.x() + 14 * k, low.y() + 3 * k, low.width() - 28 * k, low.height() - 36 * k)
            t = QFontMetrics(f).elidedText(self.text.replace("\n", " "), Qt.TextElideMode.ElideRight, int(r.width()))
            p.setPen(QColor(0, 0, 0, 170))
            p.drawText(r.translated(0, 1), Qt.AlignmentFlag.AlignCenter, t)
            p.setPen(QColor(255, 255, 255, 205))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, t)
        clip = QPainterPath()
        clip.addRoundedRect(s, 5 * k, 5 * k)
        p.fillPath(clip, QColor("#060606"))
        p.setClipPath(clip)
        if self.preview is not None:
            card_engrave.paint_lock(p, s, self.preview)
        else:
            if self.covers:
                p.setOpacity(1 if self.alive else .35)
                p.drawPixmap(s.topLeft(), self._collage(s))
                p.setOpacity(1)
            text = f"{round(self.sync * 100)}%" if self.sync >= 0 else self.hint
            if text:
                p.fillRect(s, QColor(0, 0, 0, 150 if self.covers else 0))
                big = self.sync >= 0
                p.setFont(ph.font(28 * k if big else 12.5 * k, 700 if big else 550))
                p.setPen(QColor(255, 255, 255, 240))
                p.drawText(s.adjusted(10 * k, 0, -10 * k, 0),
                           Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, text)
            if self.sync >= 0:
                p.fillRect(QRectF(s.x(), s.bottom() - 4 * k, s.width() * self.sync, 4 * k), QColor(255, 255, 255, 235))
        p.setClipping(False)
        if self._fly:                                                 # брошенная обложка влетает в экран
            pm, a, t = self._fly
            c = QPointF(a.x() + (s.center().x() - a.x()) * t, a.y() + (s.center().y() - a.y()) * t)
            w = 110 * (1 - t) + 14 * k * t
            p.setOpacity(1 - max(0, t - .75) * 4)
            p.drawPixmap(QRectF(c.x() - w / 2, c.y() - w / 2, w, w), pm, QRectF(pm.rect()))
        p.end()

    def fly(self, cover: str, start: QPointF | None = None, seed=""):
        if ph.motion_reduced():
            return
        self._fly = [_cover(cover, 110, 12, self, seed), start or QPointF(self.width() + 30.0, self.height() / 2), 0.0]
        self._f.stop()
        self._f.setDuration(ph.duration(380))
        self._f.start()

    def dragEnterEvent(self, e):
        if e.mimeData().hasFormat(MIME):
            self._hot = True
            self.update()
            e.acceptProposedAction()

    def dragLeaveEvent(self, _e):
        self._hot = False
        self.update()

    def dropEvent(self, e):
        self._hot = False
        self._at = e.position()
        e.acceptProposedAction()
        self.dropped.emit(bytes(e.mimeData().data(MIME)).decode("utf-8").split("\n"))
        self.update()


class Bar(QWidget):
    """Место на карте: музыка · добавится · другое · свободно."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(8)
        self.parts = []

    def set_parts(self, parts):
        self.parts = parts
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        c = QPainterPath()
        c.addRoundedRect(r, 4, 4)
        p.setClipPath(c)
        p.fillRect(r, QColor(255, 255, 255, 24))
        x, tot = 0.0, sum(max(0, v) for v, _c in self.parts) or 1
        for v, col in self.parts:
            w = r.width() * max(0, v) / tot
            if col and w:
                p.fillRect(QRectF(x, 0, w + .5, r.height()), col)
            x += w
        p.end()


# ── страница ───────────────────────────────────────────────────────────────

class Look:
    """Что показала сверка карты: план, правки с телефона, размеры."""
    plan = back = None
    tracks: list = ()
    sizes: dict = {}
    mixes = 0
    mix_bytes = 0


class PocketPage(QWidget):
    CHECKS = (("tags", True, "Записывать теги и обложку в сами файлы", "для других плееров телефона"),
              ("prune", False, "Убирать с карты то, что снято с выбора", "только то, что положил ECHOES"),
              ("mixes", True, "Переходы «Микса»", "сводит ПК, играет ECHOES Lite 3.3 и новее"),
              ("lyrics", True, "Тексты песен с таймингами", ""),
              ("lyrics_net", True, "Искать недостающие тексты в интернете", "один раз на трек"),
              ("down", True, "Делать FLAC и WAV легче", "24 бит / 96 кГц → 16 бит 44,1 кГц, телефону так лучше"),
              ("declip", False, "Восстанавливать срезанные пики", "деклиппер, медленно; только для новых файлов"),
              ("tone", True, "Разбирать тембр для «Выравнивать тембр»", "первый раз долго"))

    def __init__(self, shell=None, win=None, parent=None):
        super().__init__(parent)
        self.shell, self.win = shell, win if win is not None else shell.win
        self.setObjectName("YaPage")
        self._built = False
        self._cancel = threading.Event()
        self._busy = False
        self._gen = 0
        self.look: Look | None = None
        self.plan = None
        self.drives: list[dict] = []
        self.tab = self._kind = "pl"
        self.destroyed.connect(self._cancel.set)

    # ── вид ──
    def build(self):
        if self._built:
            return
        self._built = True
        self._bridge = getattr(getattr(self.win, "_ui_bridge", None), "call", None)
        if self._bridge is None:
            self._own = cs._Bridge(self)
            self._own.call.connect(lambda fn: fn())
            self._bridge = self._own.call
        import ph_kit
        if not ph_kit.on():                                           # классический вид: его поля кнопок режут подписи вкладок
            self.setStyleSheet("#PhSegments{background:rgba(255,255,255,0.05);border:none;border-radius:10px;}"
                               "QPushButton#PhSegment{padding:0 10px;margin:0;border:none;border-radius:8px;"
                               "background:transparent;}"
                               "QPushButton#PhSegment:checked{background:rgba(255,255,255,0.14);}"
                               "QLineEdit#PhSearch,PhSearch{padding-left:34px;}")
        root = QHBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 8)
        root.setSpacing(26)
        side = QWidget()
        side.setFixedWidth(232)
        v = QVBoxLayout(side)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        self.phone = Phone()
        self.phone.dropped.connect(self._dropped)
        v.addWidget(self.phone, 1)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.drive_box = QComboBox()
        self.drive_box.setMinimumWidth(80)
        self.drive_box.currentIndexChanged.connect(self._drive_changed)
        row.addWidget(self.drive_box, 1)
        self.b_folder = pw.icon_button("folder-open", "ghost", "sm", tip="Другая папка…")
        self.b_folder.clicked.connect(self._pick_folder)
        row.addWidget(self.b_folder)
        self.ej = pw.icon_button("log-out", "ghost", "sm", tip="Извлечь карту")
        self.ej.clicked.connect(self._eject)
        row.addWidget(self.ej)
        v.addLayout(row)
        self.bar = Bar()
        v.addWidget(self.bar)
        self.space = pw.label("", "PhMuted")
        self.space.setWordWrap(True)
        v.addWidget(self.space)
        self.go = pw.text_button("Синхронизировать", "primary", "refresh-cw")
        self.go.setMinimumHeight(40)
        self.go.clicked.connect(self.start)
        v.addWidget(self.go)
        self.stop = pw.text_button("Остановить", "secondary")
        self.stop.setMinimumHeight(40)
        self.stop.clicked.connect(self._cancel.set)
        self.stop.hide()
        v.addWidget(self.stop)
        self.status = pw.label("", "PhMuted")
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(ph.px(44))
        self.status.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        v.addWidget(self.status)
        root.addWidget(side)

        r = QVBoxLayout()
        r.setSpacing(10)
        self.tabs = pw.PhSegments(list(TABS), compact=True)
        self.tabs.changed.connect(lambda k: self.set_tab(self._kind if k == "music" else k))
        r.addWidget(self.tabs)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.b_all = pw.chip("Вся музыка")
        self.b_all.setToolTip("Перенести всю коллекцию и всё, что есть в плейлистах")
        self.b_all.clicked.connect(lambda on: self._set_all(on))
        top.addWidget(self.b_all)
        self.kinds = pw.PhSegments(list(KINDS), compact=True, stretch=False)
        self.kinds.changed.connect(self.set_tab)
        top.addWidget(self.kinds)
        self.note = pw.label("", "PhMuted")
        self.note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top.addWidget(self.note, 1)
        self.act = pw.text_button("", "small")
        self.act.clicked.connect(self._act)
        top.addWidget(self.act)
        self.sort = pw.text_button("Сортировка", "small")
        self.sort.setToolTip("Тот же порядок, что в коллекции: меняется сразу и там, и здесь")
        self.sort.clicked.connect(self._sort_menu)
        top.addWidget(self.sort)
        self.find = pw.PhSearch("Поиск")
        self.find.setMinimumWidth(110)
        self.find.setMaximumWidth(200)
        self.find.textChanged.connect(lambda _t: self._fill())
        top.addWidget(self.find)
        r.addLayout(top)
        self.stack = QStackedWidget()
        self.model = Model(self)
        self.tiles, self.rows, self.walks = (self._view(d, m) for d, m in (
            (Tiles(self), True), (Rows(self), False), (Walks(self), False)))
        for w in (self.tiles, self.rows, self.walks):
            self.stack.addWidget(w)
        self.empty = pw.label("", "PhSub")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stack.addWidget(self.empty)
        self.more = self._build_more()
        self.stack.addWidget(self.more)
        self.grave = self._build_grave()
        self.stack.addWidget(self.grave)
        r.addWidget(self.stack, 1)
        root.addLayout(r, 1)

        self._replan = QTimer(self)
        self._replan.setSingleShot(True)
        self._replan.setInterval(200)
        self._replan.timeout.connect(self._make_plan)
        self._watch = QTimer(self)                                    # вставили / вынули карту — заметить самим
        self._watch.setInterval(2000)
        self._watch.timeout.connect(self._poll_drives)
        g = self.cfg().get("engrave") or {}
        self.phone.text, self.phone.style_ = str(g.get("text") or ""), g.get("style") or "line"
        self.set_tab(self.tab)
        self.refresh_drives()

    def _view(self, delegate, tiles) -> QListView:
        w = QListView()
        w.setFrameShape(QListView.Shape.NoFrame)
        w.setStyleSheet("QListView{background:transparent;border:none;outline:0;}")
        w.setModel(self.model)
        w.setItemDelegate(delegate)
        w.setMouseTracking(True)
        w.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        w.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        w.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        w.setDragEnabled(True)
        w.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if tiles:
            w.setViewMode(QListView.ViewMode.IconMode)
            w.setMovement(QListView.Movement.Static)
            w.setDragEnabled(True)
            w.setResizeMode(QListView.ResizeMode.Adjust)
            w.setGridSize(QSize(Tiles.S + 18, Tiles.S + 58))
            w.setUniformItemSizes(True)
        w.clicked.connect(self._clicked)
        return w

    def _build_more(self):
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(4, 4, 8, 4)
        v.setSpacing(4)
        self.checks = {}
        for k, default, text, sub in self.CHECKS:
            c = QCheckBox(T(text) + (f"  ·  {T(sub)}" if sub else ""))
            c.setChecked(bool(self.cfg().get(k, default)))
            c.toggled.connect(lambda on, k=k: self._opt(k, on))
            c.setMinimumHeight(ph.px(30))
            v.addWidget(c)
            self.checks[k] = c
        self.checks["lyrics_net"].setEnabled(self.checks["lyrics"].isChecked())
        v.addSpacing(8)
        h = QHBoxLayout()
        self.nolyr = pw.text_button("Без текста…", "small")
        self.nolyr.setToolTip("Треки без текста с таймингами — найти текст вручную")
        self.nolyr.clicked.connect(self._open_no_lyrics)
        h.addWidget(self.nolyr)
        self.apk = pw.text_button("ECHOES Lite на телефон…", "small")
        self.apk.clicked.connect(lambda: __import__("lite_install").open_dialog(self.win))
        h.addWidget(self.apk)
        self.b_back = pw.text_button("Вернуть убранные", "small")
        self.b_back.setToolTip("Треки, которые вы сами убрали с карты, снова будут переноситься")
        self.b_back.clicked.connect(self._unskip)
        h.addWidget(self.b_back)
        h.addStretch(1)
        v.addLayout(h)
        v.addStretch(1)
        a = QScrollArea()
        a.setWidgetResizable(True)
        a.setFrameShape(QScrollArea.Shape.NoFrame)
        a.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        box.setObjectName("YaPage")
        a.setWidget(box)
        return a

    def _build_grave(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(4, 6, 4, 4)
        v.setSpacing(12)
        t = pw.label("Картинка встанет на весь экран ожидания телефона, надпись — под часами. Нужен ECHOES Lite 3.4: "
                     "выключить надпись или сменить картинку можно и в нём самом.", "PhSub")
        t.setWordWrap(True)
        v.addWidget(t)
        g = self.cfg().get("engrave") or {}
        self.g_text = QLineEdit(str(g.get("text") or ""))
        self.g_text.setMaxLength(card_engrave.MAX)
        self.g_text.setPlaceholderText("Имя, дата, строчка из песни…")
        self.g_text.setMinimumHeight(ph.px(38))
        self.g_text.setMaximumWidth(460)
        self.g_text.textChanged.connect(lambda _t: self._engrave())
        v.addWidget(self.g_text)
        self.g_style = pw.PhSegments(list(card_engrave.STYLES), compact=True, stretch=False)
        self.g_style.set_current(g.get("style") or "line")
        self.g_style.changed.connect(lambda _k: self._engrave())
        v.addWidget(self.g_style, 0, Qt.AlignmentFlag.AlignLeft)
        h = QHBoxLayout()
        b = pw.text_button("Картинка…", "secondary", "image")
        b.clicked.connect(self._grave_pic)
        h.addWidget(b)
        self.g_nopic = pw.text_button("Без картинки", "ghost")
        self.g_nopic.clicked.connect(lambda: self._engrave(img=""))
        self.g_nopic.setVisible(bool(g.get("img")))
        h.addWidget(self.g_nopic)
        h.addStretch(1)
        v.addLayout(h)
        v.addSpacing(6)
        self.g_go = pw.text_button("Записать на карту", "primary", "download")
        self.g_go.setMinimumHeight(40)
        self.g_go.clicked.connect(self._grave_write)
        v.addWidget(self.g_go, 0, Qt.AlignmentFlag.AlignLeft)
        self.g_say = pw.label("", "PhSub")
        self.g_say.setWordWrap(True)
        v.addWidget(self.g_say)
        v.addStretch(1)
        return w

    # ── настройки ──
    def cfg(self) -> dict:
        s = getattr(self.win, "settings", None)
        if not isinstance(s, dict):
            return {}
        c = s.get("card_sync")
        if not isinstance(c, dict):
            c = s["card_sync"] = {}
        return c

    def _save(self):
        f = getattr(self.win, "_schedule_settings_save", None) or getattr(self.win, "save_settings", None)
        if callable(f):
            f()

    def on(self, k) -> bool:
        return self.checks[k].isChecked()

    def _opt(self, k, on):
        self.cfg()[k] = bool(on)
        self._save()
        if k == "lyrics":
            self.checks["lyrics_net"].setEnabled(on)
        self._replan.start()

    @property
    def all_mode(self) -> bool:
        return self.cfg().get("mode", "all") == "all"

    def _set_all(self, on):
        self.cfg()["mode"] = "all" if on else "pick"
        self._save()
        self._fill()
        self._replan.start()

    def selection(self) -> dict:
        c = self.cfg()
        return {"mode": c.get("mode", "all"), **{k: list(c.get(k) or []) for k in SEL}, "no": list(c.get("no") or [])}

    def _pick(self, k, g, on):
        c = self.cfg()
        cur = list(c.get(k) or [])
        if on and g not in cur:
            cur.append(g)
        elif not on and g in cur:
            cur.remove(g)
        c[k] = cur
        if on and c.get("no"):                                        # выбрали заново то, что раньше убирали
            back = {cs.key(t["path"]) for t in cs.select_tracks(self._lib(), self._pls(), {"mode": "pick", k: [g]})}
            c["no"] = [x for x in c["no"] if x not in back]

    # ── карта ──
    def _lib(self):
        return list(getattr(self.win, "library", []) or [])

    def _pls(self):
        return dict(getattr(self.win, "playlists", {}) or {})

    def dest(self) -> Path | None:
        c = self.cfg()
        if c.get("custom"):
            return Path(c["custom"])
        i = self.drive_box.currentIndex()
        return Path(self.drives[i]["root"]) / cs.DEFAULT_SUB if 0 <= i < len(self.drives) else None

    def refresh_drives(self):
        c = self.cfg()
        self.drives = cs.removable_drives()
        self.drive_box.blockSignals(True)
        self.drive_box.clear()
        if c.get("custom"):
            self.drive_box.addItem(Path(c["custom"]).name or str(c["custom"]))
            self.drive_box.setItemData(0, str(c["custom"]), Qt.ItemDataRole.ToolTipRole)
        for d in self.drives:
            self.drive_box.addItem(cs.drive_title(d))
        if not self.drive_box.count():
            self.drive_box.addItem("Карты нет")
        elif not c.get("custom"):
            self.drive_box.setCurrentIndex(max(0, next((i for i, d in enumerate(self.drives)
                                                        if d["root"] == c.get("drive")), 0)))
        self.drive_box.blockSignals(False)
        self._make_plan()

    def _poll_drives(self):
        if self._busy or not self.isVisible():
            return
        if [d["root"] for d in cs.removable_drives()] != [d["root"] for d in self.drives]:
            self.status.setText("")
            self.refresh_drives()

    def _drive_changed(self, i):
        c = self.cfg()
        if c.get("custom"):
            if i <= 0:
                return
            c.pop("custom")
            i -= 1
        if 0 <= i < len(self.drives):
            c["drive"] = self.drives[i]["root"]
        self._save()
        self.refresh_drives()

    def _pick_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Папка для музыки на карте", str(self.dest() or Path.home()))
        if d:
            self.cfg()["custom"] = d
            self._save()
            self.refresh_drives()

    def refresh(self):
        self.build()
        self._watch.start()
        self.refresh_drives()
        self._fill()

    def hideEvent(self, e):
        if self._built:
            self._watch.stop()
        super().hideEvent(e)

    def shutdown(self):
        self._cancel.set()

    # ── сверка ──
    def _make_plan(self):
        if self._busy:
            return
        d = self.dest()
        self._gen += 1
        gen = self._gen
        lib, pls, sel = self._lib(), self._pls(), self.selection()
        opts = self._opts()
        cache = cs.lyrics_cache(self.win) if opts["lyrics"] else None
        win, bridge = self.win, self._bridge

        def work():
            look = Look()
            try:
                look = _look(win, d, lib, pls, sel, opts, cache)
            except Exception as e:                                    # noqa: BLE001
                print("[card] plan:", e)
            bridge.emit(lambda: self._show(gen, look, d))
        threading.Thread(target=work, daemon=True, name="card-plan").start()

    def _opts(self) -> dict:
        c = self.cfg()
        return {**{k: bool(c.get(k, d)) for k, d, *_x in self.CHECKS}, "kill": list(c.get("kill") or [])}

    def _alive(self) -> bool:
        from PyQt6 import sip
        return not sip.isdeleted(self)

    def _show(self, gen, look, d):
        if not self._alive() or gen != self._gen:
            return
        self.look, self.plan = look, look.plan
        p = look.plan
        if d is None or p is None:
            self.bar.set_parts([])
            self.space.setText("Вставьте карту телефона в компьютер: ECHOES увидит её сам." if d is None
                               else "Не получилось прочитать карту.")
            level, hint = 0.0, "Вставьте карту"
        else:
            used = max(0, p.total - p.free) if p.total > 0 else 0
            free = max(0, p.free - p.add_bytes - look.mix_bytes)
            self.bar.set_parts([(p.music_bytes + min(0, p.add_bytes), QColor(255, 255, 255, 235)),
                                (max(0, p.add_bytes) + look.mix_bytes, QColor(255, 255, 255, 130)),
                                (max(0, used - p.music_bytes), QColor(255, 255, 255, 55)), (free, None)])
            self.space.setText(T("Музыка {0}", cs.human(p.music_bytes))
                               + (" · " + T("добавится {0}", cs.human(p.add_bytes)) if p.add_bytes > 0 else "")
                               + (" · " + T("освободится {0}", cs.human(-p.add_bytes)) if p.add_bytes < 0 else "")
                               + " · " + T("свободно {0}", cs.human(p.free)))
            mine = p.music_bytes + p.add_bytes
            level, hint = mine / max(1, mine + free), "" if look.tracks else "Перетащите сюда музыку"
        self.phone.hint = T(hint)
        cov = list(dict.fromkeys(str(t.get("cover")) for t in look.tracks if t.get("cover")))
        self.phone.show_state(cov, level, p is not None)
        if not self._busy and not self.status.property("keep"):
            self.status.setText(self.summary())
        self.status.setProperty("keep", False)
        n = self._n_diff()
        for k, text in (("diff", T("Изменения") + (f" · {n}" if n else "")),
                        ("card", T("На карте") + (f" · {p.on_card}" if p and p.on_card else ""))):
            self._tab_text(k, text)
        self._sync_buttons()
        self._fill(keep=True)

    def _tab_text(self, k, text):
        b = getattr(self.tabs, "buttons", {}).get(k) if isinstance(getattr(self.tabs, "buttons", None), dict) else None
        if b is not None and b.text() != text:
            b.setText(text)

    def _n_diff(self) -> int:
        p, lk = self.plan, self.look
        return (len(p.copy) + len(p.remove) + (lk.back.lists if lk.back else 0)) if p else 0

    def summary(self) -> str:
        p, lk = self.plan, self.look
        if p is None:
            return ""
        if not p.fits:
            return T("Не влезает: не хватает {0}. Снимите часть выбора.", cs.human(p.add_bytes - p.free + cs.RESERVE))
        if not lk.tracks and not (lk.back and (lk.back.lists or lk.back.plays)):
            return "Ничего не выбрано."
        new = sum(w == "new" for *_x, w in p.copy)
        bits = [b for b in (T("новых {0}", new) if new else "", T("обновить {0}", len(p.copy) - new) if len(p.copy) > new else "",
                            T("убрать {0}", len(p.remove)) if p.remove else "",
                            T("с телефона: {0}", lk.back.text()) if lk.back and lk.back.text() else "") if b]
        return T("Готово к переносу: {0}.", ", ".join(bits)) if bits else \
            T("Всё на месте: {0}.", _tracks(len(lk.tracks)))

    def _sync_buttons(self):
        p, lk = self.plan, self.look
        some = bool(p and (lk.tracks or lk.back and (lk.back.lists or lk.back.plays) or p.remove))
        self.go.setEnabled(bool(p and p.fits and not self._busy and some))
        self.ej.setEnabled(not self._busy and bool(self.drives) and not self.cfg().get("custom"))
        g = self.cfg().get("engrave") or {}
        self.g_go.setEnabled(not self._busy and self.dest() is not None)
        self.g_go.setText(T("Карты нет" if self.dest() is None else "Убрать с карты" if card_engrave.empty(g)
                            else "Записать на карту"))
        self.nolyr.setVisible(bool(p and p.no_lyr) and self.on("lyrics"))
        self.nolyr.setText(T("Без текста: {0}…", len(p.no_lyr) if p else 0))
        self.b_back.setVisible(bool(self.cfg().get("no")))
        for w in (self.drive_box, self.b_folder, self.b_all, self.more, self.tiles, self.rows):
            w.setEnabled(not self._busy)

    # ── вкладки ──
    def set_tab(self, k):
        self.tab = k
        sel = k in SEL
        self.tabs.set_current("music" if sel else k)
        if sel:
            self._kind = k
            self.kinds.set_current(k)
        self.kinds.setVisible(sel)
        self.b_all.setVisible(sel)
        self.find.setVisible(sel or k == "card")
        self.sort.setVisible(k == "tr")
        self._sort_text()
        self.phone.preview = dict(self.cfg().get("engrave") or {}) if k == "grave" else None
        self.phone.update()
        self._fill()

    # ── порядок треков — тот же, что в коллекции: настройка одна ──
    def _phantom(self) -> bool:
        import ph_kit
        return ph_kit.on()

    def _ordered(self, lib, more):
        """Коллекция в её порядке; more — треки, которые есть только в плейлистах."""
        if self._phantom():
            import ph_panels
            key, desc = ph_panels.saved_order(self.win)
            rows = [{"t": t} for t in (lib if key == "added" else lib + more)]
            ph_panels.order_rows(rows, key, desc, self.win.settings.get("play_history") or {})
            return [r["t"] for r in rows] + (more if key == "added" else [])
        import track_sort
        key = self.win.settings.get("sort_coll") or "default"
        if key in ("default", "reverse"):
            return (lib if key == "reverse" else lib[::-1]) + more
        return [r["t"] for r in track_sort.apply([{"t": t} for t in lib + more], key, self.win)]

    def _sort_text(self):
        if self._phantom():
            import ph_panels
            key, desc = ph_panels.saved_order(self.win)
            self.sort.setText(T(dict(ph_panels.SORTS)[key]))
            self.sort.setIcon(ph.icon("arrow-down-wide-narrow" if desc else "arrow-up-narrow-wide", 14))
        else:
            import track_sort
            self.sort.setText(T(track_sort.COLL_NAMES.get(self.win.settings.get("sort_coll") or "default", "Сортировка")))

    def _sort_menu(self):
        if not self._phantom():
            import track_sort
            track_sort.menu(self.sort, self.win.settings.get("sort_coll") or "default", self._set_sort, collection=True)
            return
        import ph_panels
        from PyQt6.QtWidgets import QMenu
        key, desc = ph_panels.saved_order(self.win)
        m = QMenu(self.sort)
        for k, name in ph_panels.SORTS:
            a = m.addAction(T(name))
            a.setCheckable(True)
            a.setChecked(k == key)
            a.triggered.connect(lambda _=False, k=k: self._set_sort(k, desc))
        m.addSeparator()
        m.addAction(T("В обратном порядке"), lambda: self._set_sort(key, not desc))
        m.exec(self.sort.mapToGlobal(self.sort.rect().bottomLeft()))

    def _set_sort(self, key, desc=True):
        if self._phantom():
            self.win.settings["ph_lib"] = {**(self.win.settings.get("ph_lib") or {}), "sort": key, "desc": bool(desc)}
            self._save()
        else:
            self.shell._set_coll_sort(key)
        self._sort_text()
        self._fill()

    def showEvent(self, e):
        super().showEvent(e)
        if self._built and self.tab == "tr":                          # порядок могли сменить в коллекции
            self._sort_text()
            self._fill()

    def _items(self) -> list[dict]:
        k, c = self.tab, self.cfg()
        if k in SEL:
            return self._sel_items(k, set(c.get(k) or ()))
        if k == "card":
            return self._card_items()
        return self._diff_items() if k == "diff" else self._diary_items() if k == "diary" else []

    def _sel_items(self, k, chosen):
        lib = [t for t in self._lib() if isinstance(t, dict)]
        size = (self.look.sizes if self.look else {}).get
        out = []
        if k == "tr":
            seen = set()
            mine = {cs.key(str(t.get("path") or "")) for t in lib}
            more = [t for g, t in cs.known_tracks(lib, self._pls()).items() if g not in mine]
            for t in self._ordered(lib, more):
                p = str(t.get("path") or "")
                g = cs.key(p)
                if g in seen or cs.ONLINE.match(p) or Path(p).suffix.lower() not in cs.AUDIO:
                    continue
                seen.add(g)
                out.append({"k": g, "t": str(t.get("title") or Path(p).stem), "s": str(t.get("artist") or ""),
                            "c": t.get("cover"), "on": g in chosen, "tag": Path(p).suffix[1:].upper(),
                            "size": cs.human(size(g, 0)) if size(g) else ""})
            return out
        groups: dict[str, list] = {}
        names: dict[str, tuple[str, str]] = {}
        if k == "pl":
            for name, v in self._pls().items():
                if not card_back._auto(name):
                    groups[name] = [t for t in cs._pl_tracks(v) if isinstance(t, dict)]
                    names[name] = (str(name), str((v or {}).get("cover") or "") if isinstance(v, dict) else "")
        else:
            for t in lib:
                g = cs.artist_key(t) if k == "ar" else cs.album_key(t)
                if g:
                    groups.setdefault(g, []).append(t)
                    names.setdefault(g, (str(t.get("artist" if k == "ar" else "album") or "").strip(), ""))
        for g, ts in groups.items():
            b = sum(size(cs.key(cs._pl_path(t)), 0) for t in ts if cs._pl_path(t))
            out.append({"k": g, "t": names[g][0], "c": names[g][1] or next((t["cover"] for t in ts if t.get("cover")), ""),
                        "s": _tracks(len(ts)) + (f" · {cs.human(b)}" if b else ""), "on": g in chosen})
        return out if k == "pl" else sorted(out, key=lambda x: x["t"].lower())

    def _card_items(self):
        p, d = self.plan, self.dest()
        if p is None or d is None:
            return []
        idx, man = self.look.index, self.look.files
        kill, stale, wanted = set(self.cfg().get("kill") or ()), set(p.stale), set(p.keep) - set(p.stale)
        out = []
        for n, size in self.look.card.items():
            m = idx.get(n) or {}
            tag = "уберётся" if n in kill or n in p.remove else "снят с выбора" if n in stale else \
                "" if n in wanted or n in man else "положен не ECHOES"
            out.append({"n": n, "t": str(m.get("t") or os.path.splitext(n)[0]), "s": str(m.get("a") or ""),
                        "c": str(d / m["c"]) if m.get("c") else "", "size": cs.human(size), "tag": T(tag), "bye": n in kill or n in p.remove,
                        "dim": n in kill or n in p.remove})
        return sorted(out, key=lambda x: (not x["tag"], x["s"].lower(), x["t"].lower()))

    def _diff_items(self):
        p, lk, out = self.plan, self.look, []
        if p is None:
            return []

        def part(title, rows, sub=""):
            if rows:
                out.append({"h": T(title), "s": sub or str(len(rows))})
                out.extend(rows)

        def tr(t, tag="", **k):
            return {"t": str(t.get("title") or Path(str(t.get("path") or "")).stem), "s": str(t.get("artist") or ""),
                    "c": t.get("cover"), "tag": tag, **k}

        def size(t):
            return cs.human(cs._size(t["path"]))
        b = lk.back
        if b:
            part("С телефона", [tr(t, T("в «{0}»", n)) for n, ts in b.add.items() for t in ts]
                 + [tr(lk.known.get(k) or {"title": k}, T("убран из «{0}»", n)) for n, ks in b.minus.items() for k in ks])
        part("Добавится", [tr(t, size=size(t)) for t, n, w in p.copy if w == "new" and n not in p.drop],
             cs.human(sum(cs._size(t["path"]) for t, n, w in p.copy if w == "new" and n not in p.drop)))
        part("MP3 станет FLAC", [tr(t, size=size(t)) for t, n, _w in p.copy if n in p.drop])
        part("Обновится: файл на ПК изменился", [tr(t, size=size(t)) for t, _n, w in p.copy if w == "update"])
        part("Уберётся с карты", [{"t": str((lk.index.get(n) or {}).get("t") or n), "n": n,
                                  "s": str((lk.index.get(n) or {}).get("a") or ""), "dim": True} for n in p.remove])
        part("Не попадёт на карту", [tr(t, T(why)) for t, why in p.skipped])
        part("Одна песня дважды: поедет лучший файл", [
            tr(t, f"{Path(t['path']).suffix[1:].upper()} → {Path(top['path']).suffix[1:].upper()}", dim=True)
            for t, top in p.twins])
        if lk.mixes:
            out.append({"h": T("Переходы «Микса»: {0}", lk.mixes), "s": T("сведутся при синхронизации, готовые не трогаются")})
        return out

    def _diary_items(self):
        plays = card_back.diary() + (self.look.back.plays if self.look and self.look.back else [])
        known = {str(t.get("path")): t.get("cover") for t in self._lib()}
        out, today = [], datetime.date.today()
        for w in card_back.evenings(plays)[:120]:
            s = card_back.summary(w)
            a, b = (datetime.datetime.fromtimestamp(x) for x in (w[0]["at"], w[-1]["at"] + w[-1]["sec"]))
            days = (today - a.date()).days
            day = T("Сегодня") if days == 0 else T("Вчера") if days == 1 else a.strftime("%d.%m.%Y")
            top = s["top"]
            text = f"{_hms(s['sec'])} · {_tracks(s['songs'])}"
            text += " · " + (T("пропусков {0}", s["skips"]) if s["skips"] else T("без пропусков"))
            text += " · " + T("главный: {0}", " — ".join(x for x in (top["a"], top["t"]) if x)) \
                + (f" ×{s['times']}" if s["times"] > 1 else "")
            out.append({"t": f"{day}, {a:%H:%M} – {b:%H:%M}", "s": text, "walk": w, "sum": s, "covers": known})
        return out

    EMPTY = {"pl": "Плейлистов пока нет", "al": "Альбомов нет: у треков не указан альбом", "ar": "Исполнителей нет",
             "tr": "Коллекция пуста", "card": "На карте пока пусто", "diff": "Всё на месте, менять нечего",
             "diary": "Здесь появятся прогулки: что играло на плеере, что вы пропускали и что крутили по кругу.\n"
                      "Дневник пишет ECHOES Lite 3.3 и новее, сюда он попадает вместе с картой."}

    def _fill(self, keep=False):
        if not self._built:
            return
        k = self.tab
        self.b_all.setChecked(self.all_mode)
        self.act.hide()
        self.note.setText("")
        if k in ("more", "grave"):
            self.stack.setCurrentWidget(self.more if k == "more" else self.grave)
            return
        view = self.walks if k == "diary" else self.tiles if k in ("pl", "al", "ar") else self.rows
        at = view.verticalScrollBar().value() if keep else 0
        items = self._items()
        total = len(items)
        q = self.find.text().strip().lower()
        if q and (k in SEL or k == "card"):
            items = [i for i in items if q in f"{i['t']} {i.get('s', '')}".lower()]
        if k in SEL:
            n = sum(i["on"] for i in items)
            self.note.setText("Поедет вся музыка" if self.all_mode else T("Выбрано: {0}", n) if n else
                              "Отметьте или перетащите на плеер")
        elif k == "card":
            n = len(self.cfg().get("kill") or ())
            self.note.setText(T("Уберётся при синхронизации: {0}", n) if n else "Нажмите на трек, чтобы убрать его с карты")
            if self.plan and self.plan.stale:
                self.act.setText(T("Убрать снятые с выбора: {0}", len(self.plan.stale)))
                self.act.show()
        self.model.put(items)
        if items:
            self.stack.setCurrentWidget(view)
            if keep:
                view.verticalScrollBar().setValue(at)
        else:
            self.empty.setText("Ничего не нашлось" if total else self.EMPTY[k] if self.dest() is not None
                               or k not in ("card", "diff") else "Вставьте карту телефона в компьютер")
            self.stack.setCurrentWidget(self.empty)

    def _clicked(self, i):
        it = i.data(ROLE)
        if self._busy or not it:
            return
        if self.tab in SEL and "k" in it:
            on = self.all_mode or not it["on"]
            if self.all_mode:
                self.cfg()["mode"] = "pick"
                self.b_all.setChecked(False)
            it["on"] = on
            self._pick(self.tab, it["k"], on)
            if on:
                self.phone.fly(str(it.get("c") or ""), seed=it["t"])
            self._save()
            self.model.touch()
            n = sum(x["on"] for x in self.model.items)
            self.note.setText(T("Выбрано: {0}", n) if n else "Отметьте или перетащите на плеер")
            self._replan.start()
        elif self.tab == "card":
            self._kill([it["n"]], not it["bye"])
        elif self.tab == "diff" and it.get("n"):
            self._kill([it["n"]], False)

    def _dropped(self, keys):
        """Плитки бросили на телефон."""
        if self._busy or self.tab not in SEL:
            return
        self.cfg()["mode"] = "pick"
        for g in keys:
            self._pick(self.tab, g, True)
        it = next((x for x in self.model.items if x.get("k") == keys[0]), {}) if keys else {}
        self.phone.fly(str(it.get("c") or ""), getattr(self.phone, "_at", None), it.get("t", ""))
        self._save()
        self._fill(keep=True)
        self._replan.start()

    def _kill(self, names, on):
        """Убрать файлы с карты при синхронизации (и больше не переносить) — или передумать."""
        c = self.cfg()
        kill, no = list(c.get("kill") or []), list(c.get("no") or [])
        for n in names:
            e = self.look.files.get(n) or {}
            ks = [k for k in [e.get("src")] + list(e.get("al") or ()) if k]
            if on:
                kill += [n] if n not in kill else []
                no += [k for k in ks if k not in no]
            else:
                kill = [x for x in kill if x != n]
                no = [x for x in no if x not in ks]
        c["kill"], c["no"] = kill, no
        self._save()
        self._make_plan()

    def _act(self):
        if self.tab == "card" and self.plan:
            self._kill(list(self.plan.stale), True)

    def _unskip(self):
        self.cfg()["no"], self.cfg()["kill"] = [], []
        self._save()
        self._make_plan()

    # ── гравировка ──
    def _engrave(self, img=None):
        g = dict(self.cfg().get("engrave") or {})
        g.update(text=self.g_text.text().strip(), style=self.g_style.current())
        if img is not None:
            g["img"] = img
        self.cfg()["engrave"] = g
        self._save()
        self.g_say.setText("")
        self._sync_buttons()
        self.g_nopic.setVisible(bool(g.get("img")))
        self.phone.text, self.phone.style_, self.phone.preview = g["text"], g["style"], dict(g)
        self.phone.update()

    def _grave_pic(self):
        f, _ = QFileDialog.getOpenFileName(self, "Картинка для заставки", str(Path.home() / "Pictures"),
                                           "Картинки (*.png *.jpg *.jpeg *.webp *.bmp)")
        if f:
            self._engrave(img=f)

    def _grave_write(self):
        """Только гравировка: музыка и остальное на карте не трогаются."""
        d, g = self.dest(), dict(self.cfg().get("engrave") or {})
        if d is None or self._busy:
            return
        self._busy = True
        self._sync_buttons()
        self.g_say.setText("Записываю…")
        bridge = self._bridge

        def work():
            try:
                if not Path(d.anchor).exists():
                    raise OSError(T("карта отключилась"))
                text = "Записано. Верните карту в телефон, Lite сам заметит новую гравировку." if card_engrave.write(d, g) \
                    else "Гравировка с карты убрана."
            except Exception as e:                                    # noqa: BLE001
                print("[card] engrave:", e)
                text = T("Не получилось записать: {0}", e)
            bridge.emit(lambda: self._grave_done(text))
        threading.Thread(target=work, daemon=True, name="card-engrave").start()

    def _grave_done(self, text):
        if self._alive():
            self._busy = False
            self._sync_buttons()
            self.g_say.setText(text)

    # ── синхронизация ──
    def start(self):
        if self.plan is None or self._busy or not self.go.isEnabled():
            return
        win, d, look = self.win, self.dest(), self.look
        back = look.back
        if back and (back.lists or back.plays):
            try:
                card_back.apply(win, back)
            except Exception as e:                                    # noqa: BLE001
                print("[card] back:", e)
                self.status.setText(f"Не получилось забрать правки с телефона: {e}")
                return
        self._busy = True
        self._gen += 1
        self._cancel.clear()
        self._sync_buttons()
        self.go.hide()
        self.stop.show()
        self.phone.set_sync(0.0)
        self.status.setText("Начинаю…")
        lib, pls, sel, o = self._lib(), self._pls(), self.selection(), self._opts()
        cache = cs.lyrics_cache(win) if o["lyrics"] else None
        token = str((getattr(win, "settings", {}) or {}).get("genius_token", "") or "")
        cancel, bridge = self._cancel, self._bridge
        last = [0.0]

        def prog(frac, text):
            now = time.monotonic()
            if now - last[0] > .08 or frac >= 1:
                last[0] = now
                bridge.emit(lambda: self._progress(frac, text))

        def work():
            try:
                plan = _plan(d, lib, pls, sel, o)
                if not plan.fits:
                    raise RuntimeError(f"не хватает места: {cs.human(plan.add_bytes - plan.free + cs.RESERVE)}")
                res = cs.sync(plan, cs.known_tracks(lib, pls), pls, o["tags"], cancel, prog, o["lyrics"], cache,
                              o["lyrics_net"], lambda b: bridge.emit(lambda b=list(b): cs.remember_lyrics(win, b)), token,
                              o["down"], o["declip"], o["tone"], back, win if o["mixes"] and getattr(win, "mix", None) is not None else None)
            except Exception as e:                                    # noqa: BLE001
                print("[card] sync:", e)
                res = {"error": str(e)}
            bridge.emit(lambda: self._done(res, o))
        threading.Thread(target=work, daemon=True, name="card-sync").start()

    def _progress(self, f, text):
        if self._alive() and self._busy:
            self.phone.set_sync(max(0.0, min(1.0, f)))
            self.status.setText(text)

    def _done(self, res, o):
        if not self._alive():
            return
        self._busy = False
        self.phone.set_sync(-1.0)
        self.stop.hide()
        self.go.show()
        if res.get("error"):
            text = T("Синхронизация прервалась: {0}", res["error"])
        elif res.get("gone"):
            text = "Карта отключилась. Вставьте её снова и нажмите «Синхронизировать»: продолжу с того же места."
        else:
            if not res["cancelled"] and not res["full"]:
                self.cfg()["kill"] = []
                self._save()
            bits = [f"{T(w)} {res[k]}" for k, w in (("copied", "скопировано"), ("updated", "обновлено"), ("removed", "убрано"),
                                                 ("mixes_new", "новых переходов")) if res.get(k)]
            head = T("Остановлено" if res["cancelled"] else "Карта заполнилась" if res["full"] else "Готово")
            text = f"{head}: {', '.join(bits)}." if bits else head + "."
            if res.get("mix_skipped"):
                text += " " + T("Без перехода пар: {0}.", len(res["mix_skipped"]))
            if res.get("offline"):
                text += " " + T("Нет интернета: тексты поищу в следующий раз.")
            if res["failed"]:
                text += " " + T("Не вышло: {0}", len(res["failed"])) + f" ({'; '.join(n for n, _e in res['failed'][:2])})."
            if hasattr(self.win, "_toast"):
                self.win._toast("Синхронизация остановлена" if res["cancelled"] else "Плеер готов, карту можно вынимать")
        self.status.setText(text)
        self.status.setProperty("keep", True)
        self._make_plan()

    def _open_no_lyrics(self):
        if self.plan is None or not self.plan.no_lyr or self._busy:
            return
        dlg = cs.NoLyricsDialog(self.win, self.plan.no_lyr, on_found=lambda: self._alive() and self._replan.start())
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._nolyr_dlg = dlg
        try:
            import inapp
            inapp.present(self.win, dlg, "Треки без текста")
        except Exception:                                             # noqa: BLE001
            dlg.show()

    def _eject(self):
        i = self.drive_box.currentIndex()
        if self._busy or not 0 <= i < len(self.drives):
            return
        root = self.drives[i]["root"]
        self.status.setText("Извлекаю карту…")
        self.ej.setEnabled(False)
        bridge = self._bridge
        self._gen += 1

        def work():
            err = cs.eject(root)
            bridge.emit(lambda: self._ejected(root, err))
        threading.Thread(target=work, daemon=True, name="card-eject").start()

    def _ejected(self, root, err):
        if self._alive():
            self.status.setText(T("Не получилось извлечь: {0}", err) if err else "Карту можно вынимать.")
            self.status.setProperty("keep", True)
            self.refresh_drives()


def _plan(d, lib, pls, sel, o):
    tracks = cs.select_tracks(lib, pls, sel)
    plan = cs.make_plan(tracks, d, o["tags"], o["prune"] and bool(tracks), cs.mx_sig(o["down"], o["declip"]), o["kill"])
    plan.skipped = cs.skipped_tracks(lib, pls, sel)
    return plan


def _look(win, d, lib, pls, sel, o, cache) -> Look:
    """Всё, что нужно странице (в фоновом потоке)."""
    lk = Look()
    known = lk.known = cs.known_tracks(lib, pls)
    lk.sizes = {k: cs._size(t["path"]) for k, t in known.items() if not cs.ONLINE.match(str(t.get("path") or ""))}
    lk.tracks = cs.select_tracks(lib, pls, sel)
    lk.index, lk.files, lk.card = {}, {}, {}
    if d is None:
        return lk
    lk.plan = p = _plan(d, lib, pls, sel, o)
    lk.index = cs.load_json(d / cs.INDEX, {}).get("tracks") or {}
    lk.files = cs.load_json(d / cs.MANIFEST, {}).get("files") or {}
    lk.card = cs.card_files(d)
    lk.back = card_back.read(d, known, pls, card_back.diary_keys(card_back.diary()))
    if cache is not None:
        p.no_lyr, p.n_net = cs.lyrics_counts(lk.tracks, cache)
    if o["mixes"] and getattr(win, "mix", None) is not None:
        import card_mix
        names = {}
        for n, e in list(p.keep.items()) + [(n, {"src": cs.key(t["path"])}) for t, n, _w in p.copy]:
            for k in [e.get("src", "")] + list(e.get("al") or ()) + list(p.alias.get(e.get("src"), ())):
                names.setdefault(k, n)
        ps = card_mix.pairs(win, names)
        lk.mixes = len(ps)
        have = sum(f.stat().st_size for f in (d / card_mix.DIR).glob("*.*")) if (d / card_mix.DIR).is_dir() else 0
        lk.mix_bytes = max(0, card_mix.estimate(ps) - have) if not have else 0
    return lk
