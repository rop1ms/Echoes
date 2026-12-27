# mem_trim.py
"""
Возврат памяти системе.

Освобождённая память (закрыли конструктор, сменили тему, отыграл анализ трека) остаётся
у процесса: куча Windows держит пустые страницы, а «рабочий набор» — страницы, к которым
давно не обращались. Диспетчер задач показывает это как занятую плеером память.

trim() собирает освобождённые объекты и уплотняет кучу. Принудительное урезание
рабочего набора выключено по умолчанию: оно может вызывать page faults и мешать звуку.
Вызывается после тяжёлых действий, при сворачивании окна и вскоре после запуска.
"""
from __future__ import annotations

import ctypes
import gc
import sys

from PyQt6.QtCore import QEvent, QObject, Qt, QTimer

_pending = {"t": None}


def trim(working_set: bool = False):
    # Полная сборка обходит ВСЕ объекты плеера (сотни тысяч) — это 40–50 мс остановки интерфейса, и Python
    # время от времени запускает её сам, посреди прокрутки или анимации. После уборки «замораживаем» выжившее
    # (интерфейс, коллекция, кэши): автоматические сборки обходят только новое и занимают единицы мс.
    # Замороженное не теряется: перед каждой уборкой здесь оно размораживается и проверяется целиком.
    gc.unfreeze()
    gc.collect()
    gc.freeze()
    if not sys.platform.startswith("win"):
        return
    try:
        k32 = ctypes.windll.kernel32
        k32.GetProcessHeap.restype = ctypes.c_void_p
        k32.HeapCompact.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.HeapCompact.restype = ctypes.c_size_t
        k32.HeapCompact(k32.GetProcessHeap(), 0)          # пустые страницы основной кучи — системе
        if working_set:
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.SetProcessWorkingSetSize.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
            minus1 = ctypes.c_size_t(-1).value
            k32.SetProcessWorkingSetSize(k32.GetCurrentProcess(), minus1, minus1)
    except Exception as e:                                # noqa: BLE001
        print("[mem]", e)


def trim_later(ms: int = 2500):
    """Отложенный trim: серия действий (несколько смен темы подряд) даёт один вызов."""
    t = _pending["t"]
    if t is None:
        t = QTimer()
        t.setSingleShot(True)
        t.timeout.connect(trim)
        _pending["t"] = t
    t.start(int(ms))


BACK_FIRST_MS = 6000                                          # свернули — через столько отдать память
BACK_EVERY_MS = 60000                                         # и проверять, пока окна нет на экране
IDLE_MS = 60000                                               # минуту работают в другой программе
IDLE_LIMIT = 260 * 2 ** 20
BACK_LIMIT = 190 * 2 ** 20                                    # больше стольких МБ в фоне — отдать ещё раз


class _Watcher(QObject):
    """Окна нет на экране (свёрнуто или в трее): кэши картинок не нужны, а страницы памяти, к которым никто
    не обращается, отдаются Windows. Звук играет в своём потоке и берёт только своё — счётчик срывов при этом
    не растёт (qa/probe_background.py). Окно вернули — нужное подтягивается обратно само."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.t = QTimer(self)
        self.t.setSingleShot(True)
        self.t.timeout.connect(self.tick)
        self.first = True
        win.installEventFilter(self)
        from PyQt6.QtWidgets import QApplication
        self.idle = QTimer(self)                              # окно видно, но работают в другой программе
        self.idle.setSingleShot(True)
        self.idle.setInterval(IDLE_MS)
        self.idle.timeout.connect(self.rest)
        QApplication.instance().applicationStateChanged.connect(
            lambda s: self.idle.stop() if s == Qt.ApplicationState.ApplicationActive else self.idle.start())

    def rest(self):
        try:
            import performance
            if not self.away() and performance.memory_usage()[0] > IDLE_LIMIT:
                trim(working_set=True)
        except Exception as e:                                # noqa: BLE001
            print("[mem] idle:", e)

    def away(self) -> bool:
        return not self.win.isVisible() or self.win.isMinimized()

    def eventFilter(self, obj, ev):
        if obj is self.win and ev.type() in (QEvent.Type.WindowStateChange, QEvent.Type.Hide, QEvent.Type.Show):
            if self.away():
                self.first = True
                self.t.start(BACK_FIRST_MS)
            else:
                self.t.stop()
        return False

    def tick(self):
        if not self.away():
            return
        try:
            import performance
            if self.first:
                self.first = False
                performance.clear_caches(self.win)
                trim(working_set=True)
            elif performance.memory_usage()[0] > BACK_LIMIT:
                trim(working_set=True)
        except Exception as e:                                # noqa: BLE001
            print("[mem] background:", e)
        self.t.start(BACK_EVERY_MS)


def install(win):
    _Watcher(win)
    trim_later(20000)                                     # после запуска: инициализация больше не нужна
