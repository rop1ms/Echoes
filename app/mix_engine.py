# mix_engine.py
"""
Звук режима «Микс»: обёртка echoes_mix.dll, движок плеера с подключённым «Миксом» и офлайн-рендер.

MixAudioEngine — обычный AudioEngine. Пока «Микс» выключен, каждый метод сразу уходит в родительский класс, и звук идёт
прежним путём. В «Миксе» трек играет echoes_mix.dll, а готовый звук попадает в отдельную деку того же вывода — поэтому
громкость, бас, визуализация и смена наушников работают как всегда.
"""
from __future__ import annotations

import ctypes as C
import itertools
import os
import shutil
from pathlib import Path

import numpy as np
from PyQt6.QtCore import QTimer

import mix_core
from audio_engine import AudioEngine, vlc

SR = 48000
_LIB = None
_IDS = itertools.count(1)
SKIP_FADE, SEEK_FADE = 0.15, 0.03
LOSSLESS = {".flac", ".wav", ".aiff", ".aif", ".alac"}


class _Host(C.Structure):
    _fields_ = [(n, C.c_void_p) for n in ("play", "info", "reset", "anchor", "clock", "deck")]


class _Deck(C.Structure):
    _fields_ = [("id", C.c_int), ("knots", C.c_int), ("start", C.c_double), ("skip", C.c_double), ("gain", C.c_double),
                ("rate", C.c_double), ("cmd", C.c_wchar_p), ("knot", C.POINTER(C.c_double))]


class _Trans(C.Structure):
    _fields_ = [("trigger", C.c_double), ("length", C.c_double), ("elapsed", C.c_double), ("handoff", C.c_double),
                ("micro", C.c_int), ("pad", C.c_int), ("curves", C.POINTER(C.c_double)), ("counts", C.POINTER(C.c_int))]


def library():
    global _LIB
    if _LIB is None:
        lib = C.CDLL(str(Path(__file__).with_name("echoes_mix.dll")))
        p, i, d = C.c_void_p, C.c_int, C.c_double
        for name, res, args in (
                ("mx_version", i, []), ("mx_create", p, [p, i]), ("mx_destroy", None, [p]), ("mx_stop", None, [p]),
                ("mx_jump", i, [p, p, d]), ("mx_next", i, [p, p, p]), ("mx_clear_next", i, [p]),
                ("mx_gain", None, [p, i, d]), ("mx_eq", None, [p, p]), ("mx_where", None, [p, d, p]),
                ("mx_status", None, [p, p]), ("mx_render", i, [p, p, i])):
            f = getattr(lib, name)
            f.restype, f.argtypes = res, args
        _LIB = lib
    return _LIB


def ffmpeg() -> str:
    for base in (Path(__file__).resolve().parent.parent / "ffmpeg",
                 Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "ECHOES" / "ffmpeg"):
        if (base / "ffmpeg.exe").exists():
            return str(base / "ffmpeg.exe")
    return shutil.which("ffmpeg") or ""


def _command(path: str, start: float, exact: bool):
    """Команда декодера и сколько секунд отбросить. Без потерь перемотка точная сразу; у MP3/M4A для сведения
    начало читаем с нуля — их перемотка по файлу может промахнуться на десятки миллисекунд."""
    ss = max(0.0, float(int(start)) - 1.0) if start > 2 else 0.0
    if ss and exact and Path(path).suffix.lower() not in LOSSLESS and start < 150:
        ss = 0.0
    q = str(path).replace('"', "")
    seek = f"-ss {ss:.0f} " if ss else ""
    return (f'"{ffmpeg()}" -v error -nostdin -threads 1 {seek}-i "{q}" -map 0:a:0 -vn -sn -dn -f f32le '
            f'-c:a pcm_f32le -ac 2 -ar {SR} -'), start - ss


class Mixer:
    """Один экземпляр движка сведения. deck/lib — дека основного вывода; None — офлайн-рендер."""

    def __init__(self, na_lib=None, na_deck=None):
        self.lib = library()
        host = None
        if na_lib is not None:
            def adr(name):
                return C.cast(getattr(na_lib, name), C.c_void_p).value
            clock = C.cast(vlc.dll.libvlc_clock, C.c_void_p).value
            host = self._host = _Host(adr("na_play_f32"), adr("na_info"), adr("na_reset"), adr("na_anchor"), clock, na_deck)
        self.h = self.lib.mx_create(C.byref(host) if host else None, 0 if host else 1)
        if not self.h:
            raise RuntimeError("mix engine")

    def _deck(self, path, warp: mix_core.Warp, gain, exact):
        cmd, skip = _command(path, warp.start, exact)
        k = (C.c_double * max(1, 2 * len(warp.k)))(*[v for p in warp.k for v in p])
        d = _Deck(next(_IDS), len(warp.k), warp.start, skip, float(gain), warp.rate, cmd, k)
        d._k = k
        return d

    def jump(self, path, warp, gain=1.0, fade=SKIP_FADE) -> int:
        d = self._deck(path, warp, gain, False)
        return d.id if self.lib.mx_jump(self.h, C.byref(d), float(fade)) else 0

    def next(self, path, plan, gain=1.0, elapsed=0.0) -> int:
        """Поставить следующий трек. plan None — вступает, когда текущий кончится."""
        warp = plan["warp"] if plan else mix_core.Warp()
        d = self._deck(path, warp, gain, True)
        cur = mix_core.flat_curves(plan["curves"]) if plan and plan["length"] else [[] for _ in range(10)]
        pts = (C.c_double * max(1, 2 * sum(map(len, cur))))(*[v for c in cur for p in c for v in p])
        cnt = (C.c_int * 10)(*[len(c) for c in cur])
        t = _Trans(plan["out_start"] if plan else -1.0, plan["length"] if plan else 0.0, float(elapsed),
                   plan["handoff"] if plan else 0.0, int(bool(plan and not plan["length"])), int(bool(plan and plan.get("gap"))), pts, cnt)
        if plan and not plan["length"]:                        # Cut: микрофейд 5 мс кривыми
            cut = mix_core.flat_curves(mix_core.preset_curves("cut"))
            t.curves = pts2 = (C.c_double * (2 * sum(map(len, cut))))(*[v for c in cut for p in c for v in p])
            t.counts = cnt2 = (C.c_int * 10)(*[len(c) for c in cut])
            t._k = (pts2, cnt2)
        return d.id if self.lib.mx_next(self.h, C.byref(d), C.byref(t)) else 0

    def clear_next(self) -> bool:
        return bool(self.lib.mx_clear_next(self.h))

    def stop(self):
        self.lib.mx_stop(self.h)

    def gain(self, deck_id, g):
        self.lib.mx_gain(self.h, int(deck_id), float(g))

    def eq(self, gains):
        a = (C.c_float * 10)(*[float(g) for g in gains])
        self.lib.mx_eq(self.h, a)

    def where(self, heard):
        o = (C.c_double * 7)()
        self.lib.mx_where(self.h, float(heard), o)
        return None if not o[0] else {"id": int(o[1]), "pos": o[2], "rate": o[3], "t": o[4], "other": int(o[5]), "opos": o[6]}

    def status(self):
        o = (C.c_double * 10)()
        self.lib.mx_status(self.h, o)
        return {"made": o[0], "end": o[1], "failed": int(o[2]), "late": int(o[3]), "alive": bool(o[4]),
                "ready": bool(o[5]), "on": bool(o[6]), "cur": int(o[7]), "jump": bool(o[8]), "starts": int(o[9])}

    def render(self, seconds) -> np.ndarray:
        n = int(seconds * SR) // 480 * 480
        a = np.zeros((n, 2), np.float32)
        got = self.lib.mx_render(self.h, a.ctypes.data, n)
        return a[:got]

    def close(self):
        if self.h:
            self.lib.mx_destroy(self.h)
            self.h = None


def tail(plan) -> float:
    """Последняя секунда A, с которой ещё есть что играть (переход может стоять в пустоте после конца)."""
    return max(0.0, plan["a_dur"] - 2.0) if plan and plan.get("gap") else 1e9


def render_pair(path_a, path_b, plan, before=4.0, after=4.0, gain_a=1.0, gain_b=1.0, warp_a=None):
    """Офлайн-рендер перехода тем же кодом, который играет звук: float32 стерео 48 кГц."""
    m = Mixer()
    try:
        w = warp_a or mix_core.Warp()
        t0 = max(w.start, w.src(max(0.0, w.out(plan["out_start"]) - before))) if plan else 0.0
        t0 = min(t0, tail(plan))
        m.jump(path_a, w.cut(t0) if not w.native else mix_core.Warp(t0), gain_a, 0.001)
        m.next(path_b, plan, gain_b)
        return m.render((w.out(plan["out_start"]) - w.out(t0)) + plan["length"] + after)
    finally:
        m.close()


class Preview:
    """Прослушивание одного перехода: отдельная дека того же вывода и тот же код сведения."""

    def __init__(self, engine):
        self.eng = engine
        self.deck = engine.mixer.new_deck("P")
        self.mx = Mixer(engine.mixer.lib, self.deck.handle)
        self.before = self.total = 0.0

    def start(self, a, b, plan, before, after) -> bool:
        self.mx.stop()
        t0 = min(tail(plan), max(0.0, plan["out_start"] - before))
        self.before, self.total = plan["out_start"] - t0, plan["out_start"] - t0 + plan["length"] + after
        e = self.eng
        e.mixer.lib.na_resume(self.deck.handle, 0)
        self.deck.amp = (max(0, min(e.VLC_VOL_MAX, e._vol_split(e.volume, e._boost))) / 100.0) ** 3
        return bool(self.mx.jump(a, mix_core.Warp(t0), e._gain_for(a), 0.01)
                    and self.mx.next(b, plan, e._gain_for(b)))

    def pos(self):
        """Секунда от начала перехода; None — доиграло."""
        h = self.deck.heard_seconds()
        t = max(0.0, h[1]) if h else 0.0
        st = self.mx.status()
        if t >= self.total or (st["end"] >= 0 and not st["alive"] and t * SR >= st["end"] - 960):
            return None
        return t - self.before

    def stop(self):
        self.deck.amp = 0.0
        self.mx.stop()

    def close(self):
        self.mx.close()


class MixAudioEngine(AudioEngine):
    """AudioEngine + «Микс». wanted(path) решает MixController: играть ли трек через сведение."""

    def __init__(self, parent=None):
        self._mx = None                                        # Mixer (создаётся при первом включении)
        self._mx_on = False
        super().__init__(parent)
        self.mix_wanted = None                                 # callable(path) -> bool
        self.mix_tick = None                                   # callable() — планировщик MixController
        self._mx_ids = {}                                      # id деки -> (путь, Warp, gain)
        self._mx_cur = 0
        self._mx_next = 0
        self._mx_paused = False
        self._mx_plan = None
        self._mx_deck = None
        self._mx_last = 0.0
        self._mx_timer = QTimer(self)                          # пауза после короткого спада громкости
        self._mx_timer.setSingleShot(True)
        self._mx_timer.timeout.connect(self._mx_pause_now)

    # ── включение ──
    @property
    def mix_active(self) -> bool:
        return self._mx_on

    def mix_available(self) -> bool:
        return bool(getattr(self.mixer, "native", False) and ffmpeg()
                    and Path(__file__).with_name("echoes_mix.dll").exists())

    def _mx_open(self) -> bool:
        if self._mx is not None:
            return True
        if not self.mix_available():
            return False
        try:
            self._mx_deck = self.mixer.new_deck("M")
            self._mx = Mixer(self.mixer.lib, self._mx_deck.handle)
        except Exception as e:                                 # noqa: BLE001
            print("[mix] engine:", e)
            return False
        return True

    def _mx_can(self, path) -> bool:
        path = str(path)
        return (self.mix_wanted is not None and not path.startswith("stream:") and self.preset_mode is None
                and abs(float(self.speed or 1) - 1) < 1e-3 and bool(self.mix_wanted(path)) and self._mx_open())

    def _mx_amp(self, scale=1.0):
        """Громкость: ползунок и буст — в деке вывода; выравнивание трека — внутри сведения."""
        if self._mx_deck is not None:
            v = max(0, min(self.VLC_VOL_MAX, self._vol_split(self.volume * scale, self._boost)))
            self._mx_deck.amp = (v / 100.0) ** 3

    def _mx_eq(self):
        if self._mx is not None:
            g = [self.vlc_eq.get_amp_at_index(i) for i in range(10)]
            flat = all(abs(v) < 0.05 for v in g)
            self._mx.eq([0.0] * 10 if flat else g)

    def _heard(self) -> float:
        h = self._mx_deck.heard_seconds() if self._mx_deck is not None else None
        return max(0.0, h[1]) * SR if h else 0.0

    def mix_where(self):
        return self._mx.where(self._heard()) if self._mx_on and self._mx is not None else None

    # ── воспроизведение ──
    def load(self, path, autoplay=True, start_sec=0.0):
        path = str(path)
        if not autoplay or not self._mx_can(path):
            if self._mx_on:
                self._mx_leave()
            return super().load(path, autoplay=autoplay, start_sec=start_sec)
        return self.mix_load(path, float(start_sec or 0.0))

    def mix_load(self, path, start=0.0, fade=SKIP_FADE):
        smooth = self._mx_on and not self._mx_paused and self._mx.status()["alive"]
        if not self._mx_on:
            super().stop()                                     # обычные деки молчат, их очередь пуста
            self._mx_on = True
        if not smooth:
            self._mx.stop()
            self._mx_ids.clear()
        self._mx_timer.stop()
        self._mx_paused = False
        g = self._gain_for(path)
        w = mix_core.Warp(max(0.0, start))
        i = self._mx.jump(path, w, g, fade if smooth else 0.01)
        if not i:
            self._mx_leave()
            return super().load(path, autoplay=True, start_sec=start)
        self._mx_ids[i] = (path, w, g)
        self._mx_cur, self._mx_next, self._mx_plan = i, 0, None
        self.gain = g
        self._want_playing = True
        self._mx_eq()
        self._mx_amp()
        self._mx_deck.set_vari(1.0, 0.0)
        self.lib_resume()
        self.current_path, self._mx_last = path, float(start)
        self._duration = 0.0
        self._last_state = None
        if not self._was_playing:
            self._was_playing = True
            self.state_changed.emit(True)
        return True

    def lib_resume(self):
        self.mixer.lib.na_resume(self._mx_deck.handle, 0)

    def _mx_leave(self):
        """Выйти из «Микса»: деки сведения закрыты, дальше играет обычный движок."""
        self._mx_on = False
        self._mx_timer.stop()
        self._mx_paused = False
        self._mx_ids.clear()
        self._mx_cur = self._mx_next = 0
        self._mx_plan = None
        if self._mx is not None:
            self._mx.stop()

    def mix_handover(self, on: bool):
        """«Микс» включили / выключили посреди трека: продолжить с того же места другим движком."""
        if not self.current_path or bool(on) == self._mx_on:
            return
        path, pos, playing = self.current_path, self.get_position(), self.is_playing()
        dur = self._duration
        if on and not self._mx_can(path):
            return
        if on:
            self.mix_load(path, pos)
            if not playing:
                self.pause()
        else:
            self._mx_leave()
            super().load(path, autoplay=playing, start_sec=pos)
        self._duration = dur

    # следующий трек (зовёт MixController)
    def mix_set_next(self, path, plan, elapsed=0.0) -> bool:
        if not self._mx_on:
            return False
        g = self._gain_for(path)
        i = self._mx.next(path, plan, g, elapsed)
        if not i:
            return False
        self._mx_ids[i] = (str(path), plan["warp"] if plan else mix_core.Warp(), g)
        self._mx_next, self._mx_plan = i, plan
        return True

    def mix_clear_next(self) -> bool:
        if self._mx is None or not self._mx.clear_next():
            return False
        self._mx_ids.pop(self._mx_next, None)
        self._mx_next, self._mx_plan = 0, None
        return True

    def mix_warp(self):
        v = self._mx_ids.get(self._mx_cur)
        return v[1] if v else mix_core.Warp()

    def _mx_poll(self):
        st = self._mx.status()
        if st["failed"] >= 0:
            bad = self._mx_ids.pop(st["failed"], None)
            if st["failed"] == self._mx_next:
                self._mx_next, self._mx_plan = 0, None
            elif bad and st["failed"] == self._mx_cur:         # файл не читается — пропускаем, плеер живёт дальше
                self._mx_leave()
                self._was_playing = False
                self.error_changed.emit("Ошибка воспроизведения: файл не читается")
                return
        w = self._mx.where(self._heard())
        if w and w["id"] != self._mx_cur and w["id"] == self._mx_next:
            old, self._mx_cur, self._mx_next = self._mx_cur, w["id"], 0
            path, _warp, g = self._mx_ids[self._mx_cur]
            self._mx_ids.pop(old, None)
            self._mx_plan = None
            self.current_path, self.gain, self._duration = path, g, 0.0
            self.crossfade_started.emit(path)
        if w and w["id"] == self._mx_cur:
            self._mx_last = w["pos"]
        if st["end"] >= 0 and not st["alive"] and not st["jump"] and self._heard() >= st["end"] - 960:
            self._mx_leave()
            self._was_playing = False
            self.state_changed.emit(False)
            self.finished.emit()
            return
        if self.mix_tick is not None:
            self.mix_tick()

    def mix_duration(self, sec):
        if sec and abs(sec - self._duration) > 0.1:
            self._duration = float(sec)
            self.duration_changed.emit(self._duration)

    def _poll_state(self):
        if not self._mx_on:
            return super()._poll_state()
        self._mx_poll()
        if self._mx_on:
            self.position_changed.emit(self.get_position())

    # ── то, что зовёт плеер ──
    @property
    def is_crossfading(self) -> bool:
        return True if self._mx_on else self._fade_active      # обычные кроссфейд и gapless в «Миксе» не вмешиваются

    def play(self):
        if not self._mx_on:
            return super().play()
        self._want_playing = True
        self._mx_timer.stop()
        self._mx_paused = False
        self.lib_resume()
        self._mx_amp()
        if not self._was_playing:
            self._was_playing = True
            self.state_changed.emit(True)
        return True

    def pause(self):
        if not self._mx_on:
            return super().pause()
        self._want_playing = False
        if self._mx_paused:
            return
        self._mx_paused = True
        self._mx_deck.amp = 0.0                                # спад 10 мс — без щелчка
        self._mx_timer.start(40)
        if self._was_playing:
            self._was_playing = False
            self.state_changed.emit(False)

    def _mx_pause_now(self):
        if self._mx_on and self._mx_paused:
            self.mixer.lib.na_pause(self._mx_deck.handle, 0)

    def pause_hard(self):
        return self.pause() if self._mx_on else super().pause_hard()

    def pause_with_effect(self):
        if not self._mx_on:
            return super().pause_with_effect()
        if not self.vinyl_pause_fx or self._mx_paused:
            return self.pause()
        self._want_playing = False
        self._mx_paused = True
        self._mx_deck.set_vari(0.0, self.SPIN_DOWN_S)
        self._mx_timer.start(int(self.SPIN_DOWN_S * 1000) + 30)
        if self._was_playing:
            self._was_playing = False
            self.state_changed.emit(False)

    def play_with_effect(self):
        if not self._mx_on:
            return super().play_with_effect()
        if self.vinyl_pause_fx and self._mx_paused:
            self._mx_deck.set_vari(1.0, self.SPIN_UP_S)
        return self.play()

    def stop(self):
        if self._mx_on:
            self._mx_leave()
            self._was_playing = False
        super().stop()

    def seek(self, seconds):
        if not self._mx_on:
            return super().seek(seconds)
        v = self._mx_ids.get(self._mx_cur)
        if not v:
            return
        path, _w, g = v
        s = max(0.0, float(seconds))
        if self._duration:
            s = min(s, max(0.0, self._duration - 0.3))
        paused = self._mx_paused
        w = mix_core.Warp(s)                                   # после ручной перемотки трек идёт в родном темпе
        i = self._mx.jump(path, w, g, SEEK_FADE)
        if i:
            self._mx_ids = {i: (path, w, g)}
            self._mx_cur, self._mx_next, self._mx_plan = i, 0, None
            self._mx_last = s
            self._mx_seek_to = s
            if paused:                                         # на паузе старый хвост не нужен — встанем ровно в новое место
                self._mx.stop()
                i = self._mx.jump(path, w, g, 0.01)
                self._mx_ids = {i: (path, w, g)}
                self._mx_cur = i
                self.mixer.lib.na_pause(self._mx_deck.handle, 0)

    def get_position(self):
        if not self._mx_on:
            return super().get_position()
        w = self._mx.where(self._heard()) if self._mx is not None else None
        if w and w["id"] == self._mx_cur:
            self._mx_last = w["pos"]
        return max(0.0, min(self._mx_last, self._duration or self._mx_last))      # тишина до начала и после конца трека

    def get_position_smooth(self):
        return self.get_position() if self._mx_on else super().get_position_smooth()

    def is_playing(self):
        return (not self._mx_paused) if self._mx_on else super().is_playing()

    def is_paused(self):
        return self._mx_paused if self._mx_on else super().is_paused()

    def has_finished(self):
        return False if self._mx_on else super().has_finished()

    def _apply_loudness(self, player=None, scale=1.0, gain=None):
        if self._mx_on and player is None:
            if not self._mx_paused:
                self._mx_amp(scale)
            self._mx_eq()
            return
        super()._apply_loudness(player, scale, gain)

    def set_gain(self, gain):
        if self._mx_on:
            self.gain = float(gain)
            self._mx.gain(self._mx_cur, self.gain)
            return
        super().set_gain(gain)

    def set_speed(self, speed):
        super().set_speed(speed)
        if self._mx_on and abs(self.speed - 1) > 1e-3:         # своя скорость — обычным движком
            path, pos, playing = self.current_path, self.get_position(), self.is_playing()
            self._mx_leave()
            super().load(path, autoplay=playing, start_sec=pos)

    def set_warp_enabled(self, enabled):
        super().set_warp_enabled(enabled)

    def _cancel_transition(self):
        if self._mx_on:
            self.mix_clear_next()
            return
        super()._cancel_transition()

    def shutdown(self):
        if self._mx is not None:
            self._mx_on = False
            self._mx.close()
            self._mx = None
        super().shutdown()
