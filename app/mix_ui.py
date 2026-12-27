# mix_ui.py
"""«Микс» на странице плейлиста и альбома: кнопка, BPM и Camelot в строках, кнопки переходов между треками."""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRect, QRectF, Qt
from PyQt6.QtGui import QColor, QCursor, QFontMetrics, QIcon, QPainter, QPainterPath, QPen, QPixmap, QFont
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QInputDialog, QLabel, QMenu, QPushButton

COL_W = 88                                                     # место под BPM и Camelot в строке
PILL_H = 20
MODES = {"auto": "Авто", "custom": "Своё", "off": "Выкл"}
_ICONS: dict = {}


def _yt():
    import yamusic_theme
    return yamusic_theme


def draw_icon(p: QPainter, r: QRectF, color, off=False):
    """Две волны, перетекающие одна в другую."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(r.topLeft())
    p.scale(r.width() / 24, r.height() / 24)
    p.setBrush(Qt.BrushStyle.NoBrush)
    for k, a in ((0, 1.0), (1, 0.55)):
        c = QColor(color)
        c.setAlphaF(c.alphaF() * a)
        p.setPen(QPen(c, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        path = QPainterPath(QPointF(2.5, 12))
        s = -1 if k else 1
        path.cubicTo(6, 12 - 11 * s, 9, 12 - 11 * s, 12, 12)
        path.cubicTo(15, 12 + 11 * s, 18, 12 + 11 * s, 21.5, 12)
        p.drawPath(path)
    if off:
        p.setPen(QPen(QColor(color), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(5, 20), QPointF(19, 4))
    p.restore()


def icon(size=18, color="#ffffff") -> QIcon:
    k = (size, color)
    if k not in _ICONS:
        pm = QPixmap(size * 2, size * 2)
        pm.setDevicePixelRatio(2)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        draw_icon(p, QRectF(0, 0, size, size), color)
        p.end()
        _ICONS[k] = QIcon(pm)
    return _ICONS[k]


def camelot_color(code: str) -> QColor:
    n = int(code[:-1])
    return QColor.fromHslF(((n - 1) / 12 + 0.45) % 1, 0.62 if code[-1] == "A" else 0.78, 0.45 if code[-1] == "A" else 0.72)


# ── строка списка ─────────────────────────────────────────────────────────

def scope(view) -> str:
    return getattr(view, "mix_scope", "") or ""


def text_rect(view, r: QRect) -> QRect:
    """Строка без колонки «Микса»: по ней считаются ширина названия и колонка альбома."""
    return r.adjusted(0, 0, -COL_W, 0) if scope(view) else r


def col_rect(r: QRect) -> QRect:
    return QRect(r.right() - 162 - COL_W + 8, r.top(), COL_W - 8, r.height())


def pair(view, i):
    """Строки перехода под строкой i или None."""
    rows = view.model_.rows
    if not 0 <= i < len(rows) or rows[i].get("remote"):
        return None
    j = next((k for k in range(i + 1, len(rows)) if not rows[k].get("remote")), None)
    return None if j is None else (rows[i], rows[j])


def _pill(r: QRect, below: bool) -> QRect:
    c = col_rect(r)
    y = r.top() + (r.height() if below else 0) - PILL_H // 2
    return QRect(c.right() - 74, y, 75, PILL_H)


def pill_at(view, i, pt):
    """Переход под точкой pt строки i: (строка A, строка B) или None."""
    if not scope(view) or getattr(view, "filter_q", ""):
        return None
    r = view.visualRect(view.model_.index(i))
    if _pill(r, True).contains(pt):
        return pair(view, i)
    if i > 0 and _pill(r, False).contains(pt):
        return pair(view, i - 1)
    return None


def paint(p: QPainter, view, i: int, r: QRect, shell):
    s = scope(view)
    row = view.model_.rows[i]
    if not s or row.get("remote"):
        return
    yt, mix = _yt(), shell.win.mix
    c = col_rect(r)
    h = mix.an.head(str(row["t"].get("path", "")))
    p.save()
    p.setClipRect(r, Qt.ClipOperation.IntersectClip)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    mid = QRect(c.left(), r.top() + 18, c.width(), 20)
    if isinstance(h, tuple):
        bpm, cam, conf = h
        badge = QRectF(mid.right() - 35, mid.top() + 1, 36, 18)
        col = camelot_color(cam)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(badge, 9, 9)
        p.setFont(yt.ya_font(11, QFont.Weight.Bold))
        p.setPen(QColor("#101010") if cam[-1] == "B" else QColor("#ffffff"))
        p.drawText(badge, Qt.AlignmentFlag.AlignCenter, cam)
        p.setFont(yt.ya_font(12, QFont.Weight.DemiBold))
        p.setPen(QColor("#d6d6d6") if conf >= 0.25 else QColor(yt.MUTED))
        p.drawText(mid.adjusted(0, 0, -44, 0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   ("" if conf >= 0.25 else "≈") + f"{bpm:.0f}")
    else:
        p.setFont(yt.ya_font(11))
        p.setPen(QColor(yt.MUTED))
        p.drawText(mid, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "анализ…" if h == "wait" else "—")
    if not getattr(view, "filter_q", "") and not getattr(view, "_drag_on", False):
        for below in (False, True):
            pr = pair(view, i if below else i - 1)
            if pr is None:
                continue
            m = mix.mode(s, pr[0]["t"], pr[1]["t"])
            z = QRectF(_pill(r, below))
            acc = QColor(yt.YELLOW)
            col = acc if m == "custom" else QColor("#cfcfcf") if m == "auto" else QColor("#777777")
            p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), 120) if m == "custom" else QColor(255, 255, 255, 34), 1))
            p.setBrush(QColor("#262626"))
            p.drawRoundedRect(z.adjusted(.5, .5, -.5, -.5), 9.5, 9.5)
            draw_icon(p, QRectF(z.left() + 9, z.top() + 3, 14, 14), col, m == "off")
            p.setFont(yt.ya_font(11, QFont.Weight.DemiBold))
            p.setPen(col)
            p.drawText(z.adjusted(28, 0, -6, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, MODES.get(m, "Авто"))
    p.restore()


def click(view, i, pt, shell) -> bool:
    pr = pill_at(view, i, pt)
    if pr is None:
        return False
    open_editor(view, shell, pr)
    return True


def open_editor(view, shell, pr):
    import mix_editor
    mix_editor.open_for(shell.win, scope(view), pr[0]["t"], pr[1]["t"])


def pill_menu(view, i, pt, shell) -> bool:
    """Правая кнопка на переходе: быстро выключить или вернуть сведение этой пары."""
    pr = pill_at(view, i, pt)
    if pr is None:
        return False
    mix, s, (a, b) = shell.win.mix, scope(view), (pr[0]["t"], pr[1]["t"])
    now, spec = mix.mode(s, a, b), mix.spec(s, a, b) or {}
    m = QMenu(view)
    for k, text in (("auto", "Авто"), ("custom", "Своё"), ("off", "Без микса между этими треками")):
        act = m.addAction(text, lambda k=k: mix.set_mode(s, a, b, k))
        act.setCheckable(True)
        act.setChecked(k == now)
        if k == "custom" and not spec.get("curves"):
            act.setEnabled(False)
    m.addSeparator()
    m.addAction("Настроить переход…", lambda: open_editor(view, shell, pr))
    m.exec(view.viewport().mapToGlobal(pt))
    return True


def track_menu(menu: QMenu, view, t, shell):
    """Правки темпа — только в списке с включённым «Миксом»."""
    if not scope(view):
        return
    mix = shell.win.mix
    path = str(t.get("path", ""))
    h = mix.an.head(path)
    e = mix.an.edits.get(path) or {}
    sub = menu.addMenu("Темп и биты")
    ok = isinstance(h, tuple)

    def edit(**kw):
        mix.an.set_edit(path, **kw)
        mix._on_ready(path)

    def ask():
        v, good = QInputDialog.getDouble(shell.win, "Темп трека", "Ударов в минуту:", h[0], 40, 260, 2)
        if good:
            edit(bpm=round(v, 3), mult=None)
    double = (lambda k: edit(bpm=e["bpm"] * k)) if e.get("bpm") else (lambda k: edit(mult=float(e.get("mult", 1)) * k))
    for text, fn in ((f"×2  ({h[0] * 2:.0f})" if ok else "×2", lambda: double(2)),
                     (f"÷2  ({h[0] / 2:.0f})" if ok else "÷2", lambda: double(0.5)), ("Ввести BPM…", ask),
                     ("Первая доля — на бит позже", lambda: edit(shift=(int(e.get("shift", 0)) + 1) % 4)),
                     ("Первая доля — на бит раньше", lambda: edit(shift=(int(e.get("shift", 0)) + 3) % 4))):
        sub.addAction(text, fn).setEnabled(ok)
    sub.addSeparator()
    sub.addAction("Вернуть как определил анализ", lambda: edit(bpm=None, mult=None, shift=None)).setEnabled(bool(e))
    sub.addAction("Проанализировать заново", lambda: (mix.an.request([path], urgent=True, again=True), mix.changed.emit()))


# ── шапка страницы ────────────────────────────────────────────────────────

class MixBar(QFrame):
    """Полоска под шапкой, пока «Микс» включён: ход анализа, умный порядок, экспорт."""

    def __init__(self, shell):
        super().__init__()
        yt = _yt()
        self.shell, self.scope = shell, ""
        self.setObjectName("YaMixBar")
        self.setStyleSheet("QFrame#YaMixBar{background:rgba(255,255,255,12);border-radius:12px;}")
        from ya_fit import FitRow
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 5, 6, 5)
        h.setSpacing(10)
        self.lbl = QLabel("")
        self.lbl.setObjectName("YaSub")
        h.addWidget(self.lbl)

        def btn(text, ic, tip, fn):
            b = QPushButton("  " + text)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setIcon(yt.ya_icon(ic, 16, "#d0d0d0"))
            b.setToolTip(tip)
            b.clicked.connect(fn)
            return b
        self.b_stop = btn("Остановить", "close", "Остановить анализ треков", self._stop)
        self.b_go = btn("Продолжить анализ", "play", "Разобрать оставшиеся треки", self._go)
        self.b_order = btn("Умный порядок", "queue", "Расставить треки так, чтобы соседи подходили по темпу и тональности", self._order)
        self.b_export = btn("Экспорт микса", "download", "Сохранить весь микс одним файлом WAV или FLAC", self._export)
        h.addStretch(1)
        self.row = FitRow([(self.b_stop, 3), (self.b_go, 3), (self.b_order, 2), (self.b_export, 1)], 8)
        h.addWidget(self.row, 4)
        self.hide()

    def rows(self):
        return [r for r in self.shell.pp_list.model_.rows if not r.get("remote")]

    def refresh(self):
        s = scope(self.shell.pp_list)
        self.setVisible(bool(s))
        if not s:
            return
        an = self.shell.win.mix.an
        rows = self.rows()
        left = sum(1 for r in rows if an.head(str(r["t"].get("path", ""))) in (None, "wait"))
        busy = an.pending()
        self.lbl.setText(f"Анализ треков: {len(rows) - left} из {len(rows)}" if left else "Треки готовы к миксу")
        self.b_stop.setVisible(bool(left and busy))
        self.b_go.setVisible(bool(left and not busy))
        self.b_order.setVisible(self.shell._pl_kind == "playlist" and self.shell._pl_name not in _yt().AUTO_PLAYLISTS)
        self.b_order.setEnabled(not left and len(rows) > 2)
        self.b_export.setEnabled(not left and len(rows) > 1)

    def _stop(self):
        self.shell.win.mix.an.cancel()
        self.shell.win.mix.changed.emit()

    def _go(self):
        self.shell.win.mix.analyze([r["t"] for r in self.rows()])
        self.shell.win.mix.changed.emit()

    def _order(self):
        import mix_extra
        mix_extra.smart_order(self.shell, self.shell._pl_name)

    def _export(self):
        import mix_extra
        mix_extra.export(self.shell.win, scope(self.shell.pp_list), [r["t"] for r in self.rows()],
                         self.shell.pp_name.text())


def make_button(shell) -> QPushButton:
    b = QPushButton("  Микс")
    b.setObjectName("YaMix")
    b.setCheckable(True)
    b.setMinimumHeight(40)
    b.setIcon(icon(18, "#ffffff"))
    b.setToolTip("Плавно сводить треки этого списка один в другой, как диджей")
    b.clicked.connect(lambda on: toggle(shell, on))
    shell.win.mix.changed.connect(lambda: refresh(shell))
    return b


def _key(shell, make=False) -> str:
    mix = shell.win.mix
    if shell._pl_kind == "album":
        return mix.album_scope(((shell._albums or {}).get(shell._pl_name) or {}).get("name", ""))
    if shell._pl_kind != "playlist" or shell._pl_name not in shell.win.playlists:
        return ""
    return mix.make_scope(shell._pl_name) if make else mix.scope_of(shell._pl_name)


def toggle(shell, on):
    s = _key(shell, True)
    if s:
        pl = shell.win.playlists.get(shell._pl_name) if shell._pl_kind == "playlist" else None
        tracks = pl["tracks"] if pl else [r["t"] for r in shell.pp_list.model_.rows if not r.get("remote")]
        shell.win.mix.set_on(s, on, tracks)
    refresh(shell)


def opened(shell):
    """Открыли плейлист / альбом: кнопка и список — по сохранённому состоянию."""
    mix = shell.win.mix
    s = _key(shell)
    shell.pp_mix.setVisible(shell._pl_kind in ("album", "playlist") and shell._pl_name != _yt().WAVE_PL
                            and shell.pp_list.model_.rowCount() > 0)
    if s and mix.is_on(s) and mix.available() and mix._an is None:
        mix.analyze([r["t"] for r in shell.pp_list.model_.rows if not r.get("remote")])
    refresh(shell)


def refresh(shell):
    try:
        s = _key(shell)
        on = bool(s) and shell.win.mix.is_on(s) and shell.win.mix.available()
        shell.pp_mix.setChecked(on)
        shell.pp_mix.setIcon(icon(18, "#000000" if on else "#ffffff"))
        shell.pp_mix.setStyleSheet(f"QPushButton{{background:{_yt().YELLOW};color:#000000;}}" if on else "")
        shell.pp_list.mix_scope = s if on else ""
        shell.pp_mixbar.refresh()
        shell.pp_list.viewport().update()
    except RuntimeError:
        pass                                                   # окно уже закрывается
