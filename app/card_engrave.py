# card_engrave.py
"""
Гравировка для ECHOES Lite: надпись под часами на экране ожидания, картинка на весь этот экран и заставка при запуске.

На карту кладутся (папка .engraving и опись echoes_engraving.json, отдельно от синхронизации музыки):
  * boot.png — готовая заставка 480×640, понимает и Lite 3.3;
  * line.png — одна надпись белым по прозрачному: цвет ей даёт телефон, негативом того, что под ней;
  * wall.jpg — картинка целиком, обрежет под свой экран телефон.
"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRect, QRectF, Qt
from PyQt6.QtGui import (QBrush, QColor, QFont, QImage, QImageReader, QLinearGradient, QPainter, QPainterPath, QPen,
                         QPolygonF)

import card_sync as cs

FILE, DIR = "echoes_engraving.json", ".engraving"
W, H = 480, 640
LINE = QRectF(0, 292, 480, 160)            # где надпись на экране ожидания (на телефоне 0,146 — 240×80)
MAX = 60
STYLES = (("line", "Строка"), ("script", "От руки"), ("block", "Крупно"))
_SHOT: list = [None, None]
DAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября",
          "декабря")


def font(style: str, px: int) -> QFont:
    f = QFont({"script": "Segoe Script", "block": "Arial Black"}.get(style, "Segoe UI"))
    f.setPixelSize(px)
    if style == "block":
        f.setWeight(QFont.Weight.Black)
    if style == "line":
        f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 108)
    return f


def _text(cfg) -> str:
    return str(cfg.get("text") or "").strip()[:MAX]


def _image(cfg) -> QImage:
    f = str(cfg.get("img") or "")
    if not os.path.isfile(f):
        return QImage()
    r = QImageReader(f)
    r.setAutoTransform(True)                                          # фото с телефона — не боком
    return r.read()


def _words(p: QPainter, box: QRectF, cfg: dict, k: float, px: int, pen: QPen) -> None:
    """Надпись по центру box, размер — самый большой, при котором она влезает целыми словами."""
    st, text = cfg.get("style") or "line", _text(cfg)
    flags = Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap
    inner = box.adjusted(28 * k, 6 * k, -28 * k, -6 * k)
    while px > 14:
        p.setFont(font(st, max(1, round(px * k))))
        b = p.boundingRect(inner, flags, text)
        if b.height() <= inner.height() and b.width() <= inner.width():
            break
        px -= 2
    p.setPen(pen)
    p.drawText(inner, flags, text)


def paint(p: QPainter, r: QRectF, cfg: dict) -> None:
    """Заставка в прямоугольнике r. Картинка — целиком и чёткая, надпись — под ней (без картинки — по центру)."""
    p.save()
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    p.fillRect(r, QColor("#000000"))
    k = r.width() / W
    im, box = _image(cfg), QRectF(r)
    if not im.isNull():
        room = r.height() * (.7 if _text(cfg) else 1)
        z = min(r.width() / im.width(), room / im.height())
        d = QRectF(0, 0, im.width() * z, im.height() * z)
        d.moveCenter(QRectF(r.x(), r.y(), r.width(), room).center())
        p.drawImage(d, im)
        box = QRectF(r.x(), r.y() + room, r.width(), r.height() - room)
    if _text(cfg):
        g = QLinearGradient(box.topLeft(), box.bottomRight())         # металл: светлее к середине
        for at, c in ((0, "#8f949c"), (.5, "#f4f5f7"), (1, "#9a9fa7")):
            g.setColorAt(at, QColor(c))
        _words(p, box, cfg, k, 64 if cfg.get("style") == "block" else 46, QPen(QBrush(g), 1))
    p.restore()


def _line(cfg: dict) -> QImage:
    im = QImage(int(LINE.width()), int(LINE.height()), QImage.Format.Format_ARGB32_Premultiplied)
    im.fill(0)
    p = QPainter(im)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
    _words(p, QRectF(im.rect()), cfg, 1, 50 if cfg.get("style") == "block" else 42, QPen(QColor("white")))
    p.end()
    return im


def _soft(a, r: int):
    """Размытие, как в Wall.java: дважды по строкам и столбцам."""
    import numpy as np
    for _ in range(2):
        for ax in (1, 0):
            q = np.pad(a, [(r, r) if i == ax else (0, 0) for i in range(3)], "edge")
            a = sum(np.take(q, range(i, i + a.shape[ax]), ax) for i in range(2 * r + 1)) / (2 * r + 1)
    return a


def _grid(a) -> QImage:
    import numpy as np
    b = np.dstack([a[..., 2], a[..., 1], a[..., 0], np.full(a.shape[:2], 255.0)]).clip(0, 255).astype(np.uint8)
    im = QImage(b.tobytes(), b.shape[1], b.shape[0], b.shape[1] * 4, QImage.Format.Format_RGB32).copy()
    return im.scaled(W, H, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)


def _tones(pic: QImage) -> tuple[QImage, QImage]:
    """Негатив и размытие под нижней полосой — тот же счёт, что в Wall.java на телефоне."""
    import numpy as np
    s = pic.scaled(60, 80, Qt.AspectRatioMode.IgnoreAspectRatio,
                   Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_RGB888)
    v = s.constBits()
    v.setsize(s.sizeInBytes())
    a = np.frombuffer(bytes(v), np.uint8).reshape(80, s.bytesPerLine())[:, :180].reshape(80, 60, 3).astype(float)

    def lum(x):
        return x @ np.array([77, 150, 29]) / 256
    a = _soft(a, 1)
    n = 255 - a
    m, i = lum(a), np.maximum(1, lum(n))
    t = np.where(m >= 118, 25 * (255 - m) / 137, 255 - 25 * m / 118)
    dark, light = (t / i)[..., None], ((t - i) / np.maximum(1, 255 - i))[..., None]
    neg = np.where((t <= i)[..., None], n * dark, n + (255 - n) * light)
    b = _soft(a, 3)
    return _grid(neg), _grid(b * np.minimum(1, 80 / np.maximum(1, lum(b)))[..., None])


def lock(cfg: dict) -> QImage:
    """Экран ожидания телефона 480×640, как его покажет Lite."""
    now = datetime.now()
    f = str(cfg.get("img") or "")
    key = (_text(cfg), cfg.get("style"), f, os.path.getmtime(f) if os.path.isfile(f) else 0, now.strftime("%H:%M"))
    if _SHOT[0] == key:
        return _SHOT[1]
    im = QImage(W, H, QImage.Format.Format_RGB32)
    im.fill(QColor("#23262b"))
    pic = _image(cfg)
    ink = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
    ink.fill(0)
    p = QPainter(ink)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
    p.setPen(QColor("white"))
    for text, px, y, bold in ((now.strftime("%H:%M"), 140, 208, True),
                              (f"{DAYS[now.weekday()]}, {now.day} {MONTHS[now.month - 1]}", 26, 256, True),
                              ("Проведи вверх", 20, 514, True)):
        q = QFont("Segoe UI")
        q.setPixelSize(px)
        q.setBold(bold)
        p.setFont(q)
        p.drawText(QPointF((W - p.fontMetrics().horizontalAdvance(text)) / 2, y), text)
    p.setPen(QPen(QColor("white"), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPolyline(QPolygonF([QPointF(231, 488), QPointF(240, 479), QPointF(249, 488)]))
    if _text(cfg):
        p.drawImage(LINE.topLeft(), _line(cfg))
    p.end()
    p = QPainter(im)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    bar = QRectF(16, 532, 448, 96)
    if not pic.isNull():
        z = max(W / pic.width(), H / pic.height())
        p.drawImage(QRectF((W - pic.width() * z) / 2, (H - pic.height() * z) / 2, pic.width() * z, pic.height() * z), pic)
        p.end()
        neg, low = _tones(im)
        q = QPainter(ink)
        q.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        q.drawImage(0, 0, neg)
        q.end()
        p = QPainter(im)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPainterPath()
        c.addRoundedRect(bar, 28, 28)
        p.save()
        p.setClipPath(c)
        p.drawImage(0, 0, low)
        p.restore()
    p.drawImage(0, 0, ink)
    p.setPen(Qt.PenStyle.NoPen)                                       # плеер внизу: обложка, песня, две кнопки
    p.setBrush(QColor(255, 255, 255, 28))
    p.drawRoundedRect(bar, 28, 28)
    p.setBrush(QColor(255, 255, 255, 90))
    p.drawRoundedRect(QRectF(28, 544, 72, 72), 16, 16)
    p.setBrush(QColor(255, 255, 255, 230))
    p.drawRoundedRect(QRectF(116, 560, 150, 13), 6, 6)
    p.setBrush(QColor(255, 255, 255, 130))
    p.drawRoundedRect(QRectF(116, 586, 96, 10), 5, 5)
    p.setBrush(QColor("white"))
    p.drawEllipse(QPointF(352, 580), 32, 32)
    p.drawPolygon(QPolygonF([QPointF(412, 567), QPointF(412, 593), QPointF(430, 580)]))
    p.drawRect(QRectF(431, 567, 4, 26))
    p.setBrush(QColor("#15130F"))
    p.drawPolygon(QPolygonF([QPointF(344, 567), QPointF(344, 593), QPointF(365, 580)]))
    p.end()
    _SHOT[:] = [key, im]
    return im


def paint_lock(p: QPainter, r: QRectF, cfg: dict) -> None:
    p.save()
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    im, d = lock(cfg), p.device().devicePixelRatioF() if p.device() is not None else 1.0
    p.drawImage(r, im.scaled(max(1, round(r.width() * d)), max(1, round(r.height() * d)),
                             Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))
    p.restore()


def empty(cfg: dict) -> bool:
    return not _text(cfg) and not os.path.isfile(str(cfg.get("img") or ""))


def _bytes(im: QImage, fmt: str, q: int = -1) -> bytes:
    ba = QByteArray()
    b = QBuffer(ba)
    b.open(QIODevice.OpenModeFlag.WriteOnly)
    if not im.save(b, fmt, q):
        raise RuntimeError("картинка не сохранилась")
    return bytes(ba.data())


def write(dest: Path, cfg: dict) -> bool:
    """Положить гравировку на карту (или убрать, если её нет). → она там есть."""
    dest = Path(dest)
    d = dest / DIR
    if empty(cfg):
        (dest / FILE).unlink(missing_ok=True)
        for n in ("boot.png", "line.png", "wall.jpg"):
            (d / n).unlink(missing_ok=True)
        return False
    if cfg.get("img") and _image(cfg).isNull():
        raise RuntimeError("картинка не открылась")
    boot = QImage(W, H, QImage.Format.Format_RGB32)
    p = QPainter(boot)
    paint(p, QRectF(0, 0, W, H), cfg)
    p.end()
    files, pic = {"boot.png": _bytes(boot, "PNG")}, _image(cfg)
    if _text(cfg):
        files["line.png"] = _bytes(_line(cfg), "PNG")
    if not pic.isNull():
        z = min(1.0, max(720 / pic.width(), 1280 / pic.height()))     # хватит и телефону с экраном 720×1280
        s = pic.scaled(max(1, round(pic.width() * z)), max(1, round(pic.height() * z)),
                       Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        flat = QImage(s.size(), QImage.Format.Format_RGB32)           # прозрачное — на чёрном
        flat.fill(QColor("black"))
        p = QPainter(flat)
        p.drawImage(QRect(0, 0, s.width(), s.height()), s)
        p.end()
        files["wall.jpg"] = _bytes(flat, "JPG", 92)
    v = hashlib.sha1(b"2" + b"".join(files.values())).hexdigest()[:12]
    d.mkdir(parents=True, exist_ok=True)
    (d / ".nomedia").touch()
    for n in ("boot.png", "line.png", "wall.jpg"):
        if n in files:
            part = d / (n + ".part")
            with open(part, "wb") as f:                               # карту вынимают сразу после «Готово»
                f.write(files[n])
                f.flush()
                os.fsync(f.fileno())
            os.replace(part, d / n)
        else:
            (d / n).unlink(missing_ok=True)
    cs._atomic(dest / FILE, {"v": v, "img": f"{DIR}/boot.png", "text": _text(cfg),
                             "line": f"{DIR}/line.png" if "line.png" in files else "",
                             "wall": f"{DIR}/wall.jpg" if "wall.jpg" in files else "",
                             "wv": hashlib.sha1(files["wall.jpg"]).hexdigest()[:12] if "wall.jpg" in files else ""})
    return True
