# card_master.py
"""
«Музыка на телефон», тяжёлая часть: то, на что не хватит процессора телефона, ПК делает при выгрузке на карту.

  * analyze()  — разбор трека: срезаны ли пики (клиппинг), баланс баса и верха (средний спектр), пик.
                 Результат кэшируется в ~/Echoes/card_tone.json (по пути, размеру и времени файла).
  * tones()    — «тональное выравнивание»: мягкая поправка каждого трека к медиане медиатеки
                 (полка баса и наклон верха, не больше ±3 дБ) → в echoes_index.json как "tq": [бас, верх];
                 ECHOES Lite применяет её, если включено «Выравнивать тембр».
  * master()   — копия без потерь (FLAC/WAV) для телефона: 24 бит и > 48 кГц → 16 бит / 44,1 кГц
                 (длинный фильтр Кайзера + треугольный дизер), по желанию — восстановление срезанных пиков (adeclip)
                 с запасом −3 дБ; ReplayGain в тегах поправляется на этот запас.
MP3/AAC не трогаем: перекодирование с потерями испортит больше, чем исправит.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path

LOSSLESS = {".flac", ".wav"}
CACHE = Path(os.path.expanduser("~/Echoes")) / "card_tone.json"
VER = 2                              # версия разбора: сменится — кэш пересчитается
DECLIP_HEADROOM = 3.0                # дБ запаса под восстановленные пики
CLIP_RATE = 0.5                      # срезанных участков в секунду, с которых трек считается пережатым
TONE_MAX = 3.0                       # самая большая поправка тембра, дБ
TONE_SHARE = 0.5                     # доля разницы с медианой: полностью «выравнивать» — значит убить замысел
_lock = threading.Lock()
_NOWIN = 0x08000000 if os.name == "nt" else 0


def ffmpeg() -> str | None:
    try:
        import daw_dsp
        f = daw_dsp.ffmpeg_exe()
        if f:
            return f
    except Exception:                                                 # noqa: BLE001
        pass
    import shutil
    return shutil.which("ffmpeg")


def probe(path: str) -> dict:
    """{"sr", "bits", "ch"} по заголовку файла (mutagen — быстро, без ffprobe)."""
    try:
        import mutagen
        f = mutagen.File(path)
        i = getattr(f, "info", None)
        return {"sr": int(getattr(i, "sample_rate", 0) or 0), "bits": int(getattr(i, "bits_per_sample", 0) or 0),
                "ch": int(getattr(i, "channels", 2) or 2)}
    except Exception:                                                 # noqa: BLE001
        return {"sr": 0, "bits": 0, "ch": 2}


# ── разбор ── #

def _decode(ff: str, path: str, sr: int):
    """Поток float32 стерео частоты sr кусками по секунде."""
    import numpy as np
    cmd = [ff, "-v", "error", "-nostdin", "-i", str(path), "-vn", "-ac", "2", "-ar", str(sr), "-f", "f32le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_NOWIN)
    try:
        step = sr * 2 * 4
        while True:
            b = p.stdout.read(step)
            if not b:
                break
            yield np.frombuffer(b[: len(b) // 8 * 8], np.float32).reshape(-1, 2)
    finally:
        p.stdout.close()
        p.kill()
        p.wait()


def measure(path: str, ff: str | None = None) -> dict | None:
    """Разбор без кэша: {"cl": срезов в секунду, "b": бас к середине, дБ, "t": верх к середине, дБ, "pk": пик}."""
    import numpy as np
    ff = ff or ffmpeg()
    if not ff:
        return None
    sr = 44100
    win = 4096
    hann = np.hanning(win).astype(np.float32)
    acc = np.zeros(win // 2 + 1)
    frames = 0
    chunks = []                                                       # (пик куска, срезов в нём)
    secs = 0.0
    tail = np.zeros((0, 2), np.float32)
    for x in _decode(ff, path, sr):
        secs += len(x) / sr
        a = np.abs(x)
        m = float(a.max()) if len(a) else 0.0
        runs = 0
        if m > 0.5:                                                   # участки «на потолке» по 3+ отсчёта подряд
            hit = (a >= m * 0.9995).astype(np.int8)
            for c in range(2):
                d = np.diff(np.concatenate(([0], hit[:, c], [0])))
                st, en = np.flatnonzero(d == 1), np.flatnonzero(d == -1)
                runs += int(np.count_nonzero(en - st >= 3))
        chunks.append((m, runs))
        mono = np.concatenate((tail, x)).mean(axis=1)
        n = len(mono) // win
        if n:
            f = mono[: n * win].reshape(n, win)
            loud = np.sqrt((f * f).mean(axis=1)) > 1e-3                # тишину в средний спектр не берём
            if loud.any():
                s = np.abs(np.fft.rfft(f[loud] * hann, axis=1)) ** 2
                acc += s.sum(axis=0)
                frames += int(loud.sum())
        tail = np.concatenate((tail, x))[n * win:] if n else np.concatenate((tail, x))
    if not chunks or secs < 1:
        return None
    pk = max(m for m, _ in chunks)
    clip = sum(r for m, r in chunks if m >= pk * 0.98) / secs if pk > 0.7 else 0.0
    out = {"cl": round(clip, 3), "pk": round(pk, 5), "b": 0.0, "t": 0.0}
    if frames:
        hz = np.fft.rfftfreq(win, 1 / sr)

        def band(lo, hi):
            return float(acc[(hz >= lo) & (hz < hi)].mean()) + 1e-30
        mid = band(300, 3000)
        out["b"] = round(10 * np.log10(band(40, 150) / mid), 2)
        out["t"] = round(10 * np.log10(band(4000, 12000) / mid), 2)
    return out


def _load() -> dict:
    try:
        with open(CACHE, encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) and v.get("v") == VER else {"v": VER}
    except (OSError, ValueError):
        return {"v": VER}


def _save(c: dict) -> None:
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_name(CACHE.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False)
        os.replace(tmp, CACHE)
    except OSError as e:
        print("[card] tone cache:", e)


def _stamp(path: str) -> str:
    try:
        st = os.stat(path)
        return f"{st.st_size}:{int(st.st_mtime)}"
    except OSError:
        return ""


def analyze_many(paths: list[str], cancel=None, progress=None) -> dict[str, dict]:
    """Разбор с кэшем: путь → результат measure(). progress(i, n, путь) — по ходу."""
    with _lock:
        c = _load()
    tr = c.setdefault("tracks", {})
    out, todo = {}, []
    for p in paths:
        e = tr.get(os.path.normcase(os.path.abspath(p)))
        if isinstance(e, dict) and e.get("s") == _stamp(p):
            out[p] = e
        else:
            todo.append(p)
    ff = ffmpeg() if todo else None
    for i, p in enumerate(todo):
        if cancel is not None and cancel.is_set():
            break
        if progress:
            progress(i, len(todo), p)
        try:
            r = measure(p, ff)
        except Exception as e:                                        # noqa: BLE001
            print("[card] measure:", p, e)
            r = None
        if r is None:
            continue
        r["s"] = _stamp(p)
        out[p] = r
        tr[os.path.normcase(os.path.abspath(p))] = r
        if i % 20 == 19:
            with _lock:
                _save(c)
    if todo:
        with _lock:
            _save(c)
    return out


def cached(path: str) -> dict | None:
    e = (_load().get("tracks") or {}).get(os.path.normcase(os.path.abspath(path)))
    return e if isinstance(e, dict) and e.get("s") == _stamp(path) else None


def tones(stats: dict[str, dict]) -> dict[str, list[float]]:
    """Путь → [бас, верх], дБ: половина разницы с медианой медиатеки, не больше ±3, шаг 0,5; мелочь — не пишем."""
    vals = [v for v in stats.values() if isinstance(v, dict) and "b" in v]
    if len(vals) < 8:                                                 # не с чем сравнивать
        return {}

    def median(k):
        s = sorted(v[k] for v in vals)
        return s[len(s) // 2]
    mb, mt = median("b"), median("t")
    out = {}
    for p, v in stats.items():
        if not isinstance(v, dict) or "b" not in v:
            continue
        b = max(-TONE_MAX, min(TONE_MAX, TONE_SHARE * (mb - v["b"])))
        t = max(-TONE_MAX, min(TONE_MAX, TONE_SHARE * (mt - v["t"])))
        b, t = round(b * 2) / 2, round(t * 2) / 2
        if abs(b) >= 0.5 or abs(t) >= 0.5:
            out[p] = [b, t]
    return out


# ── копия для телефона ── #

def plan_for(path: str, declip: bool, info: dict | None = None, stats: dict | None = None) -> dict:
    """Что делать с файлом: {"down": bool, "declip": bool}. Только FLAC/WAV."""
    if Path(path).suffix.lower() not in LOSSLESS:
        return {"down": False, "declip": False}
    info = info or probe(path)
    down = info.get("bits", 0) > 16 or info.get("sr", 0) > 48000
    dc = bool(declip and stats and stats.get("cl", 0) >= CLIP_RATE)
    return {"down": down, "declip": dc}


def master(src: str, dst: str, todo: dict) -> bool:
    """Собрать копию для телефона в dst (то же расширение). False — не вышло, брать оригинал."""
    ff = ffmpeg()
    if not ff or not (todo.get("down") or todo.get("declip")):
        return False
    out_sr = 44100                                                    # родная частота телефона: ему не пересчитывать
    chain = ["aformat=sample_fmts=fltp"]
    if todo.get("declip"):
        chain += ["adeclip=window=55:overlap=75:arorder=8:threshold=10:hsize=1000", f"volume=-{DECLIP_HEADROOM}dB"]
    chain.append(f"aresample={out_sr}:filter_size=128:phase_shift=12:cutoff=0.96:kaiser_beta=12:dither_method=triangular")
    chain.append("aformat=sample_fmts=s16")
    codec = ["-c:a", "flac", "-compression_level", "8"] if dst.lower().endswith(".flac") else ["-c:a", "pcm_s16le"]
    cmd = [ff, "-v", "error", "-nostdin", "-y", "-i", src, "-map", "0:a:0", "-map_metadata", "0",
           "-af", ",".join(chain), *codec, dst]
    try:
        r = subprocess.run(cmd, capture_output=True, creationflags=_NOWIN, timeout=1800)
    except (OSError, subprocess.TimeoutExpired) as e:
        print("[card] master:", e)
        return False
    if r.returncode != 0 or not os.path.isfile(dst) or os.path.getsize(dst) < 1024:
        print("[card] master:", r.stderr.decode("utf-8", "replace")[-300:])
        return False
    if todo.get("declip") and dst.lower().endswith(".flac"):
        m = measure(dst, ff)
        _fix_rg(dst, DECLIP_HEADROOM, m["pk"] if m else None)
    return True


def _fix_rg(path: str, db: float, peak: float | None) -> None:
    """После −db запаса громкость по ReplayGain должна остаться прежней: усиление +db, пик — измеренный заново."""
    try:
        from mutagen.flac import FLAC
        f = FLAC(path)
        for g in ("REPLAYGAIN_TRACK_GAIN", "REPLAYGAIN_ALBUM_GAIN"):
            if g in f:
                v = float(str(f[g][0]).lower().replace("db", "").strip())
                f[g] = f"{v + db:+.2f} dB"
        if peak is not None and "REPLAYGAIN_TRACK_PEAK" in f:
            f["REPLAYGAIN_TRACK_PEAK"] = f"{peak:.6f}"
        if "REPLAYGAIN_ALBUM_PEAK" in f:                              # пик альбома не меньше пика трека
            f["REPLAYGAIN_ALBUM_PEAK"] = f"{max(float(f['REPLAYGAIN_ALBUM_PEAK'][0]), peak or 0):.6f}"
        f.save()
    except Exception as e:                                            # noqa: BLE001
        print("[card] rg:", e)
