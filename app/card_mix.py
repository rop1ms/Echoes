# card_mix.py
"""
«Микс» на телефоне: переходы, сведённые здесь, на ПК.

Старому телефону не по силам растягивать и сводить две песни на ходу, поэтому ECHOES делает это сам, тем же движком,
что играет «Микс» в плеере, и кладёт на карту готовые кусочки: .mix/<отпечаток>.mp3 (или .flac, если одна из песен без
потерь). ECHOES Lite играет песню A, в нужный миг переходит на кусочек, а с его конца — на песню B.

Кусочек начинается чистой A и кончается чистой B (по LEAD секунд): по этому запасу телефон сам находит точное место
стыка, сравнив звук, — перемотка MP3 на старом Android промахивается на десятки миллисекунд. B к концу кусочка всегда
в родном темпе. Опись — echoes_mix.json: pairs = [[A, B, кусочек, где он начинается в A, где кончается в B, длина]], мс.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

import card_id
import card_sync as cs

FILE, DIR = "echoes_mix.json", ".mix"
LEAD = 2.0                                 # с чистой A в начале и чистой B в конце
VER = 1
WORKERS = 3
ANALYZE_WAIT = 90                          # с без единого нового разбора — дальше не ждём


@dataclass
class Pair:
    a: dict
    b: dict
    na: str                                # имена на карте
    nb: str
    scope: str
    first: bool                            # A стоит в списке первой: до неё переходов нет
    prev: "Pair | None" = None
    end_b: float = 0.0                     # секунда B, с которой она снова играет сама
    clip: str = ""


@dataclass
class Result:
    pairs: int = 0
    made: int = 0
    skipped: list = field(default_factory=list)    # (A, B, почему)
    cancelled: bool = False


def lists(win) -> list[tuple[str, str, list[dict]]]:
    """(ключ, название, треки) всех плейлистов и альбомов, где включён «Микс»."""
    mix = getattr(win, "mix", None)
    if mix is None:
        return []
    out = []
    for name, v in (win.playlists or {}).items():
        scope = str(v.get("mix_id") or "") if isinstance(v, dict) else ""
        if mix.is_on(scope):
            out.append((scope, str(name), [t for t in cs._pl_tracks(v) if isinstance(t, dict)]))
    for a in (getattr(getattr(win, "_ya", None), "_albums", None) or {}).values():
        scope = mix.album_scope(a.get("name", ""))
        if mix.is_on(scope):
            out.append((scope, str(a.get("name")), list(a.get("tracks") or [])))
    return out


def pairs(win, names: dict[str, str]) -> list[Pair]:
    """Соседние песни, обе из которых есть на карте. names: ключ пути → имя на карте. Одна пара — один переход."""
    mix, out, seen = win.mix, [], set()
    for scope, _n, tracks in lists(win):
        prev = None
        on = [(t, names.get(cs.key(cs._pl_path(t)))) for t in tracks]
        for i, ((a, na), (b, nb)) in enumerate(zip(on, on[1:])):
            if not na or not nb or na == nb or (na, nb) in seen or mix.mode(scope, a, b) == "off":
                prev = None
                continue
            seen.add((na, nb))
            prev = Pair(a, b, na, nb, scope, i == 0, prev)
            out.append(prev)
    return out


def estimate(ps: list[Pair]) -> int:
    """Примерно сколько байт займут переходы."""
    return sum(5_000_000 if _codec(p) == ".flac" else 1_600_000 for p in ps)


def _codec(p: Pair) -> str:
    return ".flac" if card_id.lossless(p.na) or card_id.lossless(p.nb) else ".mp3"


def _format(path) -> tuple[int, int]:
    try:
        import mutagen
        i = mutagen.File(str(path)).info
        return int(i.sample_rate), int(i.channels)
    except Exception:                                                 # noqa: BLE001
        return 0, 0


def _source(dest: Path, n: str, t: dict, files: dict) -> str:
    """Откуда читать звук: с ПК, если на карте тот же самый, иначе с карты — сводить надо то, что услышат."""
    p, e = str(t["path"]), files.get(n) or {}
    s = card_id.audio_sig(p)
    if s and "dc" not in e.get("mx", "") and (s == e.get("au") or s == card_id.audio_sig(dest / n)):
        return p
    return str(dest / n)


def _encode(x, dst: Path, sr: int, tmp: Path) -> None:
    from mix_engine import SR, ffmpeg
    codec = ["-c:a", "flac", "-sample_fmt", "s16", "-compression_level", "8", "-f", "flac"] if dst.suffix == ".flac" \
        else ["-c:a", "libmp3lame", "-b:a", "320k", "-f", "mp3"]
    r = subprocess.run([ffmpeg(), "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
                        "-ar", str(sr), *codec, str(tmp)], input=x.tobytes(), capture_output=True, timeout=120,
                       creationflags=0x08000000 if os.name == "nt" else 0)
    if r.returncode or not tmp.is_file():
        raise RuntimeError(r.stderr.decode("utf-8", "replace")[-200:] or "ffmpeg")
    part = dst.with_name(dst.name + ".part")
    cs.shutil.copyfile(tmp, part)
    tmp.unlink(missing_ok=True)
    os.replace(part, dst)


def _plan(mix, p: Pair, pa: str, pb: str):
    """→ (план, начало кусочка в A, сколько до перехода, сколько после, конец кусочка в B) или причина отказа."""
    import mix_core
    ia, ib = mix.info(dict(p.a, path=pa)), mix.info(dict(p.b, path=pb))
    if ia.get("none") or ib.get("none"):
        return "песня не разобралась"
    spec = dict(mix.spec(p.scope, p.a, p.b) or {}, tempo_after="return")
    from_a = p.prev.end_b if p.prev else 0.0
    try:
        plan = mix_core.plan(ia, ib, spec, None, from_a + LEAD if from_a else 0.0)
    except (ValueError, KeyError, IndexError, ZeroDivisionError, TypeError) as e:
        return f"план не вышел ({e})"
    if plan is None:
        return "песня слишком короткая"
    t0 = min(plan["out_start"], float(ia["dur"]) - 1.5) - LEAD        # переход может стоять и в пустоте после A
    if t0 < from_a:
        return "два перехода подряд не помещаются"
    w = plan["warp"]
    o = max(plan["length"], w.k[-1][0] if w.k else 0.0, w.out(0.0) if plan["in_start"] < 0 else 0.0)
    end = w.src(o + LEAD)
    if end > float(ib["dur"]) - 3:
        return "песня слишком короткая"
    return plan, t0, plan["out_start"] - t0, o - plan["length"] + LEAD, end


def analyze(mix, paths, cancel, say) -> None:
    """Дождаться разбора песен, которых «Микс» ещё не слышал."""
    todo = [p for p in dict.fromkeys(paths) if mix.an.get(p) is None]
    if not todo:
        return
    mix.an.request(todo, urgent=True, again=True)
    left, at = len(todo), time.monotonic()
    while not cancel.is_set():
        now = mix.an.pending()
        if now < left:
            left, at = now, time.monotonic()
        say(1 - left / len(todo), f"Слушаю песни для «Микса»: осталось {left}")
        if not now or time.monotonic() - at > ANALYZE_WAIT:
            return
        cancel.wait(.3)


def build(win, dest: Path, files: dict, cancel=None, progress=None) -> Result:
    """Свести недостающие переходы, убрать ненужные, записать echoes_mix.json. files — опись карты."""
    import mix_engine
    cancel = cancel or threading.Event()
    say = progress or (lambda *_a: None)
    mix, dest, res = win.mix, Path(dest), Result()
    names = {}
    for n, e in files.items():
        if (dest / n).is_file():
            for k in [e.get("src", "")] + list(e.get("al") or ()):
                names.setdefault(k, n)
    ps, d = pairs(win, names), dest / DIR
    if not ps:
        if d.is_dir():
            for f in d.iterdir():
                f.unlink(missing_ok=True)
        (dest / FILE).unlink(missing_ok=True)
        return res
    src: dict[str, str] = {}
    for p in ps:
        for n, t in ((p.na, p.a), (p.nb, p.b)):
            if n not in src:
                src[n] = _source(dest, n, t, files)
    analyze(mix, src.values(), cancel, lambda f, s: say(f * .4, s))
    d.mkdir(exist_ok=True)
    if not (d / ".nomedia").exists():
        (d / ".nomedia").touch()
    fmt = {n: _format(dest / n) for n in src}
    rows, jobs = [], []
    for p in ps:
        if cancel.is_set():
            res.cancelled = True
            break
        (sa, ca), (sb, cb) = fmt[p.na], fmt[p.nb]
        why = "" if sa and sa == sb and ca == cb == 2 else "разная частота или моно"
        r = why or _plan(mix, p, src[p.na], src[p.nb])
        if isinstance(r, str):
            res.skipped.append((p.a, p.b, r))
            continue
        plan, t0, before, after, end = r
        p.end_b = end
        what = json.dumps([VER, sa, card_id.audio_sig(src[p.na]) or p.na, card_id.audio_sig(src[p.nb]) or p.nb,
                           round(t0, 4), round(end, 4), {k: plan[k] for k in ("out_start", "in_start", "length", "rate",
                                                                              "curves", "handoff", "preset")},
                           plan["warp"].k], sort_keys=True, default=str)
        clip = hashlib.sha1(what.encode()).hexdigest()[:16] + _codec(p)
        rows.append([p.na, p.nb, f"{DIR}/{clip}", round(t0 * 1000), round(end * 1000),
                     round((before + plan["length"] + after) * 1000)])
        if not (d / clip).is_file():
            jobs.append((p, plan, before, after, d / clip, sa))
    bad, n = set(), 0
    tmp = Path(cs.tempfile.mkdtemp(prefix="echoes_mix_"))

    def make(j):
        p, plan, before, after, out, sr = j
        if cancel.is_set():
            return None
        x = mix_engine.render_pair(src[p.na], src[p.nb], plan, before, after)
        if len(x) < (before + plan["length"] + after - .1) * mix_engine.SR:
            raise RuntimeError("звук оборвался")
        _encode(x, out, sr, tmp / out.name)
        return out
    ex = ThreadPoolExecutor(WORKERS, thread_name_prefix="card-mix")
    try:
        for f in as_completed(futs := {ex.submit(make, j): j for j in jobs}):
            j = futs[f]
            n += 1
            try:
                if f.result() is not None:
                    res.made += 1
            except Exception as e:                                    # noqa: BLE001
                if isinstance(e, OSError):
                    err = cs._card_error(e, dest)
                    if isinstance(err, (cs.CardGone, cs.CardFull)):
                        raise err
                print("[card] mix:", j[4].name, e)
                res.skipped.append((j[0].a, j[0].b, str(e)))
            if not (j[4]).is_file():
                bad.add(f"{DIR}/{j[4].name}")
            say(.4 + .6 * n / len(jobs), f"Свожу переходы: {n} из {len(jobs)} · {cs._label(j[0].b)}")
    finally:
        ex.shutdown(wait=True, cancel_futures=True)
        cs.shutil.rmtree(tmp, ignore_errors=True)
    res.cancelled = res.cancelled or cancel.is_set()
    rows = [r for r in rows if r[2] not in bad]
    res.pairs = len(rows)
    cs._atomic(dest / FILE, {"v": 1, "lists": [n for _s, n, _t in lists(win)], "pairs": rows})
    if not res.cancelled:                                             # лишнее — только когда опись уже новая
        keep = {r[2].split("/")[1] for r in rows} | {".nomedia"}
        for f in d.iterdir():
            if f.name not in keep:
                f.unlink(missing_ok=True)
    return res
