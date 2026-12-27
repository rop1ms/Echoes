# flac_badge.py
"""
Метка «FLAC» у треков без потерь.

Файл — по расширению. Онлайн-трек — по настоящему формату звука, который отдаёт площадка: он известен, когда ссылка
на поток уже получена, или сразу, если сама ссылка ведёт на .flac. По названию площадки метку не ставим: SoundCloud и
YouTube Music отдают сжатый звук.
"""
from __future__ import annotations

from urllib.parse import urlparse

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PyQt6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem

PREFIX = "stream:"


def _url_flac(u) -> bool:
    u = str(u or "")
    return ".flac" in u.lower() and urlparse(u).path.lower().endswith(".flac")


def is_flac(t) -> bool:
    if not isinstance(t, dict):
        return False
    p = str(t.get("path") or "")
    if p and not p.startswith((PREFIX, "http:", "https:")):
        return p.lower().endswith(".flac")
    if str(t.get("codec") or "").lower() == "flac" or _url_flac(t.get("url")) or _url_flac(p[7:] if p.startswith(PREFIX) else p):
        return True
    import stream_core
    r = stream_core._RESOLVER                                         # не создавать ради метки
    e = r.cache.get(p or stream_core.path_for(str(t.get("url") or ""))) if r is not None else None
    return bool(e) and str(e.get("codec") or "").lower() == "flac"


def _font(px: int) -> QFont:
    f = QFont("Segoe UI")
    f.setPixelSize(max(8, round(px * .68)))
    f.setWeight(QFont.Weight.Bold)
    f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 104)
    return f


def width(px: int) -> int:
    """Сколько места занимает метка рядом с текстом размера px (вместе с отступом слева)."""
    return QFontMetrics(_font(px)).horizontalAdvance("FLAC") + 8 + 8


def paint(p: QPainter, x: float, cy: float, px: int) -> None:
    f = _font(px)
    m = QFontMetrics(f)
    r = QRectF(x + 8, 0, m.horizontalAdvance("FLAC") + 8, m.capHeight() + 7)
    r.moveTop(round(cy - r.height() / 2))
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, 38))
    p.drawRoundedRect(r, 3.5, 3.5)
    p.setFont(f)
    p.setPen(QColor(255, 255, 255, 220))
    p.drawText(r, Qt.AlignmentFlag.AlignCenter, "FLAC")
    p.restore()


def title(p: QPainter, rect, text: str, flac: bool) -> None:
    """Название текущим шрифтом в rect (с «…»), сразу за ним — метка."""
    f = p.font()
    m, px = QFontMetrics(f), QFontMetrics(f).height() * 3 // 4
    room = max(10, rect.width() - (width(px) if flac else 0))
    s = m.elidedText(text, Qt.TextElideMode.ElideRight, room)
    p.drawText(rect, Qt.AlignmentFlag.AlignVCenter, s)
    if flac:
        paint(p, rect.x() + m.horizontalAdvance(s), rect.y() + rect.height() / 2 + .5, px)


FLAC_ROLE = Qt.ItemDataRole.UserRole + 41


class ItemDelegate(QStyledItemDelegate):
    """Обычная строка списка с галочкой, у FLAC справа метка."""

    def paint(self, p, o, i):
        if not i.data(FLAC_ROLE):
            return super().paint(p, o, i)
        px = o.fontMetrics.height() * 3 // 4
        w = width(px) + 6
        q = QStyleOptionViewItem(o)
        self.initStyleOption(q, i)
        box = o.widget.style().subElementRect(QStyle.SubElement.SE_ItemViewItemText, q, o.widget)
        used = o.fontMetrics.horizontalAdvance(q.text) + 6
        q.text = o.fontMetrics.elidedText(q.text, Qt.TextElideMode.ElideRight, max(10, box.width() - w - 6))
        o.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, q, p, o.widget)
        paint(p, min(box.x() + used, box.right() - w), o.rect.y() + o.rect.height() / 2, px)
