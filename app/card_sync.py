# card_sync.py
"""
«Музыка на телефон»: медиатека ECHOES → SD-карта для ECHOES Lite (Samsung Duos, Android 4.1).

Вставили карту в компьютер → Настройки → Медиатека → «Музыка на телефон» → «Синхронизировать».

Что кладётся в папку на карте (по умолчанию <карта>\\Music\\Echoes — там же, где у старого export_to_card.py):
  * сами треки, плоско, под своими именами (запрещённые в FAT32 знаки → «_», одинаковые имена → «(2)»);
  * echoes_index.json — ECHOES Lite берёт оттуда название, исполнителя, альбом, длительность и обложку
    каждого файла, плейлисты и «Мне нравится» (у треков с YouTube и SoundCloud тегов часто нет);
  * .covers\\*.jpg (320 px) и .covers\\.nomedia — обложки не попадают в «Галерею»;
  * .echoes_sync.json — опись: какой файл на карте из какого трека ПК. По ней следующая синхронизация
    докладывает только новое и изменённое, а снятое с выбора может убрать (только то, что положил ECHOES).

Теги и обложка (по желанию) пишутся в копию — не в оригинал: копия собирается во временной папке на ПК и
одним заходом уходит на карту (.part → переименование), поэтому выдернутая на середине карта не оставит
битых файлов. MP3 получают ID3v2.3 в UTF-16 — так кириллицу правильно читает и старый Android.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import card_id

INDEX = "echoes_index.json"
MANIFEST = ".echoes_sync.json"
COVERS = ".covers"
LYRICS_DIR = ".lyrics"               # ECHOES Lite ищет текст и здесь: .lyrics\<имя трека>.lrc
MANUAL = "ручной поиск"              # пометка ECHOES у текста, выбранного вручную (main._manual_lyrics_search)
NET_RETRY = 7 * 86400                # «не нашлось» в кэше — столько не ищем снова (как сам плеер)
NET_WORKERS = 3
DEFAULT_SUB = r"Music\Echoes"
AUDIO = {".mp3", ".m4a", ".aac", ".ogg", ".wav", ".flac", ".opus"}   # что играет ECHOES Lite (Android 4.1)
LIKED = "Мне нравится"
BAD = '<>:"/\\|?*'
GAINS = "echoes_gain.json"            # поправки громкости level_card.py: к новому файлу старая не подходит
COVER_INDEX_PX = 320                 # .covers — как у ECHOES Lite (он и так уменьшает до 112)
COVER_TAG_PX = 500                   # обложка внутри файла — для других плееров и «Галереи» альбомов Android
RESERVE = 8 * 1024 * 1024            # не забивать карту под ноль: телефону нужно место под базу медиатеки
CHUNK = 1024 * 1024
ONLINE = re.compile(r"^[a-z][a-z0-9+.-]+:", re.I)      # «stream:…», «https://…»; буква диска — одна


# ══════════════════════════════════════════════════════════════════════════ #
#  Карты памяти
# ══════════════════════════════════════════════════════════════════════════ #

def removable_drives() -> list[dict]:
    """Вставленные съёмные диски Windows: [{root, label, fs, total, free}] (пустые картридеры пропускаются)."""
    out = []
    if sys.platform != "win32":
        return out
    k32 = ctypes.windll.kernel32
    mask = k32.GetLogicalDrives()
    for i in range(26):
        if not mask & (1 << i):
            continue
        root = f"{chr(65 + i)}:\\"
        if k32.GetDriveTypeW(ctypes.c_wchar_p(root)) != 2:            # DRIVE_REMOVABLE
            continue
        name, fs = ctypes.create_unicode_buffer(261), ctypes.create_unicode_buffer(261)
        if not k32.GetVolumeInformationW(ctypes.c_wchar_p(root), name, 261, None, None, None, fs, 261):
            continue                                                  # слот картридера без карты
        try:
            du = shutil.disk_usage(root)
        except OSError:
            continue
        out.append({"root": root, "label": name.value, "fs": fs.value, "total": du.total, "free": du.free})
    return out


def drive_title(d: dict) -> str:
    return f"{d.get('label') or 'Съёмный диск'} ({d['root'].rstrip(chr(92))})"


def eject(root: str) -> str:
    """Безопасно извлечь карту. → "" или чем помешали."""
    if sys.platform != "win32":
        return "Извлечение — только в Windows"
    letter = root[:1].upper()
    err = _eject_ioctl(letter)
    if err:
        try:                                                          # как «Извлечь» в Проводнике
            import subprocess
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"(New-Object -ComObject Shell.Application).Namespace(17).ParseName('{letter}:')"
                            f".InvokeVerb('Eject')"], capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:                                             # noqa: BLE001
            pass
        for _ in range(20):
            if not _has_media(letter):
                return ""
            time.sleep(.25)
        return err
    return ""


def _has_media(letter: str) -> bool:
    try:
        return bool(ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p(f"{letter}:\\"), None, 0, None,
                                                                 None, None, None, 0))
    except Exception:                                                 # noqa: BLE001
        return False


def _eject_ioctl(letter: str) -> str:
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                    ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    h = k32.CreateFileW(f"\\\\.\\{letter}:", 0xC0000000, 3, None, 3, 0, None)
    if h in (None, ctypes.c_void_p(-1).value):
        return "Windows не дал доступ к карте"
    got = wintypes.DWORD()

    def io(code, inp=None, n=0):
        return k32.DeviceIoControl(h, code, inp, n, None, 0, ctypes.byref(got), None)
    try:
        for _ in range(10):
            if io(0x00090018):                                        # FSCTL_LOCK_VOLUME
                break
            time.sleep(.3)
        else:
            return "Карта занята — закройте файлы с неё (Проводник, плеер) и нажмите ещё раз"
        io(0x00090020)                                                # FSCTL_DISMOUNT_VOLUME
        keep = ctypes.c_ubyte(0)
        io(0x002D4804, ctypes.byref(keep), 1)                         # IOCTL_STORAGE_MEDIA_REMOVAL: можно вынуть
        if not io(0x002D4808):                                        # IOCTL_STORAGE_EJECT_MEDIA
            return "Windows не извлёк карту"
        return ""
    finally:
        k32.CloseHandle(h)


# ══════════════════════════════════════════════════════════════════════════ #
#  Что переносить
# ══════════════════════════════════════════════════════════════════════════ #

def key(p: str) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def safe_name(name: str) -> str:
    n = "".join("_" if c in BAD or ord(c) < 32 else c for c in name).strip().rstrip(".")
    stem, ext = os.path.splitext(n or "track.mp3")
    if len(stem) > 120:                                               # FAT32 и Android 4: путь не бесконечный
        stem = stem[:120].rstrip()
    return (stem or "track") + ext


def artist_key(t: dict) -> str:
    return str(t.get("artist") or "").strip().lower()


def album_key(t: dict) -> str:
    return str(t.get("album") or "").strip().lower()


def _pl_tracks(v) -> list:
    return list((v or {}).get("tracks") or []) if isinstance(v, dict) else list(v or [])


def _pl_path(e) -> str:
    return str(e.get("path") or "") if isinstance(e, dict) else str(e or "")


def known_tracks(library, playlists) -> dict[str, dict]:
    """Всё, что ECHOES знает о треках: ключ пути → трек (медиатека важнее записи в плейлисте)."""
    out: dict[str, dict] = {}
    for t in library or []:
        if isinstance(t, dict) and t.get("path"):
            out.setdefault(key(t["path"]), t)
    for v in (playlists or {}).values():
        for e in _pl_tracks(v):
            p = _pl_path(e)
            if p and key(p) not in out:
                out[key(p)] = e if isinstance(e, dict) else {"path": p}
    return out


def select_tracks(library, playlists, sel: dict) -> list[dict]:
    """Треки к переносу по выбору {"mode": "all"|"pick", "pl": [...], "ar": [...], "al": [...], "tr": [...]}
    («tr» — отдельные треки, ключи путей key()); только те,
    чьи файлы на месте и понятны ECHOES Lite. Порядок — как в медиатеке, без повторов."""
    sel = sel or {}
    known = known_tracks(library, playlists)
    if sel.get("mode", "all") == "all":                               # и то, что есть только в плейлистах
        cand = list(known.values())
    else:
        pls, ars, als = set(sel.get("pl") or ()), set(sel.get("ar") or ()), set(sel.get("al") or ())
        want: set[str] = {key(p) for p in sel.get("tr") or () if p}
        for name, v in (playlists or {}).items():
            if name in pls:
                want.update(key(_pl_path(e)) for e in _pl_tracks(v) if _pl_path(e))
        for k, t in known.items():
            if (ars and artist_key(t) in ars) or (als and album_key(t) and album_key(t) in als):
                want.add(k)
        order = [key(t["path"]) for t in library or [] if isinstance(t, dict) and t.get("path")]
        in_lib = set(order)
        rest = [k for k in want if k not in in_lib]
        cand = [known[k] for k in order + sorted(rest) if k in want and k in known]
    out, seen = [], set(sel.get("no") or ())                          # «no» — человек сам убрал их с карты
    for t in cand:
        p = str(t.get("path") or "")
        k = key(p)
        if k in seen or Path(p).suffix.lower() not in AUDIO or not os.path.isfile(p):
            continue
        seen.add(k)
        out.append(t)
    return out


def skipped_tracks(library, playlists, sel: dict) -> list[tuple[dict, str]]:
    """Что выбрано, но на карту не попадёт, и почему: [(трек, причина)]."""
    sel = sel or {}
    known = known_tracks(library, playlists)
    if sel.get("mode", "all") == "all":
        cand = list(known.values())
    else:
        pls, ars, als = set(sel.get("pl") or ()), set(sel.get("ar") or ()), set(sel.get("al") or ())
        want = {key(p) for p in sel.get("tr") or () if p}
        for name, v in (playlists or {}).items():
            if name in pls:
                want.update(key(_pl_path(e)) for e in _pl_tracks(v) if _pl_path(e))
        cand = [t for k, t in known.items() if k in want or ars and artist_key(t) in ars
                or als and album_key(t) and album_key(t) in als]
    out = []
    for t in cand:
        p = str(t.get("path") or "")
        if ONLINE.match(p):
            out.append((t, "онлайн-трек, файла на ПК нет"))
        elif not os.path.isfile(p):
            out.append((t, "файл пропал с диска"))
        elif Path(p).suffix.lower() not in AUDIO:
            out.append((t, f"телефон не играет {Path(p).suffix or 'такой файл'}"))
    return out


def meta_hash(t: dict) -> str:
    cv = str(t.get("cover") or "")
    try:
        cm = int(os.path.getmtime(cv)) if cv else 0
    except OSError:
        cm = 0
    raw = "\x1f".join(str(t.get(k) or "") for k in ("title", "artist", "album", "genre")) + f"\x1f{cv}\x1f{cm}"
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:16]


# ══════════════════════════════════════════════════════════════════════════ #
#  Тексты песен: только с таймингами (или выбранные вручную)
# ══════════════════════════════════════════════════════════════════════════ #

_LOCAL_LYR: dict[tuple, str] = {}    # (путь, mtime, mtime .lrc) → текст с таймингами из файла / "" — нет


def _local_synced(path: str) -> str:
    lrc = os.path.splitext(path)[0] + ".lrc"
    k = (path, _mtime(path), _mtime(lrc))
    if k not in _LOCAL_LYR:
        text = ""
        try:
            from lyrics import is_synced
            from lyrics_tags import read_local_lyrics
            local = read_local_lyrics(path) or ""
            text = local if local and is_synced(local) else ""
        except Exception as e:                                        # noqa: BLE001
            print("[card] lyrics:", e)
        _LOCAL_LYR[k] = text
    return _LOCAL_LYR[k]


def track_lyrics(path: str, cache: dict) -> str | None:
    """Текст трека для телефона: .lrc / тег файла с таймингами, иначе найденный ECHOES (кэш) с таймингами или
    выбранный вами вручную. Без таймингов из сети — не берём. None — текста нет."""
    path = str(path)
    local = _local_synced(path)
    if local:
        return local
    c = (cache or {}).get(path) or {}
    text = str(c.get("text") or "")
    if text and (c.get("synced") or MANUAL in str(c.get("src") or "")):
        return text
    return None


def needs_net(path: str, cache: dict, now: float | None = None) -> bool:
    """Искать ли текст в интернете: ни разу не искали, или «не нашлось» было давно. Найденный однажды текст
    без таймингов (как и сам плеер) заново не ищем."""
    c = (cache or {}).get(str(path))
    if not isinstance(c, dict):
        return True
    if c.get("text"):
        return False
    return (now or time.time()) - float(c.get("ts") or 0) > NET_RETRY


def cache_entry(r: dict | None) -> dict:
    """Ответ fetch_lyrics_ex → запись кэша текстов ECHOES (тот же вид, что у main._lyrics_cache_put)."""
    if not r or not r.get("text"):
        return {"text": "", "src": "", "synced": False, "ts": int(time.time())}
    e = {"text": r["text"], "src": str(r.get("source") or "") + (" · синхронизированный" if r.get("synced") else ""),
         "synced": bool(r.get("synced")), "ts": int(time.time())}
    if r.get("title"):
        e.update(a=str(r.get("artist") or ""), t=str(r["title"]))
    return e


def lyrics_counts(tracks: list[dict], cache: dict) -> tuple[list[dict], int]:
    """(треки без текста, сколько из них ещё поищем в интернете)."""
    missing = [t for t in tracks if track_lyrics(t["path"], cache) is None]
    return missing, sum(1 for t in missing if needs_net(t["path"], cache))


# ══════════════════════════════════════════════════════════════════════════ #
#  План: что докопировать, что оставить, что убрать
# ══════════════════════════════════════════════════════════════════════════ #

def load_json(p: Path, default):
    try:
        with open(p, encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, type(default)) else default
    except (OSError, ValueError):
        return default


def card_files(dest: Path) -> dict[str, int]:
    out = {}
    try:
        with os.scandir(dest) as it:
            for e in it:
                if e.is_file() and os.path.splitext(e.name)[1].lower() in AUDIO:
                    try:
                        out[e.name] = e.stat().st_size
                    except OSError:
                        pass
    except OSError:
        pass
    return out


@dataclass
class Plan:
    dest: Path
    keep: dict = field(default_factory=dict)       # имя на карте → запись описи (трек уже там)
    copy: list = field(default_factory=list)       # (трек, имя на карте, "new" | "update")
    remove: list = field(default_factory=list)     # имена на карте, снятые с выбора (только при prune)
    stale: list = field(default_factory=list)      # имена, что ECHOES клал, но они сняты с выбора (prune выключен)
    manifest: dict = field(default_factory=dict)   # опись после синхронизации (без copy — те допишутся по ходу)
    on_card: int = 0                               # треков в папке сейчас
    music_bytes: int = 0                           # их размер
    add_bytes: int = 0                             # сколько добавится (с учётом заменяемых и убранных)
    free: int = -1                                 # свободно на карте; -1 — неизвестно
    total: int = -1
    tracks: list = field(default_factory=list)     # выбранные треки
    no_lyr: list = field(default_factory=list)     # из них без текста с таймингами
    n_net: int = 0                                 # из них ещё поищем в интернете
    drop: dict = field(default_factory=dict)       # новое имя → старое: MP3 уйдёт, когда на его место ляжет FLAC
    twins: list = field(default_factory=list)      # (лишний трек, тот, что останется) — одна песня дважды
    skipped: list = field(default_factory=list)    # (трек, почему не попадёт)
    alias: dict = field(default_factory=dict)      # ключ пути → ключи его двойников

    @property
    def fits(self) -> bool:
        return self.free < 0 or self.add_bytes <= max(0, self.free - RESERVE)

    @property
    def copy_bytes(self) -> int:
        return sum(_size(t["path"]) for t, _n, _w in self.copy)


def _size(p) -> int:
    try:
        return os.path.getsize(p)
    except OSError:
        return 0


def _mtime(p) -> int:
    try:
        return int(os.path.getmtime(p))
    except OSError:
        return 0


def mx_sig(down: bool, declip: bool) -> str:
    return ("16" if down else "") + ("dc" if declip else "")


def mx_of(p: str, mx: str) -> str:
    """Подпись обработки файла на ПК (card_master): только у FLAC/WAV, у остальных — пусто."""
    return mx if mx and Path(p).suffix.lower() in (".flac", ".wav") else ""


def _best(p: str):
    """Какой из двух файлов одной песни оставить: без потерь, потом больший."""
    return card_id.lossless(p), _size(p)


def drop_twins(tracks: list[dict]) -> tuple[list[dict], list[tuple[dict, dict]]]:
    """Одна и та же песня выбрана дважды (MP3 и его FLAC, копия файла) → на карту один, лучший файл."""
    by, out = {}, []
    for t in tracks:
        s = card_id.song(t)
        g = next((g for g in by.get(s[0], ()) if card_id.same_song(g[0], s)), None) if s else None
        if g is None:
            g = [s, [t]]
            out.append(g)
            if s:
                by.setdefault(s[0], []).append(g)
        else:
            g[1].append(t)
    keep, twins = [], []
    for _s, ts in out:
        top = max(ts, key=lambda t: _best(str(t["path"]))) if len(ts) > 1 else ts[0]
        keep.append(top)
        twins += [(t, top) for t in ts if t is not top]
    return keep, twins


def make_plan(tracks: list[dict], dest: Path, tags: bool = True, prune: bool = False, mx: str = "",
              kill=()) -> Plan:
    """Сверить выбор с картой. Трек узнаётся по описи, потом по самому звуку, потом по песне (card_id) — поэтому
    переезд файла, правка тегов или обложки и замена MP3 на FLAC, который на карте уже лежит, ничего не копируют.
    kill — имена на карте, которые человек сам отметил «убрать»."""
    dest = Path(dest)
    plan = Plan(dest)
    plan.tracks, plan.twins = drop_twins(tracks)
    card = card_files(dest)
    plan.on_card, plan.music_bytes = len(card), sum(card.values())
    try:
        du = shutil.disk_usage(dest if dest.exists() else dest.anchor)
        plan.free, plan.total = du.free, du.total
    except OSError:
        pass
    old = load_json(dest / MANIFEST, {}).get("files") or {}
    prev = load_json(dest / INDEX, {}).get("tracks") or {}
    files = {n: dict(e) for n, e in old.items() if isinstance(e, dict) and n in card}     # пропавшие с карты — забыть
    ours = set(files) | {n for n in prev if n in card}                # что клал ECHOES (опись или прежний индекс)
    by_src = {}
    for n, e in files.items():
        for k in [e.get("src", "")] + list(e.get("al") or ()):
            by_src.setdefault(k, n)
    alias: dict[str, list[str]] = {}
    for t, top in plan.twins:
        alias.setdefault(key(top["path"]), []).append(key(t["path"]))
    want = {key(t["path"]) for t in plan.tracks} | {k for ks in alias.values() for k in ks}

    # ── кто из треков уже лежит на карте ──
    link: dict[str, str] = {}                                         # ключ трека → имя на карте
    taken = set()
    for t in plan.tracks:
        k = key(t["path"])
        for q in [k] + alias.get(k, []):
            n = by_src.get(q)
            if n is not None and n not in taken:
                link[k] = n
                taken.add(n)
                break
    left = [t for t in plan.tracks if key(t["path"]) not in link]
    loose = [n for n in card if n not in taken]
    if left and loose:
        low = {n.lower(): n for n in loose}
        sigs: dict[str, str] = {}

        def sig(n):
            if n not in sigs:
                sigs[n] = (files.get(n) or {}).get("au") or card_id.audio_sig(dest / n)
            return sigs[n]

        def take(t, n):
            link[key(t["path"])] = n
            taken.add(n)
        rest = []
        for t in left:                                                # тот же файл под тем же именем
            p = str(t["path"])
            stem, x = os.path.splitext(safe_name(Path(p).name))
            c = next((low[c.lower()] for c in [stem + x] + [f"{stem} ({i}){x}" for i in range(2, 12)]
                      if c.lower() in low and low[c.lower()] not in taken
                      and (card[low[c.lower()]] == _size(p) or (sig(low[c.lower()]) or 1) == card_id.audio_sig(p))), None)
            if c:
                take(t, c)
            else:
                rest.append(t)
        left, rest = rest, []
        if left:                                                      # тот же звук под другим именем
            by_sig = {}
            for n in loose:
                if n not in taken and sig(n):
                    by_sig.setdefault(sig(n), []).append(n)
            for t in left:
                c = next((n for n in by_sig.get(card_id.audio_sig(t["path"]), ()) if n not in taken), None)
                if c:
                    take(t, c)
                else:
                    rest.append(t)
        if rest:                                                      # та же песня в другом файле
            by_song = {}
            for n in loose:
                if n not in taken and (files.get(n) or {}).get("src") not in want:
                    s = card_id.song(card_id.card_track(dest / n, prev.get(n)))
                    if s:
                        by_song.setdefault(s[0], []).append((n, s))
            for t in rest:
                s = card_id.song(t)
                c = [n for n, q in by_song.get(s[0], ()) if n not in taken and card_id.same_song(s, q)] if s else []
                if c:
                    take(t, max(c, key=lambda n: (card_id.lossless(n), card[n])))

    # ── что из этого надо обновить ──
    used = {n.lower() for n in card}
    add = 0
    for t in plan.tracks:
        p = str(t["path"])
        k, ss, sm = key(p), _size(p), _mtime(p)
        n = link.get(k)
        al = alias.get(k)
        if n is not None and card_id.lossless(p) and not card_id.lossless(n):
            if n in ours:
                plan.drop[""] = n                                     # на карте MP3, на ПК уже FLAC — заменить
            n = None
        if n is not None:
            e = files.get(n) or {}
            if e.get("src") != k:                                     # узнали сами: копировать нечего
                e = {**e, "src": k, "ss": ss, "sm": sm, "cs": card[n]}
            elif (e.get("ss"), e.get("sm")) != (ss, sm):              # файл на ПК тронули: звук тот же — значит, теги
                s = card_id.audio_sig(p)
                if s and s == (e.get("au") or (card_id.audio_sig(dest / n) if not e.get("mx") else "")):
                    e = {**e, "ss": ss, "sm": sm}
                else:
                    e = None
            if e is not None and "16" in mx and "16" not in e.get("mx", "") and card_id.lossless(p) \
                    and card_id.lossless(n) and card_id.hires(p) and card_id.hires(dest / n):
                e = None                                              # на карте лежит 24 бит / 96 кГц, просили легче
            if e is None:
                plan.copy.append((t, n, "update"))
                add += ss - card.get(n, 0)
            else:
                e.pop("al", None)
                if al:
                    e["al"] = al
                plan.keep[n] = e
            continue
        name = safe_name(Path(p).name)
        stem, x = os.path.splitext(name)
        n, i = name, 2
        while n.lower() in used:
            n = f"{stem} ({i}){x}"
            i += 1
        used.add(n.lower())
        plan.copy.append((t, n, "new"))
        add += ss
        if "" in plan.drop:
            o = plan.drop[n] = plan.drop.pop("")
            add -= card[o]
            if o in files:
                plan.keep[o] = files[o]
    busy = set(plan.keep) | {n for _t, n, _w in plan.copy} | set(plan.drop.values())
    for n in kill:
        if n in card and n not in busy:
            plan.remove.append(n)
            add -= card[n]
    for n, e in files.items():
        if n not in busy and n not in plan.remove:
            if prune:
                plan.remove.append(n)
                add -= card.get(n, 0)
            else:
                plan.stale.append(n)
                plan.keep[n] = e
    plan.alias = alias
    plan.add_bytes = add
    plan.manifest = dict(plan.keep)
    return plan


# ══════════════════════════════════════════════════════════════════════════ #
#  Теги, обложки и сама синхронизация
# ══════════════════════════════════════════════════════════════════════════ #

def jpeg(path: str, px: int, quality: int = 86) -> bytes | None:
    """Обложка → обычный (не progressive) JPEG не больше px×px. QImage — без PIL и без GUI-потока."""
    try:
        from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, Qt
        from PyQt6.QtGui import QImage
        im = QImage(str(path))
        if im.isNull():
            return None
        if im.width() > px or im.height() > px:
            im = im.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        im = im.convertToFormat(QImage.Format.Format_RGB888)
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        ok = im.save(buf, "JPEG", quality)
        buf.close()
        return bytes(ba.data()) if ok else None
    except Exception as e:                                            # noqa: BLE001
        print("[card] cover:", e)
        return None


def write_tags(path: str, t: dict, cover: bytes | None) -> bool:
    """Название / исполнитель / альбом / жанр из ECHOES и обложка — в файл (пустое поле файла не затирает)."""
    title, artist, album, genre = (str(t.get(k) or "").strip() for k in ("title", "artist", "album", "genre"))
    if Path(path).suffix.lower() == ".mp3":
        try:
            from mutagen.id3 import APIC, ID3, TALB, TCON, TIT2, TPE1, ID3NoHeaderError
            try:
                tags = ID3(path)
            except ID3NoHeaderError:
                tags = ID3()
            for cls, v in ((TIT2, title), (TPE1, artist), (TALB, album), (TCON, genre)):
                if v:
                    tags.setall(cls.__name__, [cls(encoding=1, text=v)])
            if cover:
                tags.delall("APIC")
                tags.add(APIC(encoding=1, mime="image/jpeg", type=3, desc="Cover", data=cover))
            tags.update_to_v23()
            tags.save(path, v2_version=3)
            return True
        except Exception as e:                                        # noqa: BLE001
            print("[card] tags:", e)
            return False
    import lyrics_tags
    ok = lyrics_tags.write_metadata(path, title, artist, album, genre)
    if cover:
        ok = lyrics_tags.write_cover(path, cover, "image/jpeg") and ok
    return ok


class CardGone(Exception):
    pass


class CardFull(Exception):
    pass


def _copy(src: str, dst: str, cancel: threading.Event, on_bytes) -> None:
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        while True:
            if cancel.is_set():
                raise InterruptedError
            b = fi.read(CHUNK)
            if not b:
                break
            fo.write(b)
            on_bytes(len(b))
        fo.flush()
        os.fsync(fo.fileno())


def _card_error(e: OSError, dest: Path) -> Exception:
    if not Path(dest.anchor).exists():
        return CardGone()
    if getattr(e, "winerror", None) == 112 or e.errno == 28:          # ERROR_DISK_FULL / ENOSPC
        return CardFull()
    return e


def sync(plan: Plan, known: dict[str, dict], playlists: dict, tags: bool = True,
         cancel: threading.Event | None = None, progress=None, lyrics: bool = False, cache: dict | None = None,
         net: bool = False, remember=None, token: str = "", down: bool = False, declip: bool = False,
         tone: bool = False, back=None, mix=None) -> dict:
    """Выполнить план. progress(доля 0..1, текст). lyrics — класть тексты с таймингами (.lyrics/*.lrc), net —
    искать недостающие в интернете (remember(список (путь, запись кэша)) — сохранить найденное в кэш ECHOES).
    down / declip — готовить FLAC/WAV на ПК (card_master: 16 бит 44,1 кГц / восстановить срезанные пики),
    tone — разобрать тембр треков и записать в индекс поправки «tq».
    back — правки с телефона, уже внесённые в playlists (card_back.Changes); mix — окно ECHOES: свести переходы
    «Микса» (card_mix).
    → итог {copied, updated, removed, failed, covers, lyrics, found, gone, full, cancelled}. Опись, тексты и
    echoes_index.json пишутся и при отмене / выдернутой карте — следующий запуск продолжит с того места."""
    cancel = cancel or threading.Event()
    say = progress or (lambda *_a: None)
    cache = dict(cache or {})
    dest = plan.dest
    res = {"copied": 0, "updated": 0, "removed": 0, "failed": [], "covers": 0, "lyrics": 0, "found": 0,
           "gone": False, "full": False, "cancelled": False}
    files = dict(plan.manifest)
    total = max(1, plan.copy_bytes)
    span = .7 if lyrics and net else .95                              # доля полосы на копирование
    mx = mx_sig(down, declip)
    tones = None if tone else {}
    done = [0]
    tmp = Path(tempfile.mkdtemp(prefix="echoes_card_"))
    cover_cache: dict[str, bytes | None] = {}
    try:
        dest.mkdir(parents=True, exist_ok=True)
        for f in dest.glob("*.part"):
            try:
                f.unlink()
            except OSError:
                pass
        def forget(n):                                                # файл с карты и всё, что к нему прилагалось
            (dest / n).unlink(missing_ok=True)
            files.pop(n, None)
            stem = os.path.splitext(n)[0]
            for extra in (dest / COVERS / (stem + ".jpg"), dest / LYRICS_DIR / (stem + ".lrc")):
                extra.unlink(missing_ok=True)
        for n in plan.remove:
            try:
                forget(n)
                res["removed"] += 1
            except OSError as e:
                err = _card_error(e, dest)
                if isinstance(err, CardGone):
                    raise err
                res["failed"].append((n, str(e)))
        _forget_gains(dest, plan.remove + list(plan.drop.values()) + [n for _t, n, w in plan.copy if w == "update"])
        for i, (t, n, why) in enumerate(plan.copy):
            if cancel.is_set():
                res["cancelled"] = True
                break
            src = str(t["path"])
            label = _label(t)
            say(span * done[0] / total, f"{i + 1} из {len(plan.copy)} · {human(done[0])} из {human(total)} · {label}")
            body = src
            mh = ""
            try:
                work = src
                if mx_of(src, mx):
                    import card_master
                    st = None
                    if declip:
                        say(span * done[0] / total, f"{i + 1} из {len(plan.copy)} · разбираю · {label}")
                        st = card_master.analyze_many([src], cancel).get(src)
                    todo = card_master.plan_for(src, declip, None, st)
                    if todo["down"] or todo["declip"]:
                        say(span * done[0] / total, f"{i + 1} из {len(plan.copy)} · готовлю для телефона · {label}")
                        m = tmp / ("m" + Path(src).suffix.lower())
                        if card_master.master(src, str(m), todo):
                            work = body = str(m)
                if tags:
                    local = tmp / ("x" + Path(src).suffix.lower())
                    shutil.copyfile(work, local)
                    cv = str(t.get("cover") or "")
                    if cv not in cover_cache:
                        cover_cache[cv] = jpeg(cv, COVER_TAG_PX, 88) if cv and os.path.isfile(cv) else None
                    if write_tags(str(local), t, cover_cache[cv]):
                        body, mh = str(local), meta_hash(t)
                part = dest / (n + ".part")
                start = done[0]
                try:
                    _copy(body, str(part), cancel, lambda b: (done.__setitem__(0, done[0] + b)))
                except InterruptedError:
                    part.unlink(missing_ok=True)
                    done[0] = start
                    res["cancelled"] = True
                    break
                if _size(part) != _size(body):
                    raise OSError("файл записался не целиком")
                os.replace(part, dest / n)
                files[n] = {"src": key(src), "ss": _size(src), "sm": _mtime(src), "cs": _size(dest / n), "mh": mh,
                            "mx": mx_of(src, mx), "au": card_id.audio_sig(src)}
                if plan.alias.get(key(src)):
                    files[n]["al"] = plan.alias[key(src)]
                if n in plan.drop:                                    # новый файл на месте — старый больше не нужен
                    forget(plan.drop[n])
                    res["replaced"] = res.get("replaced", 0) + 1
                res["updated" if why == "update" else "copied"] += 1
            except OSError as e:
                try:
                    (dest / (n + ".part")).unlink(missing_ok=True)
                except OSError:
                    pass
                err = _card_error(e, dest)
                if isinstance(err, (CardGone, CardFull)):
                    raise err
                res["failed"].append((label, str(e)))
                print("[card] copy:", src, e)
        if lyrics and net and not res["cancelled"]:
            on_card = {e.get("src") for e in files.values()}
            todo = [t for t in plan.tracks if key(t["path"]) in on_card
                    and track_lyrics(t["path"], cache) is None and needs_net(t["path"], cache)]
            if todo and not _online():
                res["offline"] = len(todo)
                todo = []
            res["found"] = fetch_missing(todo, cache, cancel, remember, token,
                                         lambda i, n, lab: say(span + (.95 - span) * i / max(1, n),
                                                               f"Ищу тексты: {i} из {n} · {lab}"))
            res["cancelled"] = cancel.is_set()
        if mix is not None and not res["cancelled"]:
            import card_mix
            r = card_mix.build(mix, dest, files, cancel, lambda f, text: say(.95, text))
            res.update(mixes=r.pairs, mixes_new=r.made, mix_skipped=r.skipped, cancelled=r.cancelled)
        if tone and not res["cancelled"]:
            import card_master
            ps = [str(t["path"]) for t in plan.tracks]
            stats = card_master.analyze_many(ps, cancel, lambda i, n, p: say(
                .95, f"Разбираю тембр: {i + 1} из {n} · {Path(p).stem}"))
            tones = {key(p): v for p, v in card_master.tones(stats).items()}
            res["toned"] = len(tones)
        if not res["cancelled"]:
            say(.97, "Тексты, обложки и плейлисты…")
    except CardGone:
        res["gone"] = True
    except CardFull:
        res["full"] = True
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if not res["gone"]:
            try:
                if lyrics:
                    res["lyrics"] = write_lyrics(dest, files, known, cache)
                res["covers"] = write_index(dest, files, known, playlists, cancel if res["cancelled"] else None, tones, back)
            except OSError as e:
                if not Path(dest.anchor).exists():
                    res["gone"] = True
                else:
                    res["failed"].append((INDEX, str(e)))
    return res


def _online() -> bool:
    """Есть ли интернет: без него поиск ответил бы «не нашлось» на всё, и треки неделю считались бы без текста."""
    import socket
    for host in ("lrclib.net", "1.1.1.1"):
        try:
            socket.create_connection((host, 443), 4).close()
            return True
        except OSError:
            pass
    return False


def _label(t: dict) -> str:
    return f"{t.get('artist') or ''} — {t.get('title') or Path(str(t.get('path') or '')).stem}".strip(" —")


def fetch_missing(tracks: list[dict], cache: dict, cancel: threading.Event, remember=None, token: str = "",
                  progress=None) -> int:
    """Поиск текстов в интернете (как сам плеер — lyrics.fetch_lyrics_ex) для треков без текста; cache
    дополняется, «не нашлось» тоже запоминается — чтобы не искать каждый раз. → сколько нашлось с таймингами."""
    if not tracks:
        return 0
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from lyrics import fetch_lyrics_ex
    say = progress or (lambda *_a: None)
    found, batch, n = 0, [], len(tracks)

    def one(t):
        if cancel.is_set():
            return t, None, False
        try:
            return t, fetch_lyrics_ex(str(t.get("title") or ""), str(t.get("artist") or ""), token,
                                      float(t.get("duration") or 0), str(t["path"]), str(t.get("album") or "")), True
        except Exception as e:                                        # noqa: BLE001
            print("[card] lyrics net:", e)
            return t, None, False                                     # сбой сети — не «не нашлось», спросим потом
    ex = ThreadPoolExecutor(max_workers=NET_WORKERS, thread_name_prefix="card-lyrics")
    try:
        futs = [ex.submit(one, t) for t in tracks]
        for i, f in enumerate(as_completed(futs)):
            if cancel.is_set():
                break
            t, r, asked = f.result()
            say(i + 1, n, _label(t))
            if not asked:
                continue
            e = cache_entry(r)
            cache[str(t["path"])] = e
            batch.append((str(t["path"]), e))
            if e["synced"]:
                found += 1
            if remember is not None and len(batch) >= 20:
                remember(batch)
                batch = []
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
        if remember is not None and batch:
            remember(batch)
    return found


def write_lyrics(dest: Path, files: dict, known: dict[str, dict], cache: dict) -> int:
    """.lyrics/<имя трека>.lrc для каждого трека на карте, у которого есть текст с таймингами. → сколько."""
    d = dest / LYRICS_DIR
    want = {}
    for n, e in files.items():
        t = known.get(e.get("src", ""))
        text = track_lyrics(t["path"], cache) if t else None
        if text:
            want[os.path.splitext(n)[0] + ".lrc"] = text
    if want:
        d.mkdir(exist_ok=True)
    for name, text in want.items():
        f = d / name
        data = "\n".join(text.splitlines()).strip().encode("utf-8") + b"\n"
        try:
            if f.is_file() and f.read_bytes() == data:
                continue
        except OSError:
            pass
        f.write_bytes(data)
    return len(want)


def _forget_gains(dest: Path, names) -> None:
    g = load_json(dest / GAINS, {})
    f = g.get("files")
    if isinstance(f, dict) and any(n in f for n in names):
        for n in names:
            f.pop(n, None)
        _atomic(dest / GAINS, g)


def write_index(dest: Path, files: dict, known: dict[str, dict], playlists: dict, cancel=None,
                tones: dict | None = None, back=None) -> int:
    """Опись + echoes_index.json для ECHOES Lite (+ .covers). → сколько обложек на месте.
    tones: ключ пути → [бас, верх] (поправка тембра «tq»); None — оставить ту, что уже в индексе."""
    prev = load_json(dest / INDEX, {}).get("tracks") or {}
    covers = dest / COVERS
    covers.mkdir(exist_ok=True)
    nm = covers / ".nomedia"
    if not nm.exists():
        nm.write_bytes(b"")
    present = card_files(dest)
    tracks, n_cov = {}, 0
    src_to_name = {}
    for n in sorted(present):
        e = files.get(n)
        t = known.get(e.get("src", "")) if e else None
        if t is None:                                                 # чужой файл / трек, о котором ECHOES забыл
            if n in prev and isinstance(prev[n], dict):
                tracks[n] = prev[n]
            continue
        for k in [e["src"]] + list(e.get("al") or ()):
            src_to_name.setdefault(k, n)
        m = {"t": str(t.get("title") or ""), "a": str(t.get("artist") or ""), "al": str(t.get("album") or ""),
             "d": int(float(t.get("duration") or 0))}
        tq = (prev.get(n) or {}).get("tq") if tones is None and isinstance(prev.get(n), dict) else (tones or {}).get(e["src"])
        if tq:
            m["tq"] = tq
        cv = str(t.get("cover") or "")
        out = covers / (os.path.splitext(n)[0] + ".jpg")
        if cv and os.path.isfile(cv) and not (cancel is not None and cancel.is_set()):
            try:
                if not out.is_file() or out.stat().st_mtime < os.path.getmtime(cv):
                    data = jpeg(cv, COVER_INDEX_PX)
                    if data:
                        out.write_bytes(data)
            except OSError as ex:
                if not Path(dest.anchor).exists():
                    raise
                print("[card] .covers:", n, ex)
        if out.is_file():
            m["c"] = f"{COVERS}/{out.name}"
            n_cov += 1
        tracks[n] = m
    lists, liked = [], []
    for name, v in (playlists or {}).items():
        fl = []
        for e in _pl_tracks(v):
            n = src_to_name.get(key(_pl_path(e))) if _pl_path(e) else None
            if n and n not in fl:
                fl.append(n)
        if name == LIKED:
            liked = fl
        elif fl:
            lists.append({"n": str(name), "f": fl})
    old = load_json(dest / INDEX, {})
    was = {str(p.get("n")) for p in old.get("playlists") or [] if isinstance(p, dict)} | set(old.get("gone") or ())
    index = {"v": 1, "stamp": time.strftime("%Y%m%d-%H%M%S"), "tracks": tracks, "playlists": lists, "liked": liked,
             "gone": sorted(n for n in was if n not in (playlists or {}))}     # удалены на ПК — убрать и на телефоне
    man = load_json(dest / MANIFEST, {})
    keep = {k: man[k] for k in ("phone", "rev") if k in man}
    if back is not None and back.mark:
        keep = {"phone": back.mark, "rev": back.rev}
    if keep.get("rev"):
        index["merged"] = keep["rev"]                                 # эти правки телефона ECHOES уже учёл
    _atomic(dest / INDEX, index)
    _atomic(dest / MANIFEST, {"v": 1, **keep, "files": {n: e for n, e in files.items() if n in present}})
    return n_cov


def _atomic(p: Path, obj) -> None:
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def human(n: float) -> str:
    n, i = float(max(0, n)), 0
    units = ("Б", "КБ", "МБ", "ГБ", "ТБ")
    while n >= 1024 and i < len(units) - 1:
        n /= 1024
        i += 1
    s = f"{n:.0f}" if i < 2 or n >= 100 else f"{n:.1f}".replace(".", ",")
    return f"{s} {units[i]}"


def tracks_word(n: int) -> str:
    n10, n100 = n % 10, n % 100
    w = "трек" if n10 == 1 and n100 != 11 else "трека" if 2 <= n10 <= 4 and not 12 <= n100 <= 14 else "треков"
    return f"{n} {w}"


# ══════════════════════════════════════════════════════════════════════════ #
#  Общее для окон; сама страница «Плеер» — pocket_page.py
# ══════════════════════════════════════════════════════════════════════════ #

from PyQt6.QtCore import QObject, Qt, pyqtSignal                               # noqa: E402
from PyQt6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,  # noqa: E402
                             QPushButton, QVBoxLayout, QWidget)

_ROLE = Qt.ItemDataRole.UserRole


def _ph():
    try:
        import ph_style
        import ph_widgets
        return ph_style, ph_widgets
    except Exception:                                                 # noqa: BLE001
        return None, None


def _btn(text: str, kind: str = "secondary") -> QPushButton:
    _s, pw = _ph()
    if pw is not None:
        return pw.text_button(text, kind)
    b = QPushButton(text)
    b.setObjectName("InlineAct")
    return b


def _chip(text: str) -> QPushButton:
    """Пилюля-переключатель (выбранная — подсвечена)."""
    _s, pw = _ph()
    if pw is not None:
        return pw.chip(text)
    b = QPushButton(text)
    b.setObjectName("InlineAct")
    b.setCheckable(True)
    return b


def _lab(text: str, role: str = "PhSub") -> QLabel:
    _s, pw = _ph()
    lb = pw.label(text, role) if pw is not None else QLabel(text)
    lb.setWordWrap(True)
    return lb


class _Bridge(QObject):
    call = pyqtSignal(object)


def lyrics_cache(win) -> dict:
    """Копия кэша текстов, найденных ECHOES (main._lyrics_cache), — для фоновых потоков."""
    f = getattr(win, "_lyrics_cache", None)
    try:
        return dict(f()) if callable(f) else {}
    except Exception as e:                                            # noqa: BLE001
        print("[card] lyrics cache:", e)
        return {}


def remember_lyrics(win, batch) -> None:
    """Найденное при синхронизации — в кэш текстов ECHOES (и плеер их покажет). Пишет файл кэша один раз
    на пачку: все, кроме последнего, кладутся в словарь, последний — через _lyrics_cache_put (он и сохраняет)."""
    get, put = getattr(win, "_lyrics_cache", None), getattr(win, "_lyrics_cache_put", None)
    if not callable(get) or not callable(put) or not batch:
        return
    try:
        c = get()
        for path, e in batch[:-1]:
            c[path] = e
        path, e = batch[-1]
        put(path, e.get("text", ""), e.get("src", ""), e.get("synced", False),
            (e.get("a", ""), e["t"]) if e.get("t") else None)
    except Exception as ex:                                           # noqa: BLE001
        print("[card] lyrics remember:", ex)


def search_lyrics_for(win, t: dict, parent=None) -> bool:
    """Ручной поиск текста для трека (то же окно, что Ctrl+Shift+L в плеере). → True — текст выбран и сохранён."""
    from manual_search import LyricsSearchDialog
    a = str(t.get("artist") or "").strip()
    ti = str(t.get("title") or Path(str(t.get("path") or "")).stem).strip()
    if a.lower() in ("unknown artist", "неизвестный исполнитель", "неизвестный артист"):
        a = ""
    token = str((getattr(win, "settings", {}) or {}).get("genius_token", "") or "")
    dlg = LyricsSearchDialog(parent or win, f"{a} - {ti}" if a else ti, float(t.get("duration") or 0), token)
    if not dlg.exec() or not dlg.result:
        return False
    r = dlg.result
    put = getattr(win, "_lyrics_cache_put", None)
    if not callable(put):
        return False
    src = str(r.get("source") or "") + (" · синхронизированный" if r.get("synced") else "") + f" · {MANUAL}"
    put(str(t["path"]), r.get("text", ""), src, bool(r.get("synced")))
    return True


class NoLyrics(QWidget):
    """Треки без текста с таймингами: выбрать → «Найти текст…» → ручной поиск по всем сайтам."""

    def __init__(self, win, tracks: list[dict], on_found=None, parent=None):
        super().__init__(parent)
        self.win, self.on_found = win, on_found
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        v.addWidget(_lab("У этих треков нет текста с таймингами — на телефоне у них не будет «Текста». Выберите "
                         "трек и нажмите «Найти текст…»: запрос можно поменять, а из найденного выбрать любой "
                         "вариант (лучше — с пометкой «С таймингами»). Выбранный текст попадёт на карту при "
                         "следующей синхронизации и появится в самом ECHOES."))
        self.find = QLineEdit()
        self.find.setPlaceholderText("Поиск…")
        self.find.setClearButtonEnabled(True)
        self.find.textChanged.connect(self._filter)
        v.addWidget(self.find)
        self.list = QListWidget()
        self.list.setObjectName("PhList")
        self.list.setMinimumHeight(300)
        self.list.itemDoubleClicked.connect(lambda _it: self.search())
        v.addWidget(self.list, 1)
        for t in sorted(tracks, key=lambda t: _label(t).lower()):
            it = QListWidgetItem(_label(t))
            it.setData(_ROLE, t)
            it.setToolTip(str(t.get("path") or ""))
            self.list.addItem(it)
        if self.list.count():
            self.list.setCurrentRow(0)
        self.status = _lab("", "PhMuted")
        v.addWidget(self.status)
        row = QHBoxLayout()
        self.go = _btn("Найти текст…", "primary")
        self.go.clicked.connect(self.search)
        row.addWidget(self.go)
        row.addStretch(1)
        v.addLayout(row)
        self._count()

    def _count(self):
        n = self.list.count()
        self.status.setText(f"Без текста: {tracks_word(n)}." if n else "У всех выбранных треков есть текст.")
        self.go.setEnabled(n > 0)

    def _filter(self, text):
        q = (text or "").strip().lower()
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setHidden(bool(q) and q not in it.text().lower())

    def search(self):
        it = self.list.currentItem()
        if it is None or it.isHidden():
            return
        t = it.data(_ROLE)
        if not search_lyrics_for(self.win, t, self):
            return
        from PyQt6 import sip
        if sip.isdeleted(self):
            return
        row = self.list.row(it)
        self.list.takeItem(row)
        self.list.setCurrentRow(min(row, self.list.count() - 1))
        self._count()
        self.status.setText(f"Текст для «{_label(t)}» сохранён. " + self.status.text())
        if self.on_found is not None:
            self.on_found()


class NoLyricsDialog(QDialog):
    def __init__(self, win, tracks, on_found=None):
        super().__init__(win)
        self.setWindowTitle("Треки без текста")
        self.resize(640, 620)
        ph, _pw = _ph()
        if ph is not None and getattr(win, "settings", {}).get("ya_layout", "phantom") == "phantom":
            try:
                self.setStyleSheet(ph.app_qss() + ph.qss() + f"QDialog{{background:{ph.BG_RAISED};}}")
            except Exception:                                         # noqa: BLE001
                pass
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 16, 22, 18)
        self.tool = NoLyrics(win, tracks, on_found, self)
        v.addWidget(self.tool, 1)


def open_page(win):
    """«Маленький плеер» (pocket_page) — из настроек, даже если раздел в меню выключен."""
    win._ya.show_page("pocket")
