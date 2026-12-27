# mix_analysis.py
"""
Анализ треков для «Микса»: темп и сетка битов, первые доли, тональность (Camelot), дропы, точки выхода, волна.

Считает отдельный процесс (python mix_analysis.py --worker) с низким приоритетом, по одному треку; когда очередь
пуста, процесс завершается и отдаёт память. Результат — ~/Echoes/mix/analysis/*.json. Громкость (LUFS) и пик меряет и
хранит loudness.LoudnessStore плеера. Ручные правки темпа лежат отдельно (edits.json), повторный анализ их не трогает.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import threading
from collections import OrderedDict
from pathlib import Path

if __name__ == "__main__":                                     # встроенный Python не добавляет папку скрипта сам
    sys.path.insert(0, str(Path(__file__).resolve().parent))

VERSION = 1
WAVE_FPS = 50
OFF = 0.0                                                  # где пик атаки относительно самого удара, с


def file_key(path: str) -> str:
    try:
        st = os.stat(path)
        sig = f"{path}|{st.st_size}|{int(st.st_mtime)}|{VERSION}"
    except OSError:
        sig = f"{path}|{VERSION}"
    return hashlib.sha1(sig.encode("utf-8", "ignore")).hexdigest()[:24]


# ── расчёт (в отдельном процессе) ─────────────────────────────────────────

def _rms_db(x, n):
    import numpy as np
    k = len(x) // n
    return 10 * np.log10(np.mean(x[:k * n].reshape(k, n) ** 2, 1) + 1e-10) if k else np.zeros(0)


def analyze(path: str) -> dict:
    import numpy as np
    from scipy.signal import butter, sosfilt

    import beat_analysis as ba
    import daw_dsp
    import mix_core
    keep = {}
    real = ba.decode

    def once(p, *a, **k):
        keep["x"] = real(p, *a, **k)
        return keep["x"]
    ba.decode = once
    try:
        r = ba.analyze(path)
    finally:
        ba.decode = real
    x, sr = keep["x"], ba.SR
    dur = len(x) / sr
    beats = np.asarray(r["beats"], float) / 1000.0
    phase = int(r["phase"])
    B = ba._bands(x)
    L = np.log1p(B * 1e4)
    fl = np.maximum(0, L - np.vstack([L[:1], L[:1], L[:-2]]))
    fl_low, fl = fl[:, ba._filterbank()[1] < 180].sum(1), fl.sum(1)
    del B
    fps = ba.FPS

    def on_grid(bt):
        """Во сколько раз атак на долях больше, чем в среднем (1 — ритма нет)."""
        near = np.convolve(fl, np.ones(5) / 5, "same")
        i = np.clip(np.round((bt + OFF) * fps).astype(int), 0, len(near) - 1)
        return float(near[i].mean() / (near.mean() + 1e-9))
    steady, bpm = bool(r["steady"]), float(r["bpm"])
    score = on_grid(beats) if len(beats) > 8 else 0.0

    def bar_phase(bt, now=None):
        """Какая из четырёх долей первая: на ней вступает бас и меняется звучание, малый — на второй и четвёртой.
        now — выбор beat_analysis: меняем его, только если признаки явно за другую долю."""
        i = np.clip(np.round((bt + OFF) * fps).astype(int), 0, len(fl) - 1)
        lo_, all_ = np.convolve(fl_low, np.ones(5) / 5, "same")[i], np.convolve(fl, np.ones(5) / 5, "same")[i]
        seg = np.stack([L[a_:max(a_ + 1, b_)].mean(0) for a_, b_ in zip(i[:-1], i[1:])])
        nov = np.zeros(len(bt))                                # насколько две доли после отличаются от двух до
        nov[2:len(seg) - 1] = np.abs(seg[2:-1] + seg[3:] - seg[1:-2] - seg[:-3]).sum(1)

        def z(v):
            v = np.array([v[p::4].mean() for p in range(4)])
            return (v - v.mean()) / (v.mean() + 1e-9)
        sc = z(lo_) + z(nov) + 0.5 * np.roll(z(all_ - lo_), -1)
        best_ = int(np.argmax(sc))
        return best_ if now is None or sc[best_] - sc[now] > 0.35 else now

    def refine(bt):
        """Ровная сетка по самим атакам: робастная прямая через ближайшие пики — убирает сдвиг на длинном треке."""
        k, per_ = np.arange(len(bt)), float(np.median(np.diff(bt)))
        fit = np.polyfit(k, bt, 1)
        for w in (0.05, 0.03):
            c = np.round((np.polyval(fit, k) + OFF) * fps).astype(int)
            r_ = max(2, int(w * fps))
            ok = (c > r_) & (c < len(fl) - r_ - 1)
            if ok.sum() < 16:
                return bt
            win = fl[c[ok][:, None] + np.arange(-r_, r_ + 1)]
            pk_, val = win.argmax(1) - r_, win.max(1)
            good = val > np.median(val)
            fit = np.polyfit(k[ok][good], (c[ok][good] + pk_[good]) / fps - OFF, 1, w=np.sqrt(val[good]))
        if abs(fit[0] / per_ - 1) > 0.002:
            return bt
        out_ = np.polyval(fit, np.arange(-1, len(bt) + 1))
        lead = int(out_[0] < 0)
        out_ = out_[lead:]
        return out_[out_ < dur]
    if len(beats) > 16:
        per = 60.0 / bpm                                       # сетка верная, но сдвинута на 1/4 или 1/2 доли
        for q in (0.25, 0.5, 0.75):
            bt = beats + q * per
            bt = np.concatenate([[bt[0] - per], bt]) if bt[0] >= per else bt
            bt = bt[bt < dur]
            sc = on_grid(bt)
            if sc > score * 1.12:
                beats, score = bt, sc
                phase = bar_phase(bt)
        if steady:
            bt = refine(beats)
            if on_grid(bt) >= score * 0.995:
                j = int(round((float(beats[phase]) - bt[0]) / per)) % 4
                beats, score, phase = bt, on_grid(bt), j
                bpm = 60.0 / float(np.mean(np.diff(bt)))
        phase = bar_phase(beats, phase)
        # «живой» темп: доли плавают — берём след, только если атаки ложатся на него заметно лучше ровной сетки
        try:
            tb = np.asarray(ba._track_beats(fl, bpm), float) / fps - OFF
            tb = tb[(tb >= 0) & (tb < dur)]
            if len(tb) > 24:
                k = np.arange(len(tb))
                half = 6                                       # сглаживание: местная прямая по 13 долям
                sm = np.array([np.polyval(np.polyfit(k[max(0, i - half):i + half + 1] - i,
                                                     tb[max(0, i - half):i + half + 1], 1), 0) for i in k])
                away = np.abs(tb - np.polyval(np.polyfit(k, tb, 1), k)).max()
                if np.min(np.diff(sm)) > 0.2 and away > 0.05 and np.std(tb - sm) < 0.02 and on_grid(sm) > score * 1.18:
                    beats, steady, score = sm, False, on_grid(sm)
                    bpm = 60.0 / float(np.median(np.diff(sm)))
                    phase = bar_phase(sm)
        except (ValueError, np.linalg.LinAlgError) as e:
            print("[mix] track beats:", e, file=sys.stderr)
    L = None                                                   # память больше не нужна
    conf = float(np.clip((score - 1.0) / 1.0, 0, 1))
    down = beats[phase::4]
    # энергия: весь спектр и бас < 150 Гц
    step = sr // WAVE_FPS
    lowx = sosfilt(butter(4, 150, "low", fs=sr, output="sos"), x).astype(np.float32)
    tot, low = _rms_db(x, step), _rms_db(lowx, step)
    k = len(x) // step
    pk = np.abs(x[:k * step]).reshape(k, step).max(1)
    pl = np.abs(lowx[:k * step]).reshape(k, step).max(1)
    top = max(1e-4, float(np.percentile(pk, 99.5)))
    loud = np.nonzero(tot > max(-60.0, float(np.percentile(tot, 90)) - 40))[0]
    start = float(loud[0]) / WAVE_FPS if len(loud) else 0.0
    end = float(loud[-1] + 1) / WAVE_FPS if len(loud) else dur

    def lvl(v, t0, t1):
        a, b = int(max(0, t0) * WAVE_FPS), int(min(dur, t1) * WAVE_FPS)
        return float(10 * np.log10(np.mean(10 ** (v[a:b] / 10)) + 1e-10)) if b > a else -100.0
    drops, outs = [], []
    if len(down) > 6:
        bar = float(np.median(np.diff(down)))
        hi_tot = float(np.percentile(tot, 75))
        for i in range(1, len(down) - 2):
            t = float(down[i])
            if t - start < 2 * bar:
                continue
            la = min(lvl(low, t, t + bar), lvl(low, t + bar, t + 2 * bar) + 3)      # громко сразу, а не через такт
            ta = min(lvl(tot, t, t + bar), lvl(tot, t + bar, t + 2 * bar) + 3)
            lb, tb_ = lvl(low, t - bar, t), lvl(tot, t - bar, t)
            lh, lt = lvl(low, t - 0.5 * bar, t), lvl(tot, t - 8 * bar, t)
            dl, dt = la - min(lb, lh), ta - tb_
            if dl > 6 and dt > 2 and ta > hi_tot - 4 and ta > lt + 0.5:
                drops.append((t, 0.25 + dl / 40 + dt / 20 + max(0, ta - lt) / 20))
            b4, a4 = lvl(tot, t - 4 * bar, t), lvl(tot, t, t + 4 * bar)
            bl4, al4 = lvl(low, t - 4 * bar, t), lvl(low, t, t + 4 * bar)
            fall = max(b4 - a4, (bl4 - al4) * 0.5)
            if fall > 2.5:
                outs.append((t, min(1.0, 0.2 + fall / 12)))
        for s in r.get("sections") or []:                      # границы частей песни
            try:
                t = float(down[np.argmin(np.abs(down - float(s["s"]) / 1000.0))])
            except (KeyError, TypeError, ValueError):
                continue
            outs.append((t, 0.35))

        def best(v, gap):
            res = []
            for t, sc in sorted(v, key=lambda q: -q[1]):
                if all(abs(t - u) > gap for u, _ in res):
                    res.append((t, sc))
            return [{"t": round(t, 4), "score": round(min(1.0, s), 3)} for t, s in sorted(res)]
        drops, outs = best(drops, 4 * bar), best(outs, 2 * bar)
    ch = daw_dsp.chroma(x, sr)
    key = daw_dsp.detect_key(ch)
    sec = _rms_db(x, sr)

    def u8(v):
        return base64.b64encode(np.clip(v / top * 255, 0, 255).astype(np.uint8).tobytes()).decode()
    return {"v": VERSION, "dur": round(dur, 4), "bpm": round(bpm, 3), "conf": round(conf, 3), "steady": steady,
            "beats": [round(float(b), 4) for b in beats], "downbeats": [round(float(b), 4) for b in down],
            "key": key["name"], "camelot": mix_core.camelot(key["tonic"], key["mode"] == "major"),
            "key_conf": key["conf"], "start": round(start, 3), "end": round(min(end, dur), 3), "drops": drops,
            "mix_out": outs, "energy": [round(float(v), 1) for v in sec], "energy_step": 1.0,
            "wave_fps": WAVE_FPS, "wave": u8(pk), "wave_low": u8(pl)}


def _worker():
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetPriorityClass(ctypes.c_void_p(k.GetCurrentProcess()), 0x4000)       # BELOW_NORMAL
    out = sys.stdout
    sys.stdout = sys.stderr
    for line in sys.stdin:
        try:
            job = json.loads(line)
        except ValueError:
            continue
        try:
            res = analyze(job["path"])
            f = Path(job["out"])
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(res, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, f)
            msg = {"path": job["path"], "ok": True}
        except Exception as e:                                 # noqa: BLE001
            msg = {"path": job["path"], "ok": False, "err": str(e)[:200]}
        out.write(json.dumps(msg) + "\n")
        out.flush()


# ── хранилище и очередь (в плеере) ────────────────────────────────────────

class AnalysisStore:
    """Кэш анализа и фоновая очередь. on_ready(path) вызывается из фонового потока."""

    KEEP = 24                                                  # полных разборов в памяти (≈50 КБ каждый)

    def __init__(self, root: Path, on_ready=None, python: str | None = None):
        self.root, self.on_ready = Path(root), on_ready
        self.dir = self.root / "analysis"
        self.python = python or sys.executable
        self._mem: OrderedDict = OrderedDict()
        self._head: dict = {}                                  # path -> (bpm, camelot, conf) для строк списка
        self._bad: set = set()
        self._queue: list[str] = []
        self._now = ""
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._thread = None
        self._proc = None
        self._closed = False
        self._epoch = 0
        self._bpm_file = self.root / "index.json"
        try:
            self._index = json.loads(self._bpm_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._index = {}
        try:
            self.edits = json.loads((self.root / "edits.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.edits = {}

    # чтение
    def get(self, path: str) -> dict | None:
        path = str(path)
        with self._lock:
            if path in self._mem:
                self._mem.move_to_end(path)
                return self._mem[path]
        try:
            d = json.loads((self.dir / f"{file_key(path)}.json").read_text(encoding="utf-8"))
            if d.get("v") != VERSION:
                return None
        except (OSError, ValueError):
            return None
        d = apply_edit(d, self.edits.get(path))
        with self._lock:
            self._mem[path] = d
            while len(self._mem) > self.KEEP:
                self._mem.popitem(last=False)
        self._remember(path, d)
        return d

    def _remember(self, path, d):
        self._head[path] = (d["bpm"], d["camelot"], d["conf"])

    def head(self, path: str):
        """(bpm, camelot, conf) | «wait» | «bad» | None — быстро, без чтения больших файлов в отрисовке."""
        path = str(path)
        h = self._head.get(path)
        if h is not None:
            return h
        if path in self._bad:
            return "bad"
        with self._lock:
            if path == self._now or path in self._queue:
                return "wait"
        i = self._index.get(path)
        if i and i.get("k") == file_key(path):
            d = {"bpm": i["bpm"], "camelot": i["camelot"], "conf": i["conf"]}
            e = self.edits.get(path) or {}
            h = (edited_bpm(d["bpm"], e), d["camelot"], 1.0 if e else d["conf"])
            self._head[path] = h
            return h
        return None

    # правки пользователя
    def set_edit(self, path: str, **kw):
        path = str(path)
        e = dict(self.edits.get(path) or {})
        e.update(kw)
        e = {k: v for k, v in e.items() if v not in (None, 0, 0.0) and not (k == "mult" and v == 1)}
        if e:
            self.edits[path] = e
        else:
            self.edits.pop(path, None)
        self._save("edits.json", self.edits)
        with self._lock:
            self._mem.pop(path, None)
        self._head.pop(path, None)
        self.get(path)

    def _save(self, name, data):
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            tmp = self.root / (name + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.root / name)
        except OSError as e:
            print("[mix] save:", e)

    # очередь
    def request(self, paths, urgent=False, again=False):
        new = []
        for p in paths:
            p = str(p)
            if not p or p.startswith("stream:") or (p in self._bad and not again):
                continue
            if not again and (isinstance(self.head(p), tuple) or (self.dir / f"{file_key(p)}.json").exists()):
                continue
            new.append(p)
        if not new:
            return 0
        with self._lock:
            if self._closed:
                return 0
            for p in new:
                self._bad.discard(p)
                if p in self._queue:
                    if not urgent:
                        continue
                    self._queue.remove(p)
                elif p == self._now:
                    continue
                self._queue.insert(new.index(p), p) if urgent else self._queue.append(p)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="echoes-mix-analysis", daemon=True)
                self._thread.start()
            self._wake.notify_all()
        return len(new)

    def pending(self) -> int:
        with self._lock:
            return len(self._queue) + bool(self._now)

    def cancel(self):
        """Остановить очередь: текущий трек тоже бросаем (процесс закрывается)."""
        with self._lock:
            self._queue.clear()
            self._epoch += 1
            p = self._proc
        if p is not None:
            try:
                p.kill()
            except OSError:
                pass

    def close(self):
        self._closed = True
        self.cancel()

    def _spawn(self):
        exe = self.python
        flags = 0x08000000 if os.name == "nt" else 0
        env = dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", PYTHONIOENCODING="utf-8")
        return subprocess.Popen([exe, str(Path(__file__).resolve()), "--worker"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                creationflags=flags, env=env, cwd=str(Path(__file__).resolve().parent))

    def _run(self):
        dirty = 0
        while True:
            with self._lock:
                if not self._queue:
                    self._now = ""
                    self._wake.wait(3.0)                        # очередь пуста — процесс закрываем, память отдаём
                    if not self._queue:
                        p, self._proc, self._thread = self._proc, None, None
                        break
                path = self._now = self._queue.pop(0)
                epoch = self._epoch
            ok = False
            try:
                if self._proc is None or self._proc.poll() is not None:
                    self._proc = self._spawn()
                p = self._proc
                p.stdin.write(json.dumps({"path": path, "out": str(self.dir / f"{file_key(path)}.json")}) + "\n")
                p.stdin.flush()
                line = p.stdout.readline()
                ok = bool(line) and bool(json.loads(line).get("ok"))
            except (OSError, ValueError) as e:
                print("[mix] analysis:", e)
            with self._lock:
                stopped = epoch != self._epoch
                self._now = ""
            if ok:
                self._mem.pop(path, None)
                self._head.pop(path, None)
                d = self.get(path)
                if d:
                    raw = d.get("_raw_bpm", d["bpm"])
                    self._index[path] = {"k": file_key(path), "bpm": raw, "camelot": d["camelot"],
                                         "conf": d.get("_raw_conf", d["conf"])}
                    dirty += 1
            elif not stopped:
                self._bad.add(path)
            if dirty and (dirty >= 20 or not self._queue):
                self._save("index.json", self._index)
                dirty = 0
            if self.on_ready and not self._closed:
                self.on_ready(path)
        if p is not None:
            try:
                p.stdin.close()
                p.wait(3)
            except (OSError, subprocess.TimeoutExpired):
                p.kill()
        if self.on_ready and not self._closed:
            self.on_ready("")


def edited_bpm(bpm, e):
    return float(e["bpm"]) if e.get("bpm") else bpm * float(e.get("mult", 1))


def apply_edit(d: dict, e: dict | None) -> dict:
    """Ручные правки поверх анализа: ×2 / ÷2, свой BPM, сдвиг первой доли."""
    if not e:
        return d
    d = dict(d)
    d["_raw_bpm"], d["_raw_conf"] = d["bpm"], d["conf"]
    beats = list(d["beats"])
    phase = next((i for i, b in enumerate(beats) if d["downbeats"] and abs(b - d["downbeats"][0]) < 1e-3), 0)
    m = float(e.get("mult", 1))
    if e.get("bpm") and beats:
        p = 60.0 / float(e["bpm"])
        t0 = beats[phase]
        k0 = int(t0 / p)
        beats = [t0 + (k - k0) * p for k in range(int((d["dur"] - t0) / p) + k0 + 1)]
        beats, phase, d["steady"] = [b for b in beats if b >= 0], k0 % 4, True
    elif m > 1:
        out = []
        for a, b in zip(beats, beats[1:]):
            out += [a, (a + b) / 2]
        beats, phase = out + beats[-1:], phase * 2
    elif m < 1:
        phase_ = phase % 2
        beats, phase = beats[phase_::2], phase // 2
    d["beats"], d["bpm"] = [round(b, 4) for b in beats], round(edited_bpm(d["bpm"], e), 3)
    phase = (phase + int(e.get("shift", 0))) % 4
    d["downbeats"] = d["beats"][phase::4]
    d["conf"] = 1.0
    return d


if __name__ == "__main__" and "--worker" in sys.argv:
    _worker()
