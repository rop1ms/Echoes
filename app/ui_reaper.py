# ui_reaper.py
"""
Убирать за собой закрытые меню и диалоги.

QMenu(окно) и QDialog(окно) после закрытия остаются детьми окна до выхода из плеера: каждый правый клик
и каждый вопрос добавляли ещё один скрытый виджет. dispose_later() удаляет такой виджет через пару секунд,
но только если на него больше никто в Python не ссылается: меню, которое хранят для повторного показа
(поле, замыкание), и диалог, которого ждёт фоновая работа, остаются жить как раньше.
"""
from __future__ import annotations

import sys

from PyQt6 import sip
from PyQt6.QtCore import QTimer

DELAY_MS = 3000
_base: dict = {}                                               # тип Qt → число ссылок у «ничейного» виджета
_wait: list = []


def _refs(box) -> int:
    return sys.getrefcount(box[0])


def _baseline(cls) -> int:
    """Сколько ссылок у виджета с родителем, о котором в Python все забыли (считаем так же, как потом)."""
    n = _base.get(cls)
    if n is None:
        from PyQt6.QtWidgets import QWidget
        parent = QWidget()
        n = _base[cls] = _refs([cls(parent)])
        sip.delete(parent)
    return n


def dispose_later(w, ms: int = DELAY_MS):
    from PyQt6.QtWidgets import QDialog, QMenu
    cls = QMenu if isinstance(w, QMenu) else QDialog if isinstance(w, QDialog) else None
    if cls is None or any(b[0] is w for b in _wait):
        return
    _wait.append([w])
    del w
    QTimer.singleShot(int(ms), _sweep)


def _sweep():
    from PyQt6.QtWidgets import QDialog, QMenu
    for box in list(_wait):
        try:
            if sip.isdeleted(box[0]):
                _wait.remove(box)
                continue
            if box[0].isVisible():
                continue                                       # показали снова — посмотрим после закрытия
            _wait.remove(box)
            if box[0].parent() is not None and _refs(box) <= _baseline(QMenu if isinstance(box[0], QMenu) else QDialog):
                box[0].deleteLater()
        except (RuntimeError, ValueError):
            pass
