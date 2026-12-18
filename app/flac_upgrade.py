# flac_upgrade.py
"""
«MP3 → FLAC»: заменить MP3 выбранных треков на настоящие FLAC-версии тех же песен.

Как это работает:
  * вы отмечаете треки (в Настройках → Медиатека или правым кликом по выделенным трекам → «Заменить на FLAC…»);
  * ECHOES ищет FLAC тех же песен в ваших папках (купленные альбомы с Bandcamp / Qobuz / 7digital, рипы своих
    CD, загрузки) и среди FLAC, что уже есть в коллекции: по исполнителю и названию из тегов или имени файла,
    с проверкой длительности;
  * каждый найденный FLAC проверяется на «подделку»: FLAC, пересжатый из MP3, звучит ровно как MP3, а весит
    втрое больше. У таких файлов спектр обрывается на 16–19 кГц (там, где его срезал кодер MP3) — это видно
    по нескольким кусочкам трека (ffmpeg + numpy, в фоне);
  * «Заменить» ставит FLAC на место MP3 в коллекции, во всех плейлистах и в очереди, переносит историю
    прослушиваний (main.replace_track_file); старый MP3 уходит в Корзину — его можно вернуть.

Чего здесь нет и не будет: «конвертации» MP3 во FLAC. Потерянное при сжатии не вернуть — файл станет больше,
звук не изменится. Для песен без FLAC есть кнопка «Купить в lossless» (поиск на Bandcamp и Qobuz).
"""
from __future__ import annotations

import difflib
import os
import re
import subprocess
import threading
import unicodedata
from pathlib import Path

LOSSLESS_EXTS = {".flac"}
MAX_FILES = 40000                    # на случай, если в папки попал целый диск
DUR_TOLERANCE = 4.0                  # с — расхождение длительности у одной и той же записи

# ── разбор названий: всё, что мешает узнать песню ── #
# сайты-качалки и хвосты загрузчиков, YouTube-id, «(1)» у копий
_SITE = re.compile(r"(soundloadmate\.com|klickaud|sclouddownloader|soundcloudmp3|scdownloader|y2mate(\.com)?|"
                   r"ytmp3|savefrom(\.net)?|mp3juices|zaycev\.net|muzofond|hitmotop|lightaudio|"
                   r"\btopic\b|\bvevo\b)", re.I)
# id YouTube / SoundCloud в имени файла, «(1)» и «— копия» у копий
_YTID = re.compile(r"\[[A-Za-z0-9_-]{11}\]|\[\d{5,}\]|\(\d{1,2}\)|[-–—]?\s*(копия|copy)\b", re.I)
# другая версия той же песни — это другая запись, не меняем одну на другую
_VERSION = re.compile(r"\b(instrumental|инструментал|remix|rmx|ремикс|sped ?up|speed ?up|slowed|nightcore|reverb|"
                      r"acoustic|live|cover|кавер|extended|vip|flip|bootleg|mashup|bass ?boost(ed)?|8d|demo|"
                      r"a ?cappella|acapella|karaoke|minus|минус|radio edit|edit|mix)\b", re.I)
# скобки с «мусором»: official / audio / visualizer / prod / lyrics / 320 kbps …
_JUNK_BR = re.compile(r"[\(\[\{【][^\)\]\}】]*(official|audio|video|lyric|visuali[sz]er|clip|\bhq\b|\bhd\b|4k|320|kbps|"
                      r"explicit|clean|remaster|music video|\bmv\b|премьера|клип|prod|free download|out now|"
                      r"unreleased|leak|snippet|bass ?boost|sped|slowed|nightcore|reverb)[^\)\]\}】]*[\)\]\}】]", re.I)
# «prod. X», «prod by X», «(prod X)» без скобок — до конца строки или до следующего разделителя
_PROD = re.compile(r"\s*[\(\[]?\b(prod(uced)?\.?(\s*by)?|произв\.?)\s+[^\)\]\-–—|]*[\)\]]?", re.I)
# «ft. X», «feat X», «w/ X», «+ X» (соавторы в названии)
_FEAT = re.compile(r"\s*[\(\[]?\b(feat\.?|ft\.?|featuring|w/|при уч\.?)\s+[^\)\]\-–—|]*[\)\]]?", re.I)
_PLUS = re.compile(r"\s\+\s?\S.*$")
_LEADNUM = re.compile(r"^\s*(\d{1,3}|[a-d]\d)\s*[-._)\s]\s*(?=\D)")
_SEP = re.compile(r"\s+[-–—|~]+\s+|\s*[|]\s*")
_ARTIST_SPLIT = re.compile(r"\s*(?:,|&|\band\b|\bx\b|\bvs\.?\b|\bwith\b|\bfeat\.?\b|\bft\.?\b|/|\+|;|\bи\b)\s*", re.I)
_NON = re.compile(r"[^0-9a-z]+")

_TR = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
       "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
       "у": "u", "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "",
       "э": "e", "ю": "yu", "я": "ya", "і": "i", "ї": "i", "є": "e", "ґ": "g"}
# похожие на буквы цифры и символы в никах (sc4rzz, 1th44n, $): сравниваем и так, и «по-буквенному»
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "$": "s", "@": "a"})


def _fold(s: str) -> str:
    """В нижний регистр, без диакритики, кириллица — латиницей (Серега Пират = serega pirat)."""
    s = unicodedata.normalize("NFKD", str(s or "")).lower()
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return "".join(_TR.get(ch, ch) for ch in s)


def _clean(s: str) -> str:
    s = str(s or "")
    s = _YTID.sub(" ", s)
    s = _SITE.sub(" ", s)
    s = _JUNK_BR.sub(" ", s)
    s = _PROD.sub(" ", s)
    s = _FEAT.sub(" ", s)
    s = _PLUS.sub(" ", s)
    s = re.sub(r"[_]+", " ", s)
    s = s.replace("#", " ")
    return s


def norm(s: str) -> str:
    """Название / исполнитель для сравнения: без «(Official Audio)», «prod …», «feat. …», сайтов качалок,
    регистра и знаков; кириллица — латиницей."""
    return " ".join(_NON.sub(" ", _fold(_clean(s)).replace("&", " and ")).split())


def _leet(s: str) -> str:
    return s.translate(_LEET)


def _artists(s: str) -> set[str]:
    """«madk1d, VILLIAN» / «Pupis & Lil Flash$» / «A x B feat. C» → {madk1d, villian, …} (и «по-буквенному»)."""
    out = set()
    for part in _ARTIST_SPLIT.split(_fold(_SITE.sub(" ", str(s or "")))):
        n = " ".join(_NON.sub(" ", part).split())
        if n and n not in ("various artists", "unknown artist", "unknown", "va", "ost"):
            out.add(n)
            out.add(_leet(n).replace(" ", ""))
            out.add(n.replace(" ", ""))
    return out


def _segments(s: str) -> list[str]:
    s = str(s or "").replace("_-_", " - ").replace("_", " ")
    s = _LEADNUM.sub("", _YTID.sub(" ", s).strip())
    return [p.strip() for p in _SEP.split(s) if p.strip() and not _SITE.fullmatch(p.strip())]


def _from_filename(path: str) -> tuple[str, str]:
    """«Исполнитель - Название.flac» / «01. Название.flac» → (исполнитель, название). Для простых случаев;
    все прочие прочтения имени — в _readings."""
    seg = [p for p in _segments(Path(path).stem) if norm(p)]
    if len(seg) >= 2:
        return seg[0], seg[1]
    return "", seg[0] if seg else Path(path).stem


def _readings(item: dict) -> tuple[set[str], set[str]]:
    """Все разумные прочтения трека: (возможные названия, возможные исполнители).
    Источники: теги, сегменты названия («Автор - Песня» прямо в названии), сегменты имени файла в обоих
    порядках («Песня - Автор - SoundLoadMate.com» и «01 Автор - Песня»), без номеров, сайтов, id и копий.
    Сегмент, который совпадает с исполнителем, названием не считается (иначе все песни «slayr» — одна)."""
    titles, artists = set(), set()
    tag_title, tag_artist = str(item.get("title") or ""), str(item.get("artist") or "")
    tag_art = _artists(tag_artist)
    artists |= tag_art
    sources = [tag_title, Path(str(item.get("path") or "")).stem]
    seg_lists = [[p for p in _segments(src) if norm(p)] for src in sources]
    for seg in seg_lists:                                      # исполнители — из всех сегментов
        if len(seg) >= 2:
            for q in seg:
                artists |= _artists(q)
    known = tag_art | {a for seg in seg_lists if len(seg) >= 2 for a in _artists(seg[0])}

    def artistish(t: str) -> bool:
        return t in known or t.replace(" ", "") in known

    for seg in seg_lists:
        for q in seg:
            t = norm(q)
            if t and not (artistish(t) and len(seg) >= 2):
                titles.add(t)
    t0 = norm(tag_title)
    if t0 and not (artistish(t0) and titles):
        titles.add(t0)
    # «Песня» в названии с автором впереди: «Korn Blind» → «blind»
    for a in list(known):
        for t in list(titles):
            if a and t.startswith(a + " ") and len(t) > len(a) + 2:
                titles.add(t[len(a) + 1:])
    if not titles and t0:
        titles.add(t0)
    titles.discard("")
    return titles, {a for a in artists if a}


def _versions(item: dict) -> frozenset:
    """Пометки версии (instrumental, remix, sped up…) из названия и имени файла."""
    raw = f"{item.get('title') or ''} {Path(str(item.get('path') or '')).stem}".replace("_", " ")
    out = set()
    for m in _VERSION.finditer(_fold(raw)):
        w = re.sub(r"\s+", "", m.group(1))
        out.add({"rmx": "remix", "ремикс": "remix", "speedup": "spedup", "инструментал": "instrumental",
                 "минус": "instrumental", "minus": "instrumental", "кавер": "cover", "bassboosted": "bassboost",
                 "acapella": "acappella", "radioedit": "edit"}.get(w, w))
    return frozenset(out)


def _tokens_sim(a: str, b: str) -> float:
    """Похожесть названий: максимум из посимвольной и «мешка слов» (порядок слов не важен)."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    seq = difflib.SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    inter = ta & tb
    if not inter:
        return seq
    jac = len(inter) / len(ta | tb)
    contain = len(inter) / min(len(ta), len(tb))              # одно название — часть другого
    sorted_sim = difflib.SequenceMatcher(None, " ".join(sorted(ta)), " ".join(sorted(tb))).ratio()
    short = min(len(a), len(b))
    return max(seq, sorted_sim, jac, contain * (.92 if short >= 6 else .75))


def _artist_hit(xa: set[str], ya: set[str]) -> float:
    if not xa or not ya:
        return -1.0                                            # неизвестно
    best = 0.0
    for a in xa:
        for b in ya:
            if a == b:
                return 1.0
            if len(a) >= 3 and len(b) >= 3 and (a in b or b in a):
                best = max(best, .9)
            else:
                best = max(best, difflib.SequenceMatcher(None, a, b).ratio())
    return best


_PREP: dict = {}


def _prep(item: dict) -> tuple:
    """Прочтения трека с кэшем (сами словари треков не трогаем — они уходят в library.json)."""
    key = (str(item.get("path") or ""), str(item.get("title") or ""), str(item.get("artist") or ""))
    p = _PREP.get(key)
    if p is None:
        if len(_PREP) > 50000:
            _PREP.clear()
        p = _PREP[key] = _readings(item)
    return p


def name_score(track: dict, cand: dict) -> float:
    """Насколько это одна и та же песня по названиям / исполнителям / длительности, 0..1."""
    tt, ta = _prep(track)
    ct, ca = _prep(cand)
    if _versions(track) != _versions(cand):
        return 0.0                                             # инструментал / ремикс / sped up — другая запись
    st = max((_tokens_sim(a, b) for a in tt for b in ct), default=0.0)
    if st < .6:
        return 0.0
    sa = _artist_hit(ta, ca)
    # исполнитель может оказаться в чужом поле: автор из тега — среди слов названия кандидата
    if sa < .7:
        if any(len(a) >= 3 and any(f" {a} " in f" {t} " for t in ct) for a in ta) or                 any(len(a) >= 3 and any(f" {a} " in f" {t} " for t in tt) for a in ca):
            sa = max(sa, .8)
    td, cd = float(track.get("duration") or 0), float(cand.get("duration") or 0)
    if td > 0 and cd > 0:
        diff = abs(td - cd)
        if diff > DUR_TOLERANCE * 2:
            return 0.0                                         # другая запись (ремикс, sped up, live)
        sd = 1.0 - min(1.0, diff / (DUR_TOLERANCE * 2))
    else:
        sd = .6
    if sa < 0:                                                 # исполнителя нет у кого-то — решают название и длина
        return st * .75 + sd * .25 if st >= .9 else 0.0
    if sa < .6 and not (st >= .97 and sd >= .85):
        return 0.0
    return st * .55 + max(sa, 0) * .25 + sd * .2


def match(track: dict, candidates: list[dict]) -> tuple[dict | None, float]:
    """Лучший FLAC для трека по названиям: (кандидат, уверенность 0..1) или (None, 0)."""
    best, best_score = None, 0.0
    for c in candidates:
        s = name_score(track, c)
        if s > best_score:
            best, best_score = c, s
    return (best, round(best_score, 3)) if best_score >= .8 else (None, 0.0)


def near_by_duration(track: dict, candidates: list[dict], tol: float = 3.0) -> list[dict]:
    """Кандидаты той же длины (для сверки по звуку, когда имена ничего не дали)."""
    td = float(track.get("duration") or 0)
    if td <= 0:
        return []
    return sorted((c for c in candidates if c.get("duration") and abs(float(c["duration"]) - td) <= tol),
                  key=lambda c: abs(float(c["duration"]) - td))


# ── сверка по звуку: одна ли это запись, независимо от имён ── #
FP_SR, FP_N, FP_HOP, FP_SECONDS = 11025, 2048, 512, 24.0
_FP_CACHE: dict = {}


def fingerprint(path: str, duration: float = 0.0):
    """Отпечаток звука: знаки изменений энергии в 16 полосах (как у Chromaprint/Shazam, упрощённо) по 24 с
    из середины трека. Битрейт, громкость и формат на него почти не влияют."""
    import numpy as np
    key = (str(path), round(duration))
    if key in _FP_CACHE:
        return _FP_CACHE[key]
    ff = _ffmpeg()
    if not ff:
        return None
    dur = duration if duration > 0 else 180.0
    start = max(0.0, min(dur * .35, dur - FP_SECONDS - 1))
    try:
        x = _excerpt(ff, path, start, FP_SECONDS, FP_SR)
    except Exception:                                          # noqa: BLE001
        x = None
    if x is None or x.size < FP_N * 8:
        _FP_CACHE[key] = None
        return None
    k = (x.size - FP_N) // FP_HOP
    idx = np.arange(FP_N)[None, :] + (np.arange(k) * FP_HOP)[:, None]
    spec = np.abs(np.fft.rfft(x[idx] * np.hanning(FP_N).astype(np.float32), axis=1)) ** 2
    hz = np.fft.rfftfreq(FP_N, 1 / FP_SR)
    edges = np.geomspace(150, 5000, 18)
    bands = np.stack([spec[:, (hz >= lo) & (hz < hi)].sum(axis=1) for lo, hi in zip(edges[:-1], edges[1:])], 1)
    e = np.log(bands + 1e-9)
    d = np.diff(np.diff(e, axis=1), axis=0) > 0              # перепад по частоте, изменение во времени
    fp = (d, start)
    _FP_CACHE[key] = fp
    return fp


def audio_similarity(a, b, max_lag_s: float = 4.0) -> float:
    """Доля совпавших битов при лучшем сдвиге (тишина в начале у релизов разная). Одна запись — > .8,
    разные песни — около .5."""
    import numpy as np
    if a is None or b is None:
        return 0.0
    fa, sa = a
    fb, sb = b
    hop_s = FP_HOP / FP_SR
    base = int(round((sb - sa) / hop_s))                      # кусочки взяты с разных мест — учесть
    lag = int(max_lag_s / hop_s)
    best = 0.0
    for off in range(base - lag, base + lag + 1):
        if off >= 0:
            x, y = fa[off:], fb
        else:
            x, y = fa, fb[-off:]
        n = min(len(x), len(y))
        if n < 120:
            continue
        best = max(best, float(np.mean(x[:n] == y[:n])))
    return best


AUDIO_SAME = .72


def find_flac(track: dict, candidates: list[dict], cancel: threading.Event | None = None) -> tuple[dict | None, str]:
    """FLAC для трека: сначала по названиям; неуверенно или ничего — по звуку среди записей той же длины.
    → (кандидат, как найден: «по названию» / «по звуку, NN %») или (None, "")."""
    c, score = match(track, candidates)
    path = str(track.get("path") or "")
    if c is not None and score >= .9:
        return c, "по названию"
    near = near_by_duration(track, candidates)[:8]
    if c is not None and c not in near:
        near.insert(0, c)
    if not near or not Path(path).exists():
        return (c, "по названию") if c is not None else (None, "")
    mine = fingerprint(path, float(track.get("duration") or 0))
    best, best_sim = None, 0.0
    for x in near:
        if cancel is not None and cancel.is_set():
            break
        sim = audio_similarity(mine, fingerprint(x["path"], float(x.get("duration") or 0)))
        if sim > best_sim:
            best, best_sim = x, sim
    if best is not None and best_sim >= AUDIO_SAME:
        return best, f"по звуку, совпадение {int(best_sim * 100)} %"
    if c is not None and (mine is None or best_sim == 0.0):   # звук не прочитался — верим названию
        return c, "по названию"
    return None, ""


def read_meta(path: str) -> dict | None:
    """Теги и формат lossless-файла: {path, artist, title, duration, rate, bits}."""
    artist = title = ""
    dur = 0.0
    rate = bits = 0
    try:
        from mutagen import File as MutaFile
        m = MutaFile(path, easy=True)
        if m is not None:
            tags = m.tags or {}
            artist = str((tags.get("artist") or tags.get("albumartist") or [""])[0])
            title = str((tags.get("title") or [""])[0])
            info = getattr(m, "info", None)
            dur = float(getattr(info, "length", 0) or 0)
            rate = int(getattr(info, "sample_rate", 0) or 0)
            bits = int(getattr(info, "bits_per_sample", 0) or 0)
    except Exception:                                          # noqa: BLE001 — битый файл: имя файла
        pass
    fa, ft = _from_filename(path)
    return {"path": str(path), "artist": artist or fa, "title": title or ft, "duration": dur,
            "rate": rate, "bits": bits}


def scan_lossless(folders, extra_paths=(), cancel: threading.Event | None = None, progress=None) -> list[dict]:
    """Все FLAC в папках (и extra_paths — FLAC из коллекции) с тегами. progress(n) — сколько найдено."""
    seen, out = set(), []

    def add(p: str):
        key = os.path.normcase(os.path.abspath(p))
        if key in seen:
            return
        seen.add(key)
        meta = read_meta(p)
        if meta:
            out.append(meta)
            if progress and len(out) % 25 == 0:
                progress(len(out))
    for p in extra_paths:
        if cancel is not None and cancel.is_set():
            return out
        if Path(p).suffix.lower() in LOSSLESS_EXTS and Path(p).exists():
            add(str(p))
    files = 0
    for folder in folders:
        if not folder or not Path(folder).is_dir():
            continue
        for root, dirs, names in os.walk(folder):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in ("$recycle.bin", "node_modules")]
            for name in names:
                if cancel is not None and cancel.is_set():
                    return out
                if os.path.splitext(name)[1].lower() in LOSSLESS_EXTS:
                    add(os.path.join(root, name))
                    files += 1
                    if files >= MAX_FILES:
                        return out
    return out


# ── проверка на «пересжатый из MP3» ── #

def _ffmpeg() -> str | None:
    try:
        import daw_dsp
        return daw_dsp.ffmpeg_exe()
    except Exception:                                          # noqa: BLE001
        import shutil
        return shutil.which("ffmpeg")


def _excerpt(ff: str, path: str, start: float, dur: float, sr: int):
    import numpy as np
    cmd = [ff, "-v", "error", "-nostdin", "-ss", f"{start:.2f}", "-i", str(path), "-t", f"{dur:.2f}",
           "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    flags = 0x08000000 if os.name == "nt" else 0               # без окна консоли
    r = subprocess.run(cmd, capture_output=True, creationflags=flags, timeout=60)
    return np.frombuffer(r.stdout, np.float32)


def spectrum_cutoff(path: str, duration: float = 0.0) -> float | None:
    """Частота (Гц), выше которой в записи почти ничего нет, по трём кусочкам по 6 с. None — не прочитать."""
    import numpy as np
    ff = _ffmpeg()
    if not ff:
        return None
    sr, n = 44100, 4096
    dur = duration if duration > 30 else 180.0
    spec = np.zeros(n // 2 + 1)
    frames = 0
    win = np.hanning(n).astype(np.float32)
    for at in (.22, .5, .74):
        try:
            x = _excerpt(ff, path, max(0.0, dur * at - 3), 6.0, sr)
        except Exception:                                      # noqa: BLE001
            continue
        if x.size < n * 4:
            continue
        k = (x.size - n) // (n // 2)
        idx = np.arange(n)[None, :] + (np.arange(k) * (n // 2))[:, None]
        fr = x[idx] * win
        loud = np.sqrt((fr ** 2).mean(axis=1)) > 1e-3          # тишину не считаем
        if not loud.any():
            continue
        spec += (np.abs(np.fft.rfft(fr[loud], axis=1)) ** 2).sum(axis=0)
        frames += int(loud.sum())
    if not frames:
        return None
    db = 10 * np.log10(spec / frames + 1e-20)
    hz = np.fft.rfftfreq(n, 1 / sr)
    band = max(1, int(200 / (sr / n)))                         # сглаживание по 200 Гц
    sm = np.convolve(db, np.ones(band) / band, mode="same")
    # Кодер MP3 срезает верх «стеной»: на ~1 кГц спектр падает на 20+ дБ и дальше не поднимается.
    # У настоящей записи верх затухает плавно — там обрыва нет (тихий верх — не повод для подозрений).
    step = sr / n
    w = max(2, int(500 / step))
    top = min(len(sm) - 1, int(21800 / step))
    ref = float(np.median(sm[(hz > 1000) & (hz < 4000)]))
    for i in range(int(21000 / step), int(11000 / step), -1):
        before = sm[i - w]
        after = sm[i + w:top]
        if after.size and before > ref - 75 and before - float(after.mean()) > 20 and \
                float(after.max()) < before - 12:
            return float(hz[i])
    return sr / 2


def verdict(meta: dict, cutoff: float | None) -> tuple[str, str]:
    """('real' | 'suspect' | 'fake' | 'unknown', подпись)."""
    fmt = "FLAC"
    if meta.get("bits") and meta.get("rate"):
        fmt += f" {meta['bits']}/{meta['rate'] / 1000:g}"
    if cutoff is None:
        return "unknown", f"{fmt} · проверить качество не удалось"
    khz = cutoff / 1000
    if cutoff < 19000:
        return "fake", f"{fmt} · подделка: звук обрезан на {khz:.1f} кГц — пересжат из MP3"
    if cutoff < 21000:                                         # LAME 192–320k режет на 19,5–20,8 кГц
        return "suspect", f"{fmt} · сомнительно: срез на {khz:.1f} кГц (может быть из MP3 192–320)"
    return "real", f"{fmt} · настоящий lossless (до {khz:.1f} кГц)"


def default_folders(win) -> list[str]:
    s = win.settings
    dirs = [d for d in (s.get("flac_dirs") or []) if isinstance(d, str)]
    if dirs:
        return dirs
    out = []
    for d in (Path.home() / "Music", Path.home() / "Музыка", Path(str(s.get("download_dir") or ""))):
        if str(d) not in ("", ".") and d.is_dir() and str(d) not in out:
            out.append(str(d))
    return out


def mp3_tracks(win) -> list[dict]:
    return [t for t in win.library if str(t.get("path", "")).lower().endswith(".mp3") and Path(t["path"]).exists()]


def store_links(t: dict) -> list[tuple[str, str]]:
    from urllib.parse import quote_plus
    q = quote_plus(f"{t.get('artist') or ''} {t.get('title') or Path(t.get('path', '')).stem}".strip())
    return [("Bandcamp", f"https://bandcamp.com/search?q={q}&item_type=t"),
            ("Qobuz", f"https://www.qobuz.com/search?q={q}")]


def replace(win, track: dict, flac: str, trash_old: bool = True) -> str:
    """FLAC — на место MP3 везде. Пустые у FLAC обложку и жанр берёт у прежнего трека. → "" или проблема."""
    old = dict(track)
    problem = win.replace_track_file(old.get("path", ""), flac, delete_old=trash_old)
    new = str(Path(flac).resolve())
    nt = next((x for x in win.library if x.get("path") == new), None)
    if nt is not None:
        changed = False
        for k in ("cover", "genre", "album", "artist"):
            if not nt.get(k) and old.get(k):
                nt[k] = old[k]
                changed = True
        if changed:
            try:
                win._save_library()
            except Exception as e:                             # noqa: BLE001
                print("[flac] save:", e)
    return problem


# ══════════════════════════════════════════════════════════════════════════ #
#  Интерфейс (в стиле Phantom): карточка Настроек и окно из меню трека
# ══════════════════════════════════════════════════════════════════════════ #

from PyQt6.QtCore import Qt, QUrl                               # noqa: E402
from PyQt6.QtGui import QDesktopServices                       # noqa: E402
from PyQt6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget,  # noqa: E402
                             QListWidgetItem, QMenu, QProgressBar, QPushButton, QVBoxLayout, QWidget)

_ROLE = Qt.ItemDataRole.UserRole


def _ph():
    try:
        import ph_style
        import ph_widgets
        return ph_style, ph_widgets
    except Exception:                                          # noqa: BLE001
        return None, None


def _btn(text: str, kind: str = "secondary") -> QPushButton:
    ph, pw = _ph()
    if pw is not None:
        return pw.text_button(text, kind)
    b = QPushButton(text)
    b.setObjectName("InlineAct")
    return b


def _lab(text: str, role: str = "PhSub") -> QLabel:
    ph, pw = _ph()
    lb = pw.label(text, role) if pw is not None else QLabel(text)
    lb.setWordWrap(True)
    return lb


class FlacUpgrade(QWidget):
    """Список MP3 с галочками → поиск FLAC → проверка → «Заменить». tracks — отмеченные заранее."""

    def __init__(self, win, tracks=None, parent=None):
        super().__init__(parent)
        self.win = win
        self._cancel = threading.Event()
        self._busy = False
        self.found: dict[str, tuple[dict, str, str]] = {}      # путь mp3 → (FLAC, вид, подпись)
        pre = {str(t.get("path", "")) for t in (tracks or [])}
        self.tracks = mp3_tracks(win)
        if pre:                                                 # отмеченные — сверху
            self.tracks.sort(key=lambda t: str(t.get("path", "")) not in pre)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        v.addWidget(_lab("Отметьте треки — ECHOES найдёт их FLAC в ваших папках (купленные альбомы, рипы CD, "
                         "загрузки) и среди FLAC в коллекции, проверит, что это настоящий lossless, а не пересжатый "
                         "MP3, и поставит FLAC на место MP3 во всех плейлистах. Из MP3 FLAC не сделать: потерянное "
                         "при сжатии не вернуть — поэтому здесь замена, а не конвертация."))
        fr = QHBoxLayout()
        self.dirs_lab = _lab("", "PhMuted")
        fr.addWidget(self.dirs_lab, 1)
        add = _btn("Папка с FLAC…", "small")
        add.clicked.connect(self._add_dir)
        fr.addWidget(add)
        clr = _btn("Сбросить", "small")
        clr.clicked.connect(self._reset_dirs)
        fr.addWidget(clr)
        v.addLayout(fr)
        sel = QHBoxLayout()
        self.count = _lab("", "PhMuted")
        sel.addWidget(self.count, 1)
        for text, on in (("Отметить все", True), ("Снять", False)):
            b = _btn(text, "small")
            b.clicked.connect(lambda _=False, o=on: self._check_all(o))
            sel.addWidget(b)
        v.addLayout(sel)
        self.list = QListWidget()
        self.list.setObjectName("PhList")
        self.list.setMinimumHeight(260)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.list.itemChanged.connect(lambda _it: self._sync_buttons())
        v.addWidget(self.list, 1)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 0)
        self.bar.hide()
        v.addWidget(self.bar)
        self.status = _lab("", "PhMuted")
        v.addWidget(self.status)
        row = QHBoxLayout()
        self.go = _btn("Найти FLAC", "primary")
        self.go.clicked.connect(self.search)
        row.addWidget(self.go)
        self.apply_btn = _btn("Заменить", "secondary")
        self.apply_btn.clicked.connect(self.apply)
        row.addWidget(self.apply_btn)
        self.buy = _btn("Купить в lossless…", "ghost")
        self.buy.clicked.connect(self._buy_current)
        row.addWidget(self.buy)
        row.addStretch(1)
        self.trash = QCheckBox("Старые MP3 — в Корзину")
        self.trash.setChecked(bool(win.settings.get("flac_trash_old", True)))
        self.trash.toggled.connect(self._trash_toggled)
        row.addWidget(self.trash)
        v.addLayout(row)
        self._fill(pre)
        self._show_dirs()
        self.destroyed.connect(lambda *_: self._cancel.set())

    # ── список ── #
    def _fill(self, pre=()):
        self.list.blockSignals(True)
        self.list.clear()
        for t in self.tracks:
            p = str(t.get("path", ""))
            it = QListWidgetItem()
            it.setData(_ROLE, p)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if p in pre else Qt.CheckState.Unchecked)
            self._label(it, t)
            self.list.addItem(it)
        self.list.blockSignals(False)
        if not self.tracks:
            self.status.setText("В коллекции нет MP3 — менять нечего.")
        self._sync_buttons()

    def _label(self, it, t):
        p = str(t.get("path", ""))
        name = f"{t.get('artist') or ''} — {t.get('title') or Path(p).stem}".strip(" —")
        f = self.found.get(p)
        if f is None:
            line = "MP3" if p not in self.__dict__.get("_missing", set()) else "FLAC не найден"
        else:
            line = f[2]
        mark = {"real": "✓ ", "suspect": "≈ ", "fake": "✕ ", "unknown": "? "}.get(f[1], "") if f else ""
        it.setText(f"{name}\n{mark}{line}")
        it.setToolTip(p if f is None else f"{p}\n→ {f[0]['path']}")

    def _track(self, p):
        return next((t for t in self.tracks if str(t.get("path", "")) == p), None)

    def _checked(self) -> list[dict]:
        out = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                t = self._track(it.data(_ROLE))
                if t is not None:
                    out.append(t)
        return out

    def _check_all(self, on):
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.list.blockSignals(False)
        self._sync_buttons()

    def _ready(self) -> list[tuple[dict, dict]]:
        """Отмеченные треки с найденным FLAC, который не подделка."""
        out = []
        for t in self._checked():
            f = self.found.get(str(t.get("path", "")))
            if f is not None and f[1] != "fake":
                out.append((t, f[0]))
        return out

    def _sync_buttons(self):
        n = len(self._checked())
        self.count.setText(f"MP3 в коллекции: {len(self.tracks)} · отмечено: {n}")
        ready = len(self._ready())
        self.go.setEnabled(n > 0 and not self._busy)
        self.apply_btn.setEnabled(ready > 0 and not self._busy)
        self.apply_btn.setText(f"Заменить ({ready})" if ready else "Заменить")

    # ── папки ── #
    def _show_dirs(self):
        d = default_folders(self.win)
        self.dirs_lab.setText("Где искать: " + (" · ".join(Path(x).name or x for x in d) if d else
                                                 "только FLAC в коллекции — добавьте папку с вашими FLAC"))
        self.dirs_lab.setToolTip("\n".join(d))

    def _add_dir(self):
        f = QFileDialog.getExistingDirectory(self, "Папка с FLAC")
        if not f:
            return
        dirs = list(self.win.settings.get("flac_dirs") or default_folders(self.win))
        if f not in dirs:
            dirs.append(f)
        self.win.settings["flac_dirs"] = dirs
        self._save()
        self._show_dirs()

    def _reset_dirs(self):
        self.win.settings.pop("flac_dirs", None)
        self._save()
        self._show_dirs()

    def _trash_toggled(self, on):
        self.win.settings["flac_trash_old"] = bool(on)
        self._save()

    def _save(self):
        try:
            self.win._schedule_settings_save()
        except Exception:                                      # noqa: BLE001
            pass

    # ── поиск ── #
    def search(self):
        todo = self._checked()
        if not todo or self._busy:
            return
        self._busy = True
        self._sync_buttons()
        self.bar.show()
        self.status.setText("Собираю FLAC из папок…")
        folders = default_folders(self.win)
        in_lib = [str(t.get("path", "")) for t in self.win.library]
        cancel = self._cancel
        bridge = self.win._ui_bridge.call

        def say(text):
            bridge.emit(lambda: self._say(text))

        def work():
            found, missing = {}, set()
            cands = []
            try:
                cands = scan_lossless(folders, in_lib, cancel, lambda n: say(f"Собираю FLAC из папок… {n}"))
                for i, t in enumerate(todo):
                    if cancel.is_set():
                        return
                    say(f"Сверяю и проверяю качество: {i + 1} из {len(todo)} (FLAC в папках: {len(cands)})")
                    c, how = find_flac(t, cands, cancel)
                    if c is None:
                        missing.add(str(t.get("path", "")))
                        continue
                    kind, line = verdict(c, spectrum_cutoff(c["path"], c.get("duration") or 0))
                    if how:
                        line += f" · {how}"
                    found[str(t.get("path", ""))] = (c, kind, line)
            except Exception as e:                             # noqa: BLE001
                print("[flac] search:", e)
                say(f"Поиск прервался: {e}")
            if not cancel.is_set():
                n = len(cands)
                bridge.emit(lambda: self._searched(found, missing, n))
        threading.Thread(target=work, daemon=True, name="flac-upgrade").start()

    def _say(self, text):
        try:
            self.status.setText(text)
        except RuntimeError:
            pass

    def _searched(self, found, missing, n_flac=-1):
        try:
            self.bar.hide()
        except RuntimeError:
            return
        self._busy = False
        self.found.update(found)
        for p in found:
            self.__dict__.setdefault("_missing", set()).discard(p)
        self.__dict__.setdefault("_missing", set()).update(missing)
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            it = self.list.item(i)
            t = self._track(it.data(_ROLE))
            if t is not None:
                self._label(it, t)
        self.list.blockSignals(False)
        kinds = [f[1] for f in found.values()]
        fake = kinds.count("fake")
        parts = [f"Нашёл FLAC: {len(found)} из {len(found) + len(missing)}"]
        if fake:
            parts.append(f"подделок (пересжатых MP3): {fake} — их не ставлю")
        if missing:
            parts.append(f"не найдено: {len(missing)} — правый клик → «Купить в lossless»")
        text = ". ".join(parts) + "."
        if 0 <= n_flac < max(5, len(found) + len(missing)) and missing:
            text += (f" Всего FLAC-файлов в папках поиска: {n_flac} — искать почти не из чего. Положите свои FLAC "
                     "(купленные альбомы, рипы CD) в папку и добавьте её кнопкой «Папка с FLAC…».")
        self.status.setText(text)
        self._sync_buttons()

    # ── замена ── #
    def apply(self):
        ready = self._ready()
        if not ready or self._busy:
            return
        problems, done = [], 0
        trash = self.trash.isChecked()
        for t, c in ready:
            msg = replace(self.win, t, c["path"], trash)
            if msg:
                problems.append(f"{t.get('title') or Path(t['path']).stem}: {msg}")
            if not msg or any(w in msg for w in ("Корзину", "играет", "тирлиста")):   # заменён, мелочь не вышла
                done += 1
                self.found.pop(str(t.get("path", "")), None)
        self.tracks = mp3_tracks(self.win)
        self._fill()
        text = f"Заменено на FLAC: {done}."
        if problems:
            text += " " + "; ".join(problems[:3]) + (" …" if len(problems) > 3 else "")
        self.status.setText(text)
        try:
            self.win._toast(f"FLAC вместо MP3: {done}")
        except Exception:                                      # noqa: BLE001
            pass

    # ── купить ── #
    def _menu(self, pos):
        it = self.list.itemAt(pos)
        if it is None:
            return
        t = self._track(it.data(_ROLE))
        if t is None:
            return
        m = QMenu(self)
        for name, url in store_links(t):
            m.addAction(f"Купить в lossless: {name}", lambda u=url: QDesktopServices.openUrl(QUrl(u)))
        f = self.found.get(str(t.get("path", "")))
        if f is not None:
            m.addAction("Показать найденный FLAC", lambda: self.win.reveal_in_explorer(f[0]["path"]))
        m.exec(self.list.viewport().mapToGlobal(pos))

    def _buy_current(self):
        it = self.list.currentItem()
        t = self._track(it.data(_ROLE)) if it is not None else None
        if t is None:
            self.status.setText("Выберите трек в списке — откроется его поиск на Bandcamp.")
            return
        QDesktopServices.openUrl(QUrl(store_links(t)[0][1]))


class FlacUpgradeDialog(QDialog):
    """То же окном — из меню выделенных треков."""

    def __init__(self, win, tracks=None):
        super().__init__(win)
        self.setWindowTitle("MP3 → FLAC")
        self.resize(720, 620)
        ph, pw = _ph()
        if ph is not None and win.settings.get("ya_layout", "phantom") == "phantom":
            try:
                self.setStyleSheet(ph.app_qss() + ph.qss() + f"QDialog{{background:{ph.BG_RAISED};}}")
            except Exception:                                  # noqa: BLE001
                pass
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 20, 22, 18)
        v.setSpacing(10)
        v.addWidget(_lab("MP3 → FLAC", "PhHeading"))
        self.tool = FlacUpgrade(win, tracks, self)
        v.addWidget(self.tool, 1)
        close = _btn("Закрыть", "ghost")
        close.clicked.connect(self.accept)
        h = QHBoxLayout()
        h.addStretch(1)
        h.addWidget(close)
        v.addLayout(h)


def open_for(win, tracks):
    """Окно «MP3 → FLAC» с отмеченными заранее треками (только MP3 из них)."""
    mp3 = [t for t in tracks or [] if str(t.get("path", "")).lower().endswith(".mp3")]
    dlg = FlacUpgradeDialog(win, mp3)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    dlg.show()
    if mp3:
        dlg.tool.search()
    return dlg
