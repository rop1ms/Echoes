# mix_core.py
"""
Логика режима «Микс»: чистые расчёты без звука и интерфейса.

Вход — анализ двух треков (mix_analysis), выход — план перехода: где в A начать, с какой секунды и по какой
карте времени играть B, кривые громкости/EQ/фильтра. План исполняет echoes_mix.dll.

Кривые: точки (t, v), t = 0…1 за время перехода. Громкость и полосы — множители (1 — как есть), фильтр:
0 — выключен, < 0 — срез верха (−1 = 20 Гц), > 0 — срез низа (1 = 20 кГц).
"""
from __future__ import annotations

import bisect
import copy
import math

PRESETS = ("fade", "blend", "rise", "drop", "cut")
PRESET_NAMES = {"auto": "Авто", "fade": "Fade", "blend": "Blend", "rise": "Rise", "drop": "Drop", "cut": "Cut"}
BARS = (0, 1, 2, 4, 8, 16, 32)
CURVES = ("volume", "low", "mid", "high", "filter")
SYNC_AUTO, SYNC_MANUAL = 0.08, 0.12       # на сколько можно тянуть темп
AUTO_EXIT = 0.60                          # раньше этой доли трека «Авто» из A не выходит
MIN_CONF = 0.25                           # ниже — сетке битов не верим
RETURN_BEATS = 64                         # «вернуть родной темп за 16 тактов»
MIN_PLAY = 8.0                            # между двумя переходами трек звучит хотя бы столько


# ── музыка ────────────────────────────────────────────────────────────────

def camelot(pc: int, major: bool) -> str:
    return f"{(7 * pc + 7) % 12 + 1}B" if major else f"{(7 * pc + 4) % 12 + 1}A"


def keys_match(a: str, b: str) -> bool:
    """Тот же код, тот же номер с другой буквой или соседний номер с той же буквой (12 и 1 — соседи)."""
    if not a or not b:
        return False
    na, nb, la, lb = int(a[:-1]), int(b[:-1]), a[-1], b[-1]
    return na == nb or (la == lb and (na - nb) % 12 in (1, 11))


def tempo_ratio(bpm_a: float, bpm_b: float):
    """(во сколько раз ускорить B, сколько долей B приходится на долю A): из ratio, ×2, ÷2 — ближайший к 1."""
    if not bpm_a or not bpm_b:
        return 1.0, 1.0
    r = bpm_a / bpm_b
    m = min((1.0, 2.0, 0.5), key=lambda k: abs(math.log2(r * k)))
    return r * m, m


# ── сетка битов ───────────────────────────────────────────────────────────

class Grid:
    """Биты трека как массив времён: дробный номер доли <-> секунда. За краями — по крайнему периоду."""

    def __init__(self, beats, downbeats=(), bpm=0.0):
        self.b = [float(x) for x in beats]
        self.bpm = float(bpm or 0)
        self.ok = len(self.b) >= 8
        n = len(self.b)
        self.p0 = (self.b[min(16, n - 1)] - self.b[0]) / min(16, n - 1) if n > 1 else 0.5
        self.p1 = (self.b[-1] - self.b[-1 - min(16, n - 1)]) / min(16, n - 1) if n > 1 else 0.5
        self.phase = 0
        if downbeats and self.ok:
            self.phase = int(round(self.index(float(downbeats[0])))) % 4

    def index(self, t: float) -> float:
        b = self.b
        if t <= b[0]:
            return (t - b[0]) / self.p0
        if t >= b[-1]:
            return len(b) - 1 + (t - b[-1]) / self.p1
        i = bisect.bisect_right(b, t) - 1
        return i + (t - b[i]) / (b[i + 1] - b[i])

    def time(self, i: float) -> float:
        b = self.b
        if i <= 0:
            return b[0] + i * self.p0
        if i >= len(b) - 1:
            return b[-1] + (i - len(b) + 1) * self.p1
        k = int(i)
        return b[k] + (i - k) * (b[k + 1] - b[k])

    def downbeat(self, t: float, side: int = 0) -> float:
        """Ближайшая первая доля (side < 0 — не позже t, > 0 — не раньше)."""
        x = (self.index(t) - self.phase) / 4
        k = math.floor(x + 1e-6) if side < 0 else math.ceil(x - 1e-6) if side > 0 else round(x)
        return self.time(k * 4 + self.phase)

    def local_bpm(self, t: float) -> float:
        i = self.index(t)
        return 60.0 * 8 / max(1e-6, self.time(i + 4) - self.time(i - 4))


FLAT = Grid([k * 0.5 for k in range(16)], (), 120)              # трек без найденных битов
MIN_BEATS, MAX_BEATS = 0.25, 128.0                              # длина перехода, заданная вручную


GAP = 30.0                                                     # столько тишины можно оставить до начала B и после конца A


def grid_of(an: dict | None) -> Grid | None:
    if not an or not an.get("beats") or len(an["beats"]) < 8 or an.get("conf", 0) < MIN_CONF:
        return None
    return Grid(an["beats"], an.get("downbeats") or (), an.get("bpm", 0))


# ── карта времени деки ────────────────────────────────────────────────────

class Warp:
    """Секунда звучания деки -> секунда исходника (кусочно-линейно), после последней точки — постоянный темп."""

    def __init__(self, start=0.0, knots=(), rate=1.0):
        self.start, self.k, self.rate = float(start), [(float(a), float(b)) for a, b in knots], float(rate)

    @property
    def native(self):
        return not self.k and abs(self.rate - 1) < 1e-9

    def src(self, o: float) -> float:
        k = self.k
        if not k:
            return self.start + o * self.rate
        i = bisect.bisect_right([a for a, _ in k], o)
        if i >= len(k):
            return k[-1][1] + (o - k[-1][0]) * self.rate
        i = max(1, i)
        (a0, b0), (a1, b1) = k[i - 1], k[i]
        return b0 + (o - a0) * (b1 - b0) / (a1 - a0)

    def out(self, s: float) -> float:
        k = self.k
        if not k:
            return (s - self.start) / self.rate
        i = bisect.bisect_right([b for _, b in k], s)
        if i >= len(k):
            return k[-1][0] + (s - k[-1][1]) / self.rate
        i = max(1, i)
        (a0, b0), (a1, b1) = k[i - 1], k[i]
        return a0 + (s - b0) * (a1 - a0) / (b1 - b0)

    def rate_at(self, s: float) -> float:
        o = self.out(s)
        return (self.src(o + 0.05) - self.src(o - 0.05)) / 0.1 if self.k else self.rate

    def cut(self, s: float) -> "Warp":
        """Та же карта, но дека стартует с секунды исходника s (перемотка)."""
        o = self.out(s)
        k = [(a - o, b) for a, b in self.k if a - o > 1e-6]
        return Warp(s, ([(0.0, s)] + k) if k else (), self.rate)


# ── пресеты ───────────────────────────────────────────────────────────────

def _identity():
    return {f"{c}_{d}": [] for d in "ab" for c in CURVES}


def preset_curves(name: str, beats: float = 16, length: float = 8.0) -> dict:
    """Кривые пресета. beats — длина перехода в долях, length — в секундах (для «одного бита» и микрофейдов)."""
    c = _identity()
    beats, eps = max(1.0, float(beats)), min(0.02, 0.006 / max(0.05, length))
    cos = [[k / 16, math.cos(k / 16 * math.pi / 2)] for k in range(17)]
    sin = [[k / 16, math.sin(k / 16 * math.pi / 2)] for k in range(17)]
    cos[-1][1] = 0.0
    if name == "cut":
        c["volume_a"], c["volume_b"] = [[0, 1], [1, 0]], [[0, 0], [1, 1]]
    elif name == "fade":
        c["volume_a"], c["volume_b"] = cos, sin
    elif name == "blend":
        h = min(0.25, 0.5 / beats)                             # бас меняется местами за 1 бит на середине
        c["volume_a"] = [[0, 1], [0.35, 1], [0.5, 0.85], [0.75, 0.55], [1, 0]]
        c["volume_b"] = [[0, 0], [0.25, 0.55], [0.5, 0.85], [0.65, 1], [1, 1]]
        c["low_a"] = [[0, 1], [0.5 - h, 1], [0.5, 0], [1, 0]]
        c["low_b"] = [[0, 0], [0.5, 0], [0.5 + h, 1], [1, 1]]
    elif name == "rise":
        hp, lp = math.log(100) / math.log(1000), math.log(20000 / 300) / math.log(1000)
        h = min(0.25, 0.5 / beats)
        c["volume_a"] = [[0, 1], [0.6, 0.9], [0.85, 0.5], [1, 0]]
        c["volume_b"] = [[0, 0], [0.4, 0.6], [0.8, 1], [1, 1]]
        c["filter_a"], c["filter_b"] = [[0, 0], [0.02, 0.001], [1, hp]], [[0, -lp], [1, 0]]
        c["low_b"] = [[0, 0], [0.5, 0], [0.5 + h, 1], [1, 1]]
        c["low_a"] = [[0, 1], [0.5 - h, 1], [0.5, 0], [1, 0]]
    elif name == "drop":
        last = 1 - min(0.5, 1.0 / beats)                       # последний бит — «яма»
        e2 = min(0.03, 0.25 / beats)
        c["volume_a"] = [[0, 1], [last, 0.95], [last + e2, 0.04], [1, 0]]
        c["low_a"] = [[0, 1], [last * 0.4, 1], [last * 0.95, 0.08], [1, 0]]
        c["volume_b"] = [[0, 0], [last * 0.35, 0.18], [last, 0.42], [last + e2, 0.05], [1 - eps, 0.05], [1, 1]]
        c["filter_b"] = [[0, 0.5], [1 - eps * 2, 0.5], [1 - eps, 0], [1, 0]]
        c["low_b"] = [[0, 0], [1 - eps * 2, 0], [1 - eps, 1], [1, 1]]
    else:
        raise ValueError(name)
    return c


def flat_curves(c: dict):
    """Кривые в порядке движка: 10 списков точек."""
    out = []
    for d in "ab":
        for n in CURVES:
            pts = sorted(([min(1.0, max(0.0, float(t))), float(v)] for t, v in (c.get(f"{n}_{d}") or [])), key=lambda p: p[0])
            out.append(pts)
    return out


# ── план перехода ─────────────────────────────────────────────────────────

def _knots(ga, gb, wa, out0, in0, n, mult, steady):
    """Карта B на время перехода: доли B ложатся на реальные доли A (в секундах звучания)."""
    ia, ib = ga.index(out0), gb.index(in0)
    step = 4 if steady else 1
    pts, k, o0 = [], 0, wa.out(out0)
    while k < n - 1e-6:
        pts.append((wa.out(ga.time(ia + k)) - o0, gb.time(ib + k * mult)))
        k += step
    pts.append((wa.out(ga.time(ia + n)) - o0, gb.time(ib + n * mult)))
    return pts


def _after(knots, gb, rate, mode):
    """Темп B после перехода: «hold» — остаётся, «return» — плавно к родному за 16 тактов."""
    if mode == "hold" or abs(rate - 1) < 1e-4:
        return knots, (rate if mode == "hold" else 1.0)
    o, s = knots[-1]
    beat = 60.0 / max(40.0, gb.local_bpm(s))
    steps = RETURN_BEATS // 2
    for k in range(steps):
        x = (k + 0.5) / steps
        r = rate + (1 - rate) * x * x * (3 - 2 * x)
        o += 2 * beat / r
        s += 2 * beat
        knots.append((o, s))
    return knots, 1.0


def _strong_start(b: dict) -> bool:
    e, d = b.get("energy") or [], b.get("start", 0.0)
    if not e:
        return False
    i = int(d / b.get("energy_step", 1.0))
    head = e[i:i + 4]
    top = sorted(e)[int(len(e) * 0.8)]
    return bool(head) and max(head[:2]) >= top - 5.0


def _exit_point(a: dict, ga: Grid, lo: float, hi: float) -> float:
    """Первая доля A, на которой переход закончится. Поздние точки предпочтительнее: песню не режем зря."""
    cand = [(float(x["t"]), float(x.get("score", 0.5))) for x in (a.get("mix_out") or [])]
    cand += [(float(x["t"]), 0.6 * float(x.get("score", 0.5))) for x in (a.get("drops") or [])]
    last = ga.downbeat(hi, -1)
    cand.append((last, 0.15))
    best = None
    for t, s in cand:
        t = ga.downbeat(t)
        if lo - 1e-3 <= t <= hi + 1e-3:
            v = s + 1.6 * (t - lo) / max(1.0, hi - lo)
            if best is None or v > best[0]:
                best = (v, t)
    return best[1] if best else last


def auto_choice(a: dict, b: dict) -> tuple[str, int]:
    """(пресет, такты) по правилам «Авто»."""
    ga, gb = grid_of(a), grid_of(b)
    if ga is None or gb is None:
        return "fade", -1                                      # −1: 4 секунды без темпа
    r, _ = tempo_ratio(ga.bpm, gb.bpm)
    if abs(r - 1) > SYNC_AUTO:
        return ("cut", 0) if _strong_start(b) else ("fade", 2)
    if best_drop(b):
        return "drop", 4
    if keys_match(a.get("camelot", ""), b.get("camelot", "")):
        return "blend", 8
    return "rise", 4


def best_drop(b: dict, part: float = 0.4, sure: float = 0.5):
    ds = [d for d in (b.get("drops") or []) if d["t"] <= b.get("dur", 0) * part and d.get("score", 0) >= sure]
    return max(ds, key=lambda d: d["score"])["t"] if ds else None


def warnings(a: dict, b: dict, bars: int, preset: str) -> list[str]:
    out = []
    ga, gb = grid_of(a), grid_of(b)
    if ga is None or gb is None:
        out.append("Ритм определён ненадёжно, биты могут не совпасть")
    else:
        r, _ = tempo_ratio(ga.bpm, gb.bpm)
        if abs(r - 1) > SYNC_AUTO:
            out.append("Темпы сильно отличаются")
    if a.get("camelot") and b.get("camelot") and not keys_match(a["camelot"], b["camelot"]) \
            and bars > 4 and preset != "cut":
        out.append("Тональности не сочетаются, лучше короткий переход")
    return out


def plan(a: dict, b: dict, spec: dict | None = None, warp_a: Warp | None = None, a_from: float = 0.0) -> dict | None:
    """План перехода A -> B.

    spec — сохранённая настройка пары (None / mode «auto» — по правилам). warp_a — карта темпа, с которой A играет
    сейчас. a_from — секунда A, раньше которой начинать нельзя (там кончился прошлый переход).
    None — без сведения: B вступает сразу после конца A.
    """
    spec = spec or {}
    if not a or not b or spec.get("mode") == "off":
        return None
    wa = warp_a or Warp()
    custom = spec.get("mode") == "custom"
    ga, gb = grid_of(a), grid_of(b)
    end_a = min(a.get("end") or a["dur"], a["dur"])
    dur_b = b["dur"]
    after = spec.get("tempo_after") or "return"
    if custom:
        preset, bars = spec.get("preset") or "fade", int(spec.get("bars", 4))
        sync = bool(spec.get("tempo_sync", True))
        limit = SYNC_MANUAL
        if preset == "auto":
            preset, bars = auto_choice(a, b)
    else:
        preset, bars = auto_choice(a, b)
        sync, limit = True, SYNC_AUTO
        if spec.get("preset") in PRESETS:
            preset = spec["preset"]
    ratio, mult = tempo_ratio(ga.bpm * wa.rate_at(end_a * 0.8), gb.bpm) if ga and gb else (1.0, 1.0)
    sync = bool(sync and ga and gb and abs(ratio - 1) <= limit and preset != "cut" and bars != 0)
    fixed4 = bars == -1                                        # Fade 4 с без сетки
    lead = max(a_from + (MIN_PLAY if a_from > 0 else 1.0), 0.0)
    beats = max(0, bars) * 4
    free = custom and preset != "cut" and spec.get("beats")    # длина задана краями перехода: любая, хоть полбита
    if free:
        beats, fixed4 = min(MAX_BEATS, max(MIN_BEATS, float(spec["beats"]))), False
        bars = max(1, round(beats / 4))
        sync = bool(spec.get("tempo_sync", True) and ga and gb and abs(ratio - 1) <= limit)

    if custom:
        out0 = min(max(0.0, float(spec.get("out_start_sec", 0.0))), a["dur"] + GAP)
        in0 = min(max(-GAP, float(spec.get("in_start_sec", 0.0))), max(0.0, dur_b - 1.0))
        out0 = max(out0, a_from)
        if free:
            ia = (ga or FLAT).index(out0)
            room = (ga or FLAT).index(a["dur"] + GAP) - ia
            if gb:
                room = min(room, (gb.index(dur_b - 2) - gb.index(in0)) / (mult if sync else gb.bpm / (ga or FLAT).bpm))
            beats = max(MIN_BEATS, min(beats, room))
        elif ga and beats:                                     # переход не длиннее, чем осталось у A и B
            while beats > 4 and (ga.time(ga.index(out0) + beats) > a["dur"] + GAP
                                 or (gb and gb.time(gb.index(in0) + beats * mult) > dur_b - 2)):
                beats //= 2
    else:
        lo = max(a["dur"] * AUTO_EXIT, lead)
        if lo >= end_a - 0.5:
            return None                                        # A слишком короткий — сводить негде
        if fixed4 or ga is None or gb is None:
            ln = min(4.0, max(0.5, (end_a - lo)))
            out0, in0, beats, fixed4 = end_a - ln, float(b.get("start", 0.0)), 0, True
        elif preset == "cut":
            out0, in0 = _exit_point(a, ga, lo, end_a), _entry(b, gb)
        else:
            drop = best_drop(b) if preset == "drop" else None
            entry = _entry(b, gb)
            while True:
                t_end = _exit_point(a, ga, min(end_a, ga.time(ga.index(lo) + beats)), end_a)
                out0 = ga.time(ga.index(t_end) - beats)
                k = mult if sync else 1.0
                in0 = gb.time(gb.index(gb.downbeat(drop)) - beats * k) if drop is not None else entry
                ok = out0 >= lo - 0.05 and in0 >= -0.005 and gb.time(gb.index(in0) + beats * k) < dur_b * 0.6
                if ok or beats <= 4:
                    break
                beats //= 2
            if in0 < -0.005 or out0 < lead - 0.05:
                return _cut_plan(a, b, ga, gb, lead, end_a, wa)
            in0 = max(0.0, in0)
        bars = beats // 4

    if free:
        bars = max(1, round(beats / 4))
    if sync and beats:
        knots = _knots(ga, gb, wa, out0, in0, beats, mult, bool(a.get("steady") and b.get("steady") and wa.native))
        length = knots[-1][0]
        rate = (knots[-1][1] - knots[0][1]) / max(1e-6, length)
        if abs(rate - 1) < 2e-4:
            knots, final = [], 1.0
        else:
            knots, final = _after(knots, gb, rate, after)
        warp = Warp(in0, knots, final)
    else:
        rate = 1.0
        if preset == "cut" or (bars == 0 and not fixed4):
            preset, length, beats = "cut", 0.0, 0
        elif fixed4:
            length = 4.0 if custom else max(0.5, wa.out(end_a) - wa.out(out0))
            beats = length * 2
        else:
            grid = ga or FLAT
            length = wa.out(grid.time(grid.index(out0) + beats)) - wa.out(out0)
        warp = Warp(in0)
    curves = _identity()
    if length:
        saved = spec.get("curves") if custom else None
        curves = copy.deepcopy(saved) if saved and any(saved.values()) else preset_curves(preset, beats or 8, length)
    return {"preset": preset, "bars": int(bars) if not fixed4 else 0, "beats": beats, "out_start": out0,
            "in_start": in0, "length": length, "out_end": wa.src(wa.out(out0) + length), "in_end": warp.src(length),
            "warp": warp, "rate": rate, "sync": sync, "curves": curves, "tempo_after": after,
            "handoff": float(spec.get("handoff", 0.5 if preset in ("fade", "blend", "rise") else 1.0)) if custom
            else (0.5 if preset in ("fade", "blend", "rise") else 1.0),
            "auto": not custom, "free": bool(free), "a_dur": a["dur"], "gap": custom and out0 > a["dur"] - 1.0,
            "warnings": warnings(a, b, int(max(0, bars)), preset)}


def move_edge(a: dict, b: dict, p: dict, edge: str, o: float, free: bool = False) -> dict:
    """Потянули край перехода («start» / «end») в точку o (секунды от начала плана p; трек A — в родном темпе).

    Треки друг относительно друга не сдвигаются, второй край стоит на месте. free — любое место, даже внутри бита,
    иначе край липнет к долям. Возвращает поля записи: beats, bars, out_start_sec, in_start_sec.
    """
    ga, gb = grid_of(a) or FLAT, grid_of(b)
    i0, i1 = ga.index(p["out_start"]), ga.index(p["out_start"] + p["length"])
    x = ga.index(p["out_start"] + o)
    if not free:
        x = snap(ga, x)
    least = MIN_BEATS if free else 1.0
    out0, in0 = p["out_start"], p["in_start"]
    if edge == "end":
        i1 = min(ga.index(a["dur"] + GAP), i0 + MAX_BEATS, max(x, i0 + least))
    else:
        x = max(ga.index(0.0), i1 - MAX_BEATS, min(x, i1 - least))
        if p["sync"] and gb:
            m = tempo_ratio(ga.bpm, gb.bpm)[1]
            x = max(x, i0 + (gb.index(-GAP) - gb.index(in0)) / m)
            in0 = gb.time(gb.index(in0) + (x - i0) * m)
        else:
            x = max(x, ga.index(out0 - in0 - GAP))
            in0 += ga.time(x) - out0
        i0, out0 = x, ga.time(x)
    beats = round(i1 - i0, 4)
    return {"beats": beats, "bars": max(1, round(beats / 4)), "out_start_sec": round(max(0.0, out0), 4),
            "in_start_sec": round(max(-GAP, in0), 4)}


def snap(g: Grid, i: float) -> float:
    """Ближайшая доля; первая доля притягивает сильнее остальных."""
    bar = round((i - g.phase) / 4) * 4 + g.phase
    return bar if abs(i - bar) < .75 else round(i)


def _entry(b: dict, gb: Grid) -> float:
    t = gb.downbeat(b.get("start", 0.0) - 0.04, 1)
    return max(0.0, t)


def _cut_plan(a, b, ga, gb, lead, end_a, wa):
    t = ga.downbeat(end_a, -1)
    if t < lead:
        return None
    return {"preset": "cut", "bars": 0, "beats": 0, "out_start": t, "in_start": _entry(b, gb), "length": 0.0,
            "out_end": t, "in_end": _entry(b, gb), "warp": Warp(_entry(b, gb)), "rate": 1.0, "sync": False,
            "curves": _identity(), "tempo_after": "return", "handoff": 1.0, "auto": True, "warnings": []}


def spec_from_plan(p: dict, mode="custom") -> dict:
    """Запись для хранения (формат version 1)."""
    return {"version": 1, "mode": mode, "preset": p["preset"], "bars": int(p["bars"]),
            "out_start_sec": round(p["out_start"], 4), "in_start_sec": round(p["in_start"], 4),
            "handoff": p["handoff"], "tempo_sync": bool(p["sync"]), "tempo_after": p["tempo_after"],
            "curves": copy.deepcopy(p["curves"]), **({"beats": round(p["beats"], 4)} if p.get("free") else {})}


# ── умный порядок ─────────────────────────────────────────────────────────

def pair_cost(a: dict | None, b: dict | None) -> float:
    if not a or not b or not a.get("bpm") or not b.get("bpm"):
        return 1.0
    r, _ = tempo_ratio(a["bpm"], b["bpm"])
    c = min(2.0, abs(r - 1) / SYNC_AUTO)
    if a.get("camelot") and b.get("camelot"):
        na, nb = int(a["camelot"][:-1]), int(b["camelot"][:-1])
        d = min((na - nb) % 12, (nb - na) % 12) + (a["camelot"][-1] != b["camelot"][-1])
        c += 0.0 if keys_match(a["camelot"], b["camelot"]) else 0.15 * d
    return c


def smart_order(ans: list) -> list[int]:
    """Порядок индексов: соседи близки по темпу и Camelot. Первый трек остаётся первым."""
    n = len(ans)
    if n < 3:
        return list(range(n))
    cost = [[pair_cost(x, y) for y in ans] for x in ans]
    left, order = set(range(1, n)), [0]
    while left:
        k = min(left, key=lambda j: (cost[order[-1]][j], j))
        left.remove(k)
        order.append(k)
    for _ in range(4):                                         # 2-opt: развороты кусков, пока становится лучше
        better = False
        for i in range(1, n - 1):
            for j in range(i + 1, n):
                old = cost[order[i - 1]][order[i]] + (cost[order[j]][order[j + 1]] if j + 1 < n else 0)
                new = cost[order[i - 1]][order[j]] + (cost[order[i]][order[j + 1]] if j + 1 < n else 0)
                if new < old - 1e-9:
                    order[i:j + 1] = order[i:j + 1][::-1]
                    better = True
        if not better:
            break
    return order
