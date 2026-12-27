# card_id.py
"""
Как узнать один и тот же трек на ПК и на карте телефона.

Путь к файлу ничего не доказывает: MP3 заменили на FLAC, файл переименовали, переложили в другую папку, поправили
теги — музыка та же, и копировать её заново незачем. Поэтому сверка идёт по самому звуку (audio_sig: теги и обложка
не считаются), а если записи разные (MP3 и FLAC одной песни) — по названию, исполнителю, версии и длине (same_song).
"""
from __future__ import annotations

import hashlib
import os
import struct
from pathlib import Path

LOSSLESS = {".flac", ".wav"}
DUR_TOL = 2.0
_SIG: dict = {}


def ext(p) -> str:
    return os.path.splitext(str(p))[1].lower()


def lossless(p) -> bool:
    return ext(p) in LOSSLESS


def _flac(f, size):
    """→ (подпись, частота, бит)"""
    f.seek(0)
    h = f.read(10)
    at = 0
    if h[:3] == b"ID3":
        at = 10 + ((h[6] & 127) << 21 | (h[7] & 127) << 14 | (h[8] & 127) << 7 | h[9] & 127)
    f.seek(at)
    h = f.read(42)
    if h[:4] != b"fLaC" or len(h) < 42:
        return "", 0, 0
    v = int.from_bytes(h[18:26], "big")
    rate, bits, frames, md5 = v >> 44, (v >> 36 & 31) + 1, v & (1 << 36) - 1, h[26:42]
    return ("f" + md5.hex() if any(md5) else "f%d-%d" % (frames, size)), rate, bits


def _span(f, a, b, tag):
    """Подпись куска файла со звуком: длина и два отрывка — начало и середина."""
    n = max(0, b - a)
    if n < 1024:
        return ""
    s = hashlib.sha1()
    for at in (a, a + n // 2):
        f.seek(at)
        s.update(f.read(min(65536, b - at)))
    return f"{tag}{n}-{s.hexdigest()[:20]}"


def _mp3(f, size):
    a, b = 0, size
    for _ in range(4):
        f.seek(a)
        h = f.read(10)
        if h[:3] != b"ID3":
            break
        a += 10 + ((h[6] & 127) << 21 | (h[7] & 127) << 14 | (h[8] & 127) << 7 | h[9] & 127) + (10 if h[5] & 16 else 0)
    f.seek(max(0, b - 128))
    if f.read(3) == b"TAG":
        b -= 128
    f.seek(max(0, b - 32))
    h = f.read(32)
    if h[:8] == b"APETAGEX":
        n, flags = struct.unpack("<I", h[12:16])[0], struct.unpack("<I", h[20:24])[0]
        b -= n + (32 if flags >> 31 else 0)
    return _span(f, a, b, "m")


def _mp4(f, size):
    at = 0
    while at + 8 <= size:
        f.seek(at)
        h = f.read(16)
        n, kind = struct.unpack(">I", h[:4])[0], h[4:8]
        head = 8
        if n == 1 and len(h) == 16:
            n, head = struct.unpack(">Q", h[8:16])[0], 16
        if n == 0:
            n = size - at
        if n < 8:
            break
        if kind == b"mdat":
            return _span(f, at + head, min(size, at + n), "a")
        at += n
    return ""


def _wav(f, size):
    """→ (подпись, частота, бит)"""
    f.seek(0)
    h = f.read(12)
    if h[:4] != b"RIFF" or h[8:12] != b"WAVE":
        return "", 0, 0
    at, rate, bits = 12, 0, 0
    while at + 8 <= size:
        f.seek(at)
        h = f.read(24)
        n = struct.unpack("<I", h[4:8])[0]
        if h[:4] == b"fmt " and len(h) >= 24:
            rate, bits = struct.unpack("<I", h[12:16])[0], struct.unpack("<H", h[22:24])[0]
        if h[:4] == b"data":
            return _span(f, at + 8, min(size, at + 8 + n), "w"), rate, bits
        at += 8 + n + (n & 1)
    return "", rate, bits


def probe(path) -> tuple[str, int, int]:
    """(подпись звука, частота, бит); подпись пустая — формат не разобран, частота 0 — не важна."""
    path = str(path)
    try:
        st = os.stat(path)
        k = (path, st.st_size, st.st_mtime_ns)
        if k in _SIG:
            return _SIG[k]
        e = ext(path)
        with open(path, "rb") as f:
            if e == ".flac":
                r = _flac(f, st.st_size)
            elif e == ".wav":
                r = _wav(f, st.st_size)
            elif e == ".mp3":
                r = (_mp3(f, st.st_size), 0, 0)
            elif e in (".m4a", ".mp4"):
                r = (_mp4(f, st.st_size), 0, 0)
            else:
                r = ("", 0, 0)
    except (OSError, struct.error, IndexError):
        return "", 0, 0
    if len(_SIG) > 20000:
        _SIG.clear()
    _SIG[k] = r
    return r


def audio_sig(path) -> str:
    return probe(path)[0]


def hires(path) -> bool:
    """Больше, чем 16 бит 44,1 кГц: такой FLAC / WAV ПК пересчитывает для телефона."""
    _s, rate, bits = probe(path)
    return rate > 44100 or bits > 16


_SONG: dict = {}


def song(t: dict):
    """(название, исполнители, версия, длина) или None, если узнать песню не по чему."""
    k = (str(t.get("title") or ""), str(t.get("artist") or ""), str(t.get("path") or ""), t.get("duration"))
    if k in _SONG:
        return _SONG[k]
    import flac_upgrade as fu
    title, art, dur = fu.norm(k[0]), fu._artists(k[1]), float(k[3] or 0)
    r = (title, frozenset(art), fu._versions({"title": k[0]}), dur) if len(title) >= 2 and art and dur > 0 else None
    if len(_SONG) > 50000:
        _SONG.clear()
    _SONG[k] = r
    return r


def same_song(a, b) -> bool:
    """Одна и та же запись песни: строго — лучше скопировать лишний раз, чем потерять трек."""
    return bool(a and b and a[0] == b[0] and a[2] == b[2] and abs(a[3] - b[3]) <= DUR_TOL and a[1] & b[1])


def card_track(path: Path, meta: dict | None) -> dict:
    """Трек на карте: названия из индекса ECHOES, а чего нет — из тегов самого файла."""
    m = meta or {}
    t = {"title": m.get("t") or "", "artist": m.get("a") or "", "duration": m.get("d") or 0, "path": ""}
    if not (t["title"] and t["artist"] and t["duration"]):
        try:
            import mutagen
            f = mutagen.File(str(path), easy=True)
            if f is not None:
                tag = f.tags or {}
                t["title"] = t["title"] or str((tag.get("title") or [""])[0])
                t["artist"] = t["artist"] or str((tag.get("artist") or [""])[0])
                t["duration"] = t["duration"] or float(getattr(f.info, "length", 0) or 0)
        except Exception:                                             # noqa: BLE001
            pass
    return t
