# ya_fit.py
"""
Ряд кнопок, который не режет подписи: когда места мало, второстепенные кнопки по одной сворачиваются до значка
(подпись — в подсказке), а когда место появляется — разворачиваются обратно.
"""
from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, QSize, Qt
from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QSizePolicy, QWidget


class FitHead(QObject):
    """Шапка «обложка + подписи + кнопки»: в узком окне ряд кнопок переезжает под обложку, на всю ширину."""

    def __init__(self, page, row, wide, narrow, width=700, on_change=None):
        super().__init__(page)
        self.page, self.row, self.wide, self.narrow, self.limit, self.now = page, row, wide, narrow, width, None
        self.on_change = on_change
        page.installEventFilter(self)
        self.place()

    def place(self):
        small = self.page.width() < self.limit
        if small != self.now:
            self.now = small
            (self.wide if small else self.narrow)[0].removeWidget(self.row)
            lay, at = self.narrow if small else self.wide
            lay.insertWidget(at, self.row)
            if self.on_change is not None:
                self.on_change(small)

    def eventFilter(self, _o, ev):
        if ev.type() == QEvent.Type.Resize:
            self.place()
        return False


class FitRow(QWidget):
    """buttons — [(кнопка, важность)]: сначала сворачиваются кнопки с меньшей важностью; None — не сворачивать."""

    def __init__(self, buttons=(), spacing=10, parent=None):
        super().__init__(parent)
        self.setObjectName("YaPageInner")
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(spacing)
        self.lay.setSizeConstraint(QHBoxLayout.SizeConstraint.SetNoConstraint)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._b, self._busy, self._w = [], False, {}
        for b, rank in buttons:
            self.add(b, rank)
        self.lay.addStretch(1)

    def add(self, b: QPushButton, rank=1):
        if self.lay.count() and self.lay.itemAt(self.lay.count() - 1).spacerItem():
            self.lay.insertWidget(self.lay.count() - 1, b, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            self.lay.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
        self._b.append([b, rank, b.text(), b.toolTip(), False])   # кнопка, важность, подпись, подсказка, свёрнута

    def _width(self, e, small) -> int:
        b, text = e[0], "" if small else e[2]
        key = (id(b), text, b.font().key(), b.icon().isNull())
        if key not in self._w:
            now = b.text()
            if now != text:
                b.setText(text)
            b.ensurePolished()
            self._w[key] = b.sizeHint().expandedTo(b.minimumSize()).boundedTo(b.maximumSize()).width()
            if now != text:
                b.setText(now)
        return self._w[key]

    def fit(self):
        if self._busy:
            return
        self._busy = True
        try:
            for e in self._b:
                if e[0].text().strip() and e[0].text() != e[2]:   # подпись сменили снаружи (сортировка)
                    e[2], e[4] = e[0].text(), False
                elif e[4] and e[0].toolTip() not in (e[3], e[3] or e[2].strip()):
                    e[3] = e[0].toolTip()
            vis = [e for e in self._b if not e[0].isHidden()]
            room = self.width() - self.lay.spacing() * max(0, len(vis) - 1)
            small = {id(e): False for e in vis}
            total = sum(self._width(e, False) for e in vis)
            order = sorted((e for e in vis if e[1] is not None and e[2].strip() and not e[0].icon().isNull()),
                           key=lambda e: (e[1], -vis.index(e)))
            for e in order:
                if total <= room:
                    break
                total += self._width(e, True) - self._width(e, False)
                small[id(e)] = True
            for e in vis:
                s = small[id(e)]
                if s != e[4] or (s and e[0].text()):
                    e[4] = s
                    e[0].setText("" if s else e[2])
                    e[0].setToolTip((e[3] or e[2].strip()) if s else e[3])
        finally:
            self._busy = False
        self.updateGeometry()

    def sizeHint(self):
        h = max((e[0].sizeHint().expandedTo(e[0].minimumSize()).height() for e in self._b if not e[0].isHidden()),
                default=0)
        return QSize(200, h)

    def minimumSizeHint(self):
        return QSize(60, self.sizeHint().height())

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.fit()

    def showEvent(self, ev):
        super().showEvent(ev)
        self.fit()

    def event(self, ev):
        r = super().event(ev)
        if ev.type() == QEvent.Type.LayoutRequest and not self._busy:
            self.fit()
        elif ev.type() == QEvent.Type.StyleChange:
            self._w.clear()
        return r
