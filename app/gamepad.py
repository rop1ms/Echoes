# gamepad.py
"""
Геймпад управляет плеером: сочетания («L3 + вправо»), удержание, дополнительные кнопки (R4/L4/PR/PL).

Источник нажатий — SDL3.dll рядом с плеером (видит и дополнительные кнопки, и контроллеры PlayStation, Nintendo,
8BitDo), а без неё — встроенный в Windows XInput (обычные кнопки Xbox-геймпадов).

Три набора, как у клавиш: win — окно ECHOES активно, any — другая программа, game — впереди игра. Нажатие видит
и сама игра: спрятать его от неё нельзя, поэтому в набор «В играх» просятся сочетания, а не одиночные кнопки.
Опрос идёт, только когда он нужен: назначено хоть одно сочетание или открыта карточка в настройках.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from pathlib import Path

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication

SETS = ("win", "any", "game")
POLL_MS = 16
FIND_MS = 2000                                                 # геймпада нет — искать его так часто
HOLD_S = 0.6                                                   # «удержание»
REPEAT_FIRST_S, REPEAT_S = 0.45, 0.14                          # громкость при удержании меняется дальше
REPEAT = {"vol_up", "vol_down"}
STICK_ON, STICK_OFF, TRIGGER_ON, TRIGGER_OFF = 0.65, 0.45, 0.5, 0.3

SDL_BUTTONS = ("A", "B", "X", "Y", "BACK", "GUIDE", "START", "L3", "R3", "LB", "RB", "UP", "DOWN", "LEFT", "RIGHT",
               "MISC1", "RP1", "LP1", "RP2", "LP2", "TOUCH", "MISC2", "MISC3", "MISC4", "MISC5", "MISC6")
XI_BUTTONS = ((0x1000, "A"), (0x2000, "B"), (0x4000, "X"), (0x8000, "Y"), (0x20, "BACK"), (0x10, "START"),
              (0x40, "L3"), (0x80, "R3"), (0x100, "LB"), (0x200, "RB"), (1, "UP"), (2, "DOWN"), (4, "LEFT"),
              (8, "RIGHT"))
ORDER = ("GUIDE", "BACK", "START", "LT", "RT", "LB", "RB", "L3", "R3", "LP1", "RP1", "LP2", "RP2", "TOUCH",
         "MISC1", "MISC2", "MISC3", "MISC4", "MISC5", "MISC6", "A", "B", "X", "Y", "UP", "DOWN", "LEFT", "RIGHT",
         "LS_UP", "LS_DOWN", "LS_LEFT", "LS_RIGHT", "RS_UP", "RS_DOWN", "RS_LEFT", "RS_RIGHT")
NAMES = {"BACK": "View", "START": "Menu", "GUIDE": "Home", "UP": "↑", "DOWN": "↓", "LEFT": "←", "RIGHT": "→",
         "LS_UP": "L↑", "LS_DOWN": "L↓", "LS_LEFT": "L←", "LS_RIGHT": "L→",
         "RS_UP": "R↑", "RS_DOWN": "R↓", "RS_LEFT": "R←", "RS_RIGHT": "R→",
         "RP1": "R4", "LP1": "L4", "RP2": "R5", "LP2": "L5", "TOUCH": "Touchpad", "MISC1": "Share"}
NAMES_PS = {"A": "✕", "B": "○", "X": "□", "Y": "△", "LB": "L1", "RB": "R1", "LT": "L2", "RT": "R2", "BACK": "Create",
            "START": "Options", "GUIDE": "PS", "MISC1": "Mic"}
NAMES_8BITDO = {"RP2": "PR", "LP2": "PL", "BACK": "−", "START": "+"}     # Ultimate 2 / Pro 3: L4, R4, PL, PR


# ══════════════════════════ запись сочетаний ══════════════════════════ #

def pack(keys, hold=False) -> str:
    known = [k for k in ORDER if k in keys]
    return ("hold:" if hold else "") + "+".join(known) if known else ""


def unpack(text) -> tuple[frozenset, bool]:
    text = str(text or "")
    hold = text.startswith("hold:")
    return frozenset(k for k in text[5 if hold else 0:].split("+") if k in ORDER), hold


def pretty(text, kind="") -> str:
    keys, hold = unpack(text)
    names = dict(NAMES, **{"ps": NAMES_PS, "8bitdo": NAMES_8BITDO}.get(kind, {}))
    out = " + ".join(names.get(k, k) for k in ORDER if k in keys)
    return f"{out} (держать)" if hold and out else out


PRESET = {"next": "L3+RIGHT", "prev": "L3+LEFT", "vol_up": "L3+UP", "vol_down": "L3+DOWN",
          "play_pause": "L3+A", "like": "L3+Y"}


# ══════════════════════════ источники нажатий ══════════════════════════ #

def _axes(raw: dict, held: set) -> set:
    """Стики и курки → «кнопки». Порог отпускания ниже порога нажатия: на границе не дребезжит."""
    out = set()
    for name, v, on, off in ((k, v, TRIGGER_ON, TRIGGER_OFF) for k, v in raw.items() if k in ("LT", "RT")):
        if v >= (off if name in held else on):
            out.add(name)
    for s in ("LS", "RS"):
        x, y = raw.get(s, (0.0, 0.0))                          # y вниз — плюс
        # диагональ не даёт двух направлений сразу: берём то, куда отклонили сильнее
        main = ("RIGHT" if x > 0 else "LEFT", abs(x)) if abs(x) >= abs(y) else ("DOWN" if y > 0 else "UP", abs(y))
        name = f"{s}_{main[0]}"
        if main[1] >= (STICK_OFF if name in held else STICK_ON):
            out.add(name)
    return out


class XInputPads:
    extra = False

    class _State(ctypes.Structure):
        _fields_ = [("packet", ctypes.c_uint32), ("buttons", ctypes.c_uint16), ("lt", ctypes.c_uint8),
                    ("rt", ctypes.c_uint8), ("lx", ctypes.c_int16), ("ly", ctypes.c_int16),
                    ("rx", ctypes.c_int16), ("ry", ctypes.c_int16)]

    def __init__(self):
        self.lib = ctypes.WinDLL("xinput1_4.dll")
        self.lib.XInputGetState.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        self.lib.XInputGetState.restype = ctypes.c_uint32
        self.slots, self.held = [], {}

    def _get(self, i):
        st = self._State()
        return st if self.lib.XInputGetState(i, ctypes.byref(st)) == 0 else None

    def find(self):
        self.slots = [i for i in range(4) if self._get(i) is not None]

    def connected(self) -> bool:
        return bool(self.slots)

    def info(self) -> tuple[str, str]:
        return ("Геймпад Xbox (XInput)", "") if self.slots else ("", "")

    def read(self) -> set:
        out = set()
        for i in list(self.slots):
            st = self._get(i)
            if st is None:
                self.slots.remove(i)
                self.held.pop(i, None)
                continue
            now = {name for bit, name in XI_BUTTONS if st.buttons & bit}
            now |= _axes({"LT": st.lt / 255, "RT": st.rt / 255, "LS": (st.lx / 32767, -st.ly / 32767),
                          "RS": (st.rx / 32767, -st.ry / 32767)}, self.held.get(i, set()))
            self.held[i] = now
            out |= now
        return out

    def close(self):
        self.slots = []


class SDLPads:
    extra = True
    INIT_GAMEPAD = 0x2000

    def __init__(self, path):
        lib = self.lib = ctypes.CDLL(str(path))
        p, i, u, b = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32, ctypes.c_bool
        for name, res, args in (
                ("SDL_SetHint", b, [ctypes.c_char_p, ctypes.c_char_p]), ("SDL_InitSubSystem", b, [u]),
                ("SDL_QuitSubSystem", None, [u]), ("SDL_GetGamepads", p, [ctypes.POINTER(i)]), ("SDL_free", None, [p]),
                ("SDL_OpenGamepad", p, [u]), ("SDL_CloseGamepad", None, [p]), ("SDL_GamepadConnected", b, [p]),
                ("SDL_GetGamepadName", ctypes.c_char_p, [p]), ("SDL_GetGamepadType", i, [p]),
                ("SDL_GetGamepadVendor", ctypes.c_uint16, [p]), ("SDL_GetGamepadButton", b, [p, i]),
                ("SDL_GetGamepadAxis", ctypes.c_int16, [p, i]), ("SDL_UpdateGamepads", None, []),
                ("SDL_GetError", ctypes.c_char_p, [])):
            f = getattr(lib, name)
            f.restype, f.argtypes = res, args
        lib.SDL_SetHint(b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", b"1")     # плеер свёрнут, впереди игра
        lib.SDL_SetHint(b"SDL_NO_SIGNAL_HANDLERS", b"1")
        if not lib.SDL_InitSubSystem(self.INIT_GAMEPAD):
            raise OSError((lib.SDL_GetError() or b"").decode("utf-8", "replace"))
        self.pads, self.held = {}, {}

    def find(self):
        lib = self.lib
        lib.SDL_UpdateGamepads()
        n = ctypes.c_int(0)
        arr = lib.SDL_GetGamepads(ctypes.byref(n))
        ids = [ctypes.cast(arr, ctypes.POINTER(ctypes.c_uint32))[k] for k in range(n.value)] if arr else []
        if arr:
            lib.SDL_free(arr)
        for k in ids:
            if k not in self.pads:
                h = lib.SDL_OpenGamepad(k)
                if h:
                    self.pads[k] = h
        for k in [k for k in self.pads if k not in ids]:
            self._drop(k)

    def _drop(self, k):
        self.lib.SDL_CloseGamepad(self.pads.pop(k))
        self.held.pop(k, None)

    def connected(self) -> bool:
        return bool(self.pads)

    def info(self) -> tuple[str, str]:
        for h in self.pads.values():
            name = (self.lib.SDL_GetGamepadName(h) or b"").decode("utf-8", "replace") or "Геймпад"
            if self.lib.SDL_GetGamepadVendor(h) == 0x2DC8:
                return name, "8bitdo"
            return name, "ps" if self.lib.SDL_GetGamepadType(h) in (4, 5, 6) else ""
        return "", ""

    def read(self) -> set:
        lib, out = self.lib, set()
        if self.pads:
            lib.SDL_UpdateGamepads()
        for k, h in list(self.pads.items()):
            if not lib.SDL_GamepadConnected(h):
                self._drop(k)
                continue
            now = {name for i, name in enumerate(SDL_BUTTONS) if lib.SDL_GetGamepadButton(h, i)}
            ax = [lib.SDL_GetGamepadAxis(h, i) / 32767 for i in range(6)]
            now |= _axes({"LS": (ax[0], ax[1]), "RS": (ax[2], ax[3]), "LT": ax[4], "RT": ax[5]},
                         self.held.get(k, set()))
            self.held[k] = now
            out |= now
        return out

    def close(self):
        for k in list(self.pads):
            self._drop(k)
        self.lib.SDL_QuitSubSystem(self.INIT_GAMEPAD)


def sdl_path() -> Path:
    return Path(__file__).resolve().parent / "SDL3.dll"


def open_source():
    if not sys.platform.startswith("win"):
        return None
    p = sdl_path()
    if p.is_file():
        try:
            return SDLPads(p)
        except (OSError, AttributeError) as e:
            print("[gamepad] SDL3:", e)
    try:
        return XInputPads()
    except (OSError, AttributeError) as e:
        print("[gamepad] XInput:", e)
    return None


# ══════════════════════════ распознавание сочетаний ══════════════════════════ #

class Chords:
    """Поток нажатых кнопок → действия. Без Qt и без часов: время передают снаружи (так и проверяется).

    • срабатывает самое длинное подходящее сочетание, в которое входит только что нажатая кнопка;
    • если сочетание — часть более длинного («L3» и «L3 + →») или на нём же висит удержание, оно ждёт
      отпускания: иначе короткое срабатывало бы всякий раз, когда нажимают длинное."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.now = frozenset()
        self.wait = None                                       # (сочетание, действие) — сработает при отпускании
        self.hold = None                                       # (сочетание, действие, когда)
        self.rep = None                                        # [сочетание, действие, когда следующий раз]

    def feed(self, now, binds: dict, t: float) -> list:
        """binds: {действие: запись сочетания}. Возвращает список действий, которые пора выполнить."""
        now = frozenset(now)
        new, gone = now - self.now, self.now - now
        self.now = now
        out = []
        if self.rep and not self.rep[0] <= now:
            self.rep = None
        if self.hold and not self.hold[0] <= now:
            self.hold = None
        if self.wait and gone & self.wait[0]:
            out.append(self.wait[1])
            self.wait = None
        if new:
            table = [(keys, hold, act) for act, (keys, hold) in ((a, unpack(v)) for a, v in binds.items()) if keys]
            fit = [x for x in table if x[0] <= now and x[0] & new]
            if fit:
                size = max(len(x[0]) for x in fit)
                self.wait = self.hold = None                   # собрали более длинное — короткое не нужно
                keys = next(x[0] for x in fit if len(x[0]) == size)
                tap = next((a for k, h, a in fit if k == keys and not h), None)
                held = next((a for k, h, a in fit if k == keys and h), None)
                if held:
                    self.hold = (keys, held, t + HOLD_S)
                if tap:
                    if held or any(keys < x[0] for x in table):
                        self.wait = (keys, tap)
                    else:
                        out.append(tap)
                        self.rep = [keys, tap, t + REPEAT_FIRST_S] if tap in REPEAT else None
        if self.hold and t >= self.hold[2]:
            out.append(self.hold[1])
            self.hold = self.wait = None
        if self.rep and t >= self.rep[2]:
            out.append(self.rep[1])
            self.rep[2] = t + REPEAT_S
        return out


class Learn:
    """«Назначить»: запоминает всё, что было нажато вместе; отпустили — готово. Держали дольше HOLD_S — удержание."""

    def __init__(self, now=()):
        self.skip = set(now)                                   # уже нажатое до начала не считается
        self.keys, self.t, self.full = set(), 0.0, False

    def feed(self, now, t):
        self.skip &= set(now)
        now = set(now) - self.skip
        if now - self.keys:
            self.keys |= now
            self.t = t                                         # отсчёт удержания — от последней добавленной кнопки
        if self.keys and now >= self.keys and t - self.t >= HOLD_S + .2:
            self.full = True
        return pack(self.keys, self.full) if self.keys and not now else None

    def text(self) -> str:
        return pack(self.keys, self.full)


# ══════════════════════════ связь с плеером ══════════════════════════ #

def binds(win, which) -> dict:
    d = win.settings.get("pad_binds")
    d = d.get(which) if isinstance(d, dict) else None
    return {k: v for k, v in d.items() if isinstance(v, str) and v} if isinstance(d, dict) else {}


def context(win) -> str:
    """Какой набор сейчас действует."""
    if QApplication.applicationState() == Qt.ApplicationState.ApplicationActive:
        return "win"
    try:
        import game_mode
        info = game_mode.foreground()
        if info and game_mode.is_game(*info):
            return "game"
    except Exception:                                          # noqa: BLE001
        pass
    return "any"


class Pads(QObject):
    """Геймпад слушает свой поток: запуск SDL3 — полсекунды, а окно в это время не должно замирать. Все вызовы
    SDL — только из этого потока. Окну он сообщает лишь об изменениях, поэтому в покое оно ничего не делает."""
    state = pyqtSignal(str, str, str)                          # имя геймпада, вид, что нажато — для карточки
    learned = pyqtSignal(str)
    _raw = pyqtSignal(object, str, str)

    def __init__(self, win, source=None):
        super().__init__(win)
        self.win, self.src = win, source
        self.chords, self.learn, self.watch = Chords(), None, 0
        self.keys, self.who, self._which = frozenset(), ("", ""), "win"
        self._go, self._quit, self._th = threading.Event(), False, None
        self.t = QTimer(self)                                  # удержание и повтор: идёт, только пока что-то нажато
        self.t.setInterval(POLL_MS)
        self.t.timeout.connect(self.tick)
        self._raw.connect(self._changed)
        self.refresh()

    def needed(self) -> bool:
        return bool(self.watch or self.learn or any(binds(self.win, s) for s in SETS))

    def listening(self) -> bool:
        return self._go.is_set()

    def refresh(self):
        """Назначения или карточка настроек изменились: включить или выключить опрос."""
        if self.needed() and not self._quit:
            self._go.set()
            if self._th is None:
                self._th = threading.Thread(target=self._listen, name="gamepad", daemon=True)
                self._th.start()
        else:
            self._go.clear()
            self.t.stop()
            self.keys = frozenset()
            self.chords.reset()

    def _listen(self):
        sent, find = None, 0.0
        while not self._quit:
            if not self._go.is_set():
                sent = None
                self._go.wait()
                continue
            try:
                if self.src is None:
                    self.src = open_source()
                    if self.src is None:
                        return
                src, t = self.src, time.monotonic()
                if t >= find:                                  # подключили или отключили геймпад
                    find = t + FIND_MS / 1000
                    src.find()
                here = src.connected()
                now = frozenset(src.read()) if here else frozenset()
                msg = (now, *src.info())
                if msg != sent:
                    sent = msg
                    self._raw.emit(*msg)
            except RuntimeError:                               # окно закрыто раньше потока
                break
            except Exception as e:                             # noqa: BLE001
                print("[gamepad]", e)
                time.sleep(2)
                continue
            time.sleep(POLL_MS / 1000 if here else FIND_MS / 4000)
        if self.src is not None:
            try:
                self.src.close()
            except Exception:                                  # noqa: BLE001
                pass

    def start_learn(self):
        self.learn = Learn(self.keys)
        self.refresh()

    def stop_learn(self):
        self.learn = None
        self.chords.reset()
        self.chords.now = self.keys                            # ещё нажатое не считается новым нажатием
        self.refresh()

    def show_state(self):
        if self.watch:
            keys = self.learn.text() if self.learn and self.learn.keys else pack(self.keys)
            self.state.emit(*self.who, keys)

    def _changed(self, now, name, kind):
        if not self._go.is_set():
            return
        self.keys, self.who = now, (name, kind)
        if now - self.chords.now and self.learn is None:
            which = context(self.win)
            if which != self._which:
                self._which = which
                self.chords.wait = self.chords.hold = self.chords.rep = None
        self.tick()
        self.show_state()
        if now:
            self.t.start()
        else:
            self.t.stop()

    def tick(self):
        t = time.monotonic()
        if self.learn is not None:
            full = self.learn.full
            got = self.learn.feed(self.keys, t)
            if self.learn.full != full:
                self.show_state()
            if got:
                self.stop_learn()
                self.learned.emit(got)
            return
        for act in self.chords.feed(self.keys, binds(self.win, self._which), t):
            self.fire(act)

    def fire(self, act):
        import player_prefs
        player_prefs._do(self.win, act)

    def close(self):
        self._quit = True
        self._go.set()
        self.t.stop()
        if self._th is not None:
            self._th.join(1.5)


def get(win) -> Pads:
    p = win.__dict__.get("_pads")
    if p is None:
        p = win._pads = Pads(win)
        QApplication.instance().aboutToQuit.connect(p.close)
    return p


# ══════════════════════════ карточка в настройках ══════════════════════════ #

def settings_card(win):
    from PyQt6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout
    from echo_glass import GlassFrame, glass_controls_qss
    import player_prefs
    pads = get(win)

    class Card(GlassFrame):
        on = False

        def showEvent(self, ev):
            super().showEvent(ev)
            if not self.on:
                self.on = True
                pads.watch += 1
                pads.refresh()
                pads.show_state()

        def hideEvent(self, ev):
            super().hideEvent(ev)
            if self.on:
                self.on = False
                pads.watch -= 1
                cancel()
                pads.refresh()

    card = Card(radius=16)
    card.setMaximumWidth(800)
    card.setStyleSheet("QLabel{color:#edf3fb;background:transparent;}"
                       "QLabel#YaSub{color:#a8b5c6;} QLabel#Col{color:#a8b5c6;font-weight:700;}"
                       "QPushButton{border-radius:10px;padding:6px 10px;}" + glass_controls_qss())
    v = QVBoxLayout(card)
    v.setContentsMargins(18, 16, 18, 16)
    title = QLabel("Геймпад")
    title.setStyleSheet("font-size:15px;font-weight:700;background:transparent;")
    v.addWidget(title)
    sub = QLabel("Нажмите поле, затем кнопки на геймпаде — хоть одну, хоть несколько вместе. Подержите дольше — "
                 "назначится удержание. «В играх» действует, пока впереди игра: она тоже видит эти нажатия, "
                 "поэтому берите сочетания, которые в ней ничего не делают.")
    sub.setObjectName("YaSub")
    sub.setWordWrap(True)
    v.addWidget(sub)
    live = QLabel("Геймпад не подключён")
    live.setObjectName("Col")
    v.addWidget(live)
    g = QGridLayout()
    g.setHorizontalSpacing(6)
    g.setVerticalSpacing(6)
    for c, text in ((1, "В ECHOES"), (3, "Везде"), (5, "В играх")):
        h = QLabel(text)
        h.setObjectName("Col")
        g.addWidget(h, 0, c)
    note = QLabel("")
    note.setObjectName("YaSub")
    note.setWordWrap(True)
    cells, st = {}, {"cell": None, "kind": ""}

    def draw():
        for (which, act), b in cells.items():
            if st["cell"] == (which, act):
                b.setText("Нажмите кнопки…")
            else:
                b.setText(pretty(binds(win, which).get(act), st["kind"]) or "Назначить")

    def store(which, act, text):
        d = win.settings.get("pad_binds")
        d = {s: dict((d or {}).get(s) or {}) for s in SETS} if isinstance(d, dict) else {s: {} for s in SETS}
        moved = ""
        if text:
            for k in [k for k, x in d[which].items() if x == text and k != act]:
                del d[which][k]                                # одно сочетание — одно действие
                moved = next((n for a, n, _d in player_prefs.ACTIONS if a == k), k)
            d[which][act] = text
        else:
            d[which].pop(act, None)
        win.settings["pad_binds"] = d
        player_prefs._save(win)
        pads.refresh()
        note.setText(f"Это сочетание снято с действия «{moved}»." if moved else "")

    def cancel():
        if st["cell"] is not None:
            st["cell"] = None
            pads.stop_learn()
            draw()

    def pick(which, act):
        same = st["cell"] == (which, act)
        cancel()
        if not same:
            st["cell"] = (which, act)
            pads.start_learn()
            draw()

    def learned(text):
        if st["cell"] is None:
            return
        (which, act), st["cell"] = st["cell"], None
        store(which, act, text)
        draw()

    def state(name, kind, keys):
        if kind != st["kind"]:
            st["kind"] = kind
            draw()
        if not name:
            live.setText("Геймпад не подключён")
        else:
            live.setText(name + ("  ·  " + pretty(keys, kind) if keys else ""))
        if st["cell"] is not None and keys and st["cell"] in cells:
            cells[st["cell"]].setText(pretty(keys, kind))

    pads.learned.connect(learned)
    pads.state.connect(state)
    for r, (act, text, _d) in enumerate(player_prefs.ACTIONS, start=1):
        g.addWidget(QLabel(text), r, 0)
        for c, which in ((1, "win"), (3, "any"), (5, "game")):
            if act in player_prefs.LOCAL_ONLY and which != "win":
                continue
            b = QPushButton()
            b.setMinimumWidth(128)
            b.clicked.connect(lambda _=False, w=which, a=act: pick(w, a))
            g.addWidget(b, r, c)
            clr = QPushButton("✕")
            clr.setToolTip("Без кнопки")
            clr.setFixedWidth(30)
            clr.clicked.connect(lambda _=False, w=which, a=act: (cancel(), store(w, a, ""), draw()))
            g.addWidget(clr, r, c + 1)
            cells[(which, act)] = b
    g.setColumnStretch(0, 1)
    v.addLayout(g)
    row = QHBoxLayout()
    ready = QPushButton("Готовый набор")
    ready.setToolTip("L3 + ← → — треки, L3 + ↑ ↓ — громкость, L3 + A — пауза, L3 + Y — нравится")

    def do_ready():
        cancel()
        win.settings["pad_binds"] = {s: dict(PRESET) for s in SETS}
        player_prefs._save(win)
        pads.refresh()
        note.setText("")
        draw()

    def do_clear():
        cancel()
        win.settings["pad_binds"] = {}
        player_prefs._save(win)
        pads.refresh()
        note.setText("")
        draw()
    ready.clicked.connect(do_ready)
    clear = QPushButton("Убрать всё")
    clear.clicked.connect(do_clear)
    row.addWidget(ready)
    row.addWidget(clear)
    row.addStretch(1)
    v.addLayout(row)
    v.addWidget(note)
    if not sdl_path().is_file():
        tip = QLabel("Дополнительные кнопки (R4, L4, PR, PL) и геймпады PlayStation заработают с SDL3.dll в папке плеера.")
        tip.setObjectName("YaSub")
        tip.setWordWrap(True)
        v.addWidget(tip)
    card.cells, card.live = cells, live
    draw()
    return card


def install(win):
    if any(binds(win, s) for s in SETS):
        QTimer.singleShot(3000, lambda: get(win))              # поиск контроллеров — после запуска
