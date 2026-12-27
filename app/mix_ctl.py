# mix_ctl.py
"""
«Микс» в плеере: связывает окно, движок (mix_engine), анализ (mix_analysis) и сохранённые переходы (mix_store).

Какой трек следующий, решает главное окно (_peek_next_path) — очередь, перемешивание и повтор работают как обычно.
Контроллер заранее ставит следующий трек второй декой с посчитанным переходом.
"""
from __future__ import annotations

import time
import uuid
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

import data_home
import mix_core
import mix_store

ALBUM_PL, WAVE_PL = "\u2063album", "\u2063wave"             # как в yamusic_theme
LEAD = 14.0                                                    # за сколько секунд до перехода открыть деку B
LATE_PLAN = 12.0                                               # анализа так и нет — решаем без него


class MixController(QObject):
    changed = pyqtSignal()                                     # режим, анализ или переходы поменялись — перерисовать
    _ready = pyqtSignal(str)

    def __init__(self, win):
        super().__init__(win)
        self.win, self.eng = win, win.engine
        self.root = Path(data_home.root()) / "mix"
        self.store = mix_store.MixStore(self.root)
        self._an = None
        self.ctx = None                                        # список, из которого включают трек (_play_index)
        self._id, self._entry, self._plan, self._nxt, self._key = 0, 0.0, None, "", None
        self._at = 0.0
        self._preview, self._resume = None, False
        self._ready.connect(self._on_ready)
        self._paint = QTimer(self)
        self._paint.setSingleShot(True)
        self._paint.setInterval(150)
        self._paint.timeout.connect(self.changed.emit)
        self.eng.mix_wanted, self.eng.mix_tick = self.wanted, self.tick

    # ── анализ ──
    @property
    def an(self):
        if self._an is None:
            from mix_analysis import AnalysisStore
            self._an = AnalysisStore(self.root, self._ready.emit)
        return self._an

    def _on_ready(self, path):
        self._key = None
        if not self._paint.isActive():
            self._paint.start()

    def info(self, t: dict, urgent=False) -> dict:
        """Анализ трека или заготовка без битов (файл не разобран / ещё в очереди)."""
        p = str(t.get("path", ""))
        d = self.an.get(p)
        if d is None:
            if urgent:
                self.an.request([p], urgent=True)
            dur = float(t.get("duration") or 0)
            d = {"dur": dur, "beats": [], "downbeats": [], "bpm": 0, "conf": 0, "camelot": "", "start": 0.0, "end": dur,
                 "drops": [], "mix_out": [], "energy": [], "none": True}
        return d

    # ── где включён ──
    def scope_of(self, ctx) -> str:
        """Ключ списка: у плейлиста свой mix_id (переживает переименование), у альбома — название."""
        if not ctx or ctx == "library" or ctx == WAVE_PL:
            return ""
        pl = self.win.playlists.get(ctx)
        if not isinstance(pl, dict):
            return ""
        if ctx == ALBUM_PL:
            return self.album_scope(str(pl.get("desc", "")).removeprefix("auto: альбом "))
        return str(pl.get("mix_id") or "")

    @staticmethod
    def album_scope(name) -> str:
        name = " ".join(str(name or "").lower().split())
        return f"album:{name}" if name else ""

    def make_scope(self, name) -> str:
        pl = self.win.playlists.get(name)
        if not isinstance(pl, dict):
            return ""
        if not pl.get("mix_id"):
            pl["mix_id"] = uuid.uuid4().hex[:12]
            self.win._save_playlists()
        return pl["mix_id"]

    def is_on(self, scope) -> bool:
        return self.store.on(scope)

    def available(self) -> bool:
        return self.eng.mix_available()

    def playing_scope(self) -> str:
        w = self.win
        ctx = w._saved_ctx[0] if w._queued_now and w._saved_ctx else w.queue_context
        s = self.scope_of(ctx)
        return s if self.store.on(s) else ""

    def wanted(self, path) -> bool:
        ctx = self.ctx if self.ctx is not None else self.win.queue_context
        w = self.win
        if ctx == "library" and (w._queued_now or w._qguard):  # «Играть следующим» посреди «Микса» — тоже сводим
            ctx = w._saved_ctx[0] if w._saved_ctx else w.queue_context
        return self.store.on(self.scope_of(ctx))

    def set_on(self, scope, on, tracks=()):
        if on and not self.available():
            self.win._toast("«Микс» работает со «Своим аудиовыводом» — включите его в настройках звука")
            return False
        if on and abs(float(self.eng.speed or 1) - 1) > 1e-3:
            self.win._toast("«Микс» сводит треки только на обычной скорости — верните ×1")
        if on and mix_store.mark_twins(tracks):
            self.win._save_playlists()
        self.store.set_on(scope, on)
        if on:
            self.analyze(tracks)
        elif self._an is not None:
            self._an.cancel()
        w = self.win
        ctx = w._saved_ctx[0] if w._queued_now and w._saved_ctx else w.queue_context
        if self.scope_of(ctx) == scope and self.eng.current_path:
            self._key = None
            self.eng.mix_handover(bool(on))
        self.changed.emit()
        return True

    def analyze(self, tracks):
        return self.an.request([str(t.get("path", "")) for t in tracks if t.get("path")])

    # ── переходы ──
    def spec(self, scope, a: dict, b: dict):
        return self.store.get(scope, mix_store.entry_id(a), mix_store.entry_id(b))

    def mode(self, scope, a, b) -> str:
        return self.store.mode(scope, mix_store.entry_id(a), mix_store.entry_id(b))

    def set_spec(self, scope, a, b, spec):
        self.store.put(scope, mix_store.entry_id(a), mix_store.entry_id(b), spec)
        self._key = None
        self.changed.emit()

    def set_mode(self, scope, a, b, mode):
        """auto / off: ручная настройка пары не теряется — «Своё» её вернёт."""
        s = dict(self.spec(scope, a, b) or {})
        if mode == "auto" and not s.get("curves"):
            s = None
        else:
            s["mode"] = mode
        self.set_spec(scope, a, b, s)

    def plan(self, a, b, spec=None, warp=None, a_from=0.0):
        try:
            return mix_core.plan(self.info(a), self.info(b), spec, warp, a_from)
        except (ValueError, KeyError, IndexError, ZeroDivisionError, TypeError) as e:
            print("[mix] plan:", e)                            # испорченная запись — обычный стык вместо сбоя
            return None

    # ── планировщик (зовёт движок ~30 раз в секунду, работает 4 раза) ──
    def _next_track(self, path):
        w = self.win
        pend = getattr(w, "_pending_transition", None)
        if pend and pend[0] == "queue":
            return pend[2]
        ctx = w._saved_ctx[0] if pend and pend[0] == "restore" and w._saved_ctx else w.queue_context
        tr = w.library if ctx == "library" else w.playlists.get(ctx, {}).get("tracks", [])
        i = w._crossfade_next_index
        t = tr[i] if i is not None and 0 <= i < len(tr) else {}
        return t if str(t.get("path", "")) == str(path) else {"path": str(path)}

    def tick(self):
        eng, w = self.eng, self.win
        now = time.monotonic()
        if now < self._at:
            return
        self._at = now + 0.25
        cur = w._current_track() or {}
        if str(cur.get("path", "")) != str(eng.current_path):
            cur = {"path": str(eng.current_path)}
        a = self.info(cur, urgent=True)
        if not eng._duration and a["dur"]:
            eng.mix_duration(a["dur"])
        if eng._mx_cur != self._id:                            # новый трек или перемотка
            came = self._plan if self._nxt == eng.current_path and self._plan else None
            warp = eng.mix_warp()
            self._entry = max(0.0, came["in_end"]) if came and abs(warp.start - came["in_start"]) < 1e-6 else 0.0
            self._id, self._plan, self._nxt, self._key = eng._mx_cur, None, "", None
        st = eng._mx.status()
        if st["on"] or st["jump"] or eng._mx_paused:
            return
        tools = getattr(w, "_listening_tools", None)
        nxt = None if tools and tools.blocks_transition() else w._peek_next_path()
        if not nxt or str(nxt).startswith("stream:"):          # дальше ничего / поток — обычное переключение
            if eng._mx_next:
                eng.mix_clear_next()
            self._key = None
            return
        t = self._next_track(nxt)
        pos = eng.get_position()
        scope = self.playing_scope()
        b = self.info(t, urgent=True)
        spec = self.spec(scope, cur, t) if scope else None
        repeat = w.repeat_mode == 2
        off = repeat or not scope or (spec or {}).get("mode") == "off"
        key = (eng._mx_cur, str(nxt), repr(spec), bool(a.get("none")), bool(b.get("none")), off)
        if key != self._key:
            if eng._mx_next and not eng.mix_clear_next():
                return
            self._key, self._nxt = key, str(nxt)
            self._plan = None if off else self._make(a, b, spec, eng.mix_warp(), pos)
            if self._loudness():
                w.loudness.request(str(nxt))
        if eng._mx_next:
            return
        end = a["end"] or a["dur"]
        if not off and not self._plan and (a.get("none") or b.get("none")) and self.an.pending() \
                and (not end or end - pos > LATE_PLAN):
            return                                             # анализ вот-вот будет — подождём
        start = min(self._plan["out_start"], end or self._plan["out_start"]) if self._plan else end
        if not start or pos >= start - LEAD:
            eng.mix_set_next(str(nxt), self._plan)

    def _loudness(self):
        try:
            return self.win._loud_enabled()
        except Exception:                                      # noqa: BLE001
            return False

    def _make(self, a, b, spec, warp, pos):
        if a.get("none") or b.get("none"):
            wait = self.an.pending() and (a["dur"] - pos > LATE_PLAN or not a["dur"])
            if wait or not a["dur"] or not b["dur"]:
                return None
        try:
            p = mix_core.plan(a, b, spec, warp, self._entry)
            if p and pos > p["out_end"] - 0.05:                # перемотали дальше перехода — новый, из остатка трека
                p = mix_core.plan(a, b, None, warp, pos)
                if p and pos > p["out_start"]:
                    p = None
            return p
        except (ValueError, KeyError, IndexError, ZeroDivisionError, TypeError) as e:
            print("[mix] plan:", e)
            return None

    # ── прослушивание перехода в редакторе (своя дека; основной трек на это время — на паузе) ──
    def preview_start(self, a, b, plan, before, after) -> bool:
        self.preview_stop()
        if not self.available():
            return False
        from mix_engine import Preview
        if self._preview is None:
            self._preview = Preview(self.eng)
        self._resume = bool(self.eng.is_playing())
        if self._resume:
            self.eng.pause()
        return self._preview.start(str(a.get("path", "")), str(b.get("path", "")), plan, before, after)

    def preview_pos(self):
        return self._preview.pos() if self._preview else None

    def preview_stop(self):
        if self._preview is not None:
            self._preview.stop()
        if self._resume:
            self._resume = False
            self.eng.play()

    def shutdown(self):
        if self._preview is not None:
            self._preview.close()
            self._preview = None
        if self._an is not None:
            self._an.close()
