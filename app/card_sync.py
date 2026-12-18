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
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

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
COVER_INDEX_PX = 320                 # .covers — как у ECHOES Lite (он и так уменьшает до 112)
COVER_TAG_PX = 500                   # обложка внутри файла — для других плееров и «Галереи» альбомов Android
RESERVE = 8 * 1024 * 1024            # не забивать карту под ноль: телефону нужно место под базу медиатеки
CHUNK = 1024 * 1024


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
    if sel.get("mode", "all") == "all":
        cand = [t for t in library or [] if isinstance(t, dict) and t.get("path")]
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
    out, seen = [], set()
    for t in cand:
        p = str(t.get("path") or "")
        k = key(p)
        if k in seen or Path(p).suffix.lower() not in AUDIO or not os.path.isfile(p):
            continue
        seen.add(k)
        out.append(t)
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


def make_plan(tracks: list[dict], dest: Path, tags: bool = True, prune: bool = False, mx: str = "") -> Plan:
    dest = Path(dest)
    plan = Plan(dest)
    plan.tracks = list(tracks)
    card = card_files(dest)
    plan.on_card, plan.music_bytes = len(card), sum(card.values())
    try:
        du = shutil.disk_usage(dest if dest.exists() else dest.anchor)
        plan.free, plan.total = du.free, du.total
    except OSError:
        pass
    old = load_json(dest / MANIFEST, {}).get("files") or {}
    files = {n: e for n, e in old.items() if isinstance(e, dict) and n in card}      # пропавшие с карты — забыть
    by_src = {}
    for n, e in files.items():
        by_src.setdefault(e.get("src", ""), n)
    used = {n.lower() for n in card}
    want = set()
    add = 0
    for t in tracks:
        p = str(t["path"])
        k, ss, sm = key(p), _size(p), _mtime(p)
        want.add(k)
        n = by_src.get(k)
        if n is not None:
            e = files[n]
            changed = e.get("ss") != ss or e.get("sm") != sm
            retag = tags and e.get("mh") and e.get("mh") != meta_hash(t)
            if changed or retag or e.get("mx", "") != mx_of(p, mx):
                plan.copy.append((t, n, "update"))
                add += ss - card.get(n, 0)
            else:
                plan.keep[n] = e
            continue
        name = safe_name(Path(p).name)
        stem, ext = os.path.splitext(name)
        adopt = next((c for c in [name] + [f"{stem} ({i}){ext}" for i in range(2, 12)]
                      if card.get(c) == ss and c not in files), None)
        if adopt is not None and not mx_of(p, mx):                    # положил старый export_to_card.py
            files[adopt] = plan.keep[adopt] = {"src": k, "ss": ss, "sm": sm, "cs": ss, "mh": ""}
            by_src[k] = adopt
            continue
        n, i = name, 2
        while n.lower() in used:
            n = f"{stem} ({i}){ext}"
            i += 1
        used.add(n.lower())
        plan.copy.append((t, n, "new"))
        add += ss
    for n, e in files.items():
        if e.get("src") not in want and n not in plan.keep:
            if prune:
                plan.remove.append(n)
                add -= card.get(n, 0)
            else:
                plan.stale.append(n)
                plan.keep[n] = e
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
         tone: bool = False) -> dict:
    """Выполнить план. progress(доля 0..1, текст). lyrics — класть тексты с таймингами (.lyrics/*.lrc), net —
    искать недостающие в интернете (remember(список (путь, запись кэша)) — сохранить найденное в кэш ECHOES).
    down / declip — готовить FLAC/WAV на ПК (card_master: 16 бит 44,1 кГц / восстановить срезанные пики),
    tone — разобрать тембр треков и записать в индекс поправки «tq».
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
        for n in plan.remove:
            try:
                (dest / n).unlink()
                files.pop(n, None)
                stem = os.path.splitext(n)[0]
                for extra in (dest / COVERS / (stem + ".jpg"), dest / LYRICS_DIR / (stem + ".lrc")):
                    if extra.is_file():
                        extra.unlink()
                res["removed"] += 1
            except FileNotFoundError:
                files.pop(n, None)
            except OSError as e:
                err = _card_error(e, dest)
                if isinstance(err, CardGone):
                    raise err
                res["failed"].append((n, str(e)))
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
                os.replace(part, dest / n)
                files[n] = {"src": key(src), "ss": _size(src), "sm": _mtime(src), "cs": _size(dest / n), "mh": mh,
                            "mx": mx_of(src, mx)}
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
                res["covers"] = write_index(dest, files, known, playlists, cancel if res["cancelled"] else None, tones)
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


def write_index(dest: Path, files: dict, known: dict[str, dict], playlists: dict, cancel=None,
                tones: dict | None = None) -> int:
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
        src_to_name[e["src"]] = n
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
    index = {"v": 1, "stamp": time.strftime("%Y%m%d-%H%M%S"), "tracks": tracks, "playlists": lists, "liked": liked}
    _atomic(dest / INDEX, index)
    _atomic(dest / MANIFEST, {"v": 1, "files": {n: e for n, e in files.items() if n in present}})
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
#  Страница (в стиле iTunes: устройство, заполнение, что переносить, «Синхронизировать»)
# ══════════════════════════════════════════════════════════════════════════ #

from PyQt6.QtCore import QObject, QRectF, Qt, QTimer, pyqtSignal              # noqa: E402
from PyQt6.QtGui import QColor, QPainter, QPainterPath                         # noqa: E402
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,  # noqa: E402
                             QLineEdit, QListWidget, QListWidgetItem, QProgressBar, QPushButton,
                             QSizePolicy, QVBoxLayout, QWidget)

_ROLE = Qt.ItemDataRole.UserRole
C_MUSIC, C_ADD, C_OTHER, C_FREE = "#4f8cff", "#9cc0ff", "#f2b535", "rgba(255,255,255,0.10)"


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


class CapacityBar(QWidget):
    """Полоса заполнения карты, как у iPod в iTunes: музыка ECHOES · добавится · другое · свободно."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(18)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.parts: list[tuple[float, str]] = []

    def set_parts(self, parts):
        self.parts = [(max(0.0, float(v)), c) for v, c in parts]
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        clip = QPainterPath()
        clip.addRoundedRect(r, r.height() / 2, r.height() / 2)
        p.setClipPath(clip)
        p.fillRect(r, QColor(255, 255, 255, 26))
        tot = sum(v for v, _c in self.parts) or 1.0
        x = r.left()
        for v, c in self.parts:
            w = r.width() * v / tot
            if w > 0 and not c.startswith("rgba"):
                p.fillRect(QRectF(x, r.top(), w + .6, r.height()), QColor(c))
            x += w
        p.end()


def _dot(color: str, text: str) -> QWidget:
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(6)
    d = QLabel()
    d.setFixedSize(9, 9)
    d.setStyleSheet(f"background:{color};border-radius:4px;")
    h.addWidget(d)
    lb = _lab(text, "PhMuted")
    lb.setWordWrap(False)
    h.addWidget(lb)
    w.lab = lb
    return w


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


class CardSync(QWidget):
    """Сама страница: карта → что переносить → «Синхронизировать»."""

    def __init__(self, win, parent=None):
        super().__init__(parent)
        self.win = win
        self._cancel = threading.Event()
        self._busy = False
        self._gen = 0
        self.plan: Plan | None = None
        self.drives: list[dict] = []
        self._bridge = getattr(getattr(win, "_ui_bridge", None), "call", None)
        if self._bridge is None:
            self._own_bridge = _Bridge(self)
            self._own_bridge.call.connect(lambda fn: fn())
            self._bridge = self._own_bridge.call
        st = self.cfg()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        v.addWidget(_lab("Вставьте SD-карту телефона в компьютер. ECHOES положит на неё треки с правильными "
                         "названиями, исполнителями, альбомами и обложками, плейлисты и «Мне нравится» — "
                         "ECHOES Lite на телефоне подхватит всё сам. В следующий раз докопируется только новое."))

        # ── устройство ──
        dev = QHBoxLayout()
        self.drive_box = QComboBox()
        self.drive_box.setMinimumWidth(220)
        self.drive_box.currentIndexChanged.connect(self._drive_changed)
        dev.addWidget(self.drive_box, 1)
        b = _btn("Обновить", "small")
        b.clicked.connect(self.refresh_drives)
        dev.addWidget(b)
        b = _btn("Другая папка…", "small")
        b.clicked.connect(self._pick_folder)
        dev.addWidget(b)
        v.addLayout(dev)
        self.dest_lab = _lab("", "PhMuted")
        v.addWidget(self.dest_lab)
        self.bar = CapacityBar()
        v.addWidget(self.bar)
        leg = QHBoxLayout()
        leg.setSpacing(14)
        self.l_music, self.l_add = _dot(C_MUSIC, "Музыка ECHOES"), _dot(C_ADD, "Добавится")
        self.l_other, self.l_free = _dot(C_OTHER, "Другое"), _dot(C_FREE, "Свободно")
        for w in (self.l_music, self.l_add, self.l_other, self.l_free):
            leg.addWidget(w)
        leg.addStretch(1)
        v.addLayout(leg)

        # ── что переносить ──
        mode = QHBoxLayout()
        self.b_all = _chip("Вся медиатека")
        self.b_pick = _chip("Выбранное")
        for b, m in ((self.b_all, "all"), (self.b_pick, "pick")):
            b.clicked.connect(lambda _=False, m=m: self._set_mode(m))
            mode.addWidget(b)
        mode.addSpacing(12)
        self.tabs = {}
        for k, text in (("pl", "Плейлисты"), ("ar", "Исполнители"), ("al", "Альбомы"), ("tr", "Треки")):
            b = _chip(text)
            b.clicked.connect(lambda _=False, k=k: self._set_tab(k))
            self.tabs[k] = b
            mode.addWidget(b)
        mode.addStretch(1)
        v.addLayout(mode)
        self.pick = QWidget()
        pv = QVBoxLayout(self.pick)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.setSpacing(6)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Поиск…")
        self.find.setClearButtonEnabled(True)
        self.find.textChanged.connect(self._filter)
        pv.addWidget(self.find)
        self.list = QListWidget()
        self.list.setObjectName("PhList")
        self.list.setMinimumHeight(220)
        self.list.itemChanged.connect(self._item_changed)
        pv.addWidget(self.list, 1)
        v.addWidget(self.pick, 1)
        self.filler = QWidget()                                       # «Вся медиатека»: место списка — пустое
        v.addWidget(self.filler, 1)

        # ── настройки переноса ──
        self.o_tags = QCheckBox("Записывать теги и обложку в сами файлы на карте (для других плееров телефона)")
        self.o_tags.setChecked(bool(st.get("tags", True)))
        self.o_tags.toggled.connect(lambda on: self._opt("tags", on))
        v.addWidget(self.o_tags)
        self.o_prune = QCheckBox("Убирать с карты треки, снятые с выбора (только те, что положил ECHOES)")
        self.o_prune.setChecked(bool(st.get("prune", False)))
        self.o_prune.toggled.connect(lambda on: self._opt("prune", on))
        v.addWidget(self.o_prune)
        self.o_lyr = QCheckBox("Тексты песен с таймингами (ECHOES Lite покажет их в «Тексте»)")
        self.o_lyr.setChecked(bool(st.get("lyrics", True)))
        self.o_lyr.toggled.connect(lambda on: (self._opt("lyrics", on), self.o_net.setEnabled(on)))
        v.addWidget(self.o_lyr)
        self.o_net = QCheckBox("Искать в интернете тексты, которых ещё нет (один раз на трек)")
        self.o_net.setChecked(bool(st.get("lyrics_net", True)))
        self.o_net.setEnabled(self.o_lyr.isChecked())
        self.o_net.toggled.connect(lambda on: self._opt("lyrics_net", on))
        v.addWidget(self.o_net)
        self.o_down = QCheckBox("Готовить FLAC/WAV на ПК: 24 бит и 96 кГц → 16 бит 44,1 кГц (лучше и легче, чем пересчёт на телефоне)")
        self.o_down.setChecked(bool(st.get("down", True)))
        self.o_down.toggled.connect(lambda on: self._opt("down", on))
        v.addWidget(self.o_down)
        self.o_declip = QCheckBox("Восстанавливать срезанные пики пережатых FLAC/WAV (деклиппер, медленно; запас −3 дБ)")
        self.o_declip.setChecked(bool(st.get("declip", False)))
        self.o_declip.toggled.connect(lambda on: self._opt("declip", on))
        v.addWidget(self.o_declip)
        self.o_tone = QCheckBox("Разбирать тембр треков для «Выравнивать тембр» в ECHOES Lite (первый раз — долго)")
        self.o_tone.setChecked(bool(st.get("tone", True)))
        self.o_tone.toggled.connect(lambda on: self._opt("tone", on))
        v.addWidget(self.o_tone)

        srow = QHBoxLayout()
        self.summary = _lab("")
        srow.addWidget(self.summary, 1)
        self.nolyr = _btn("Без текста…", "small")
        self.nolyr.setToolTip("Треки без текста с таймингами — найти текст вручную")
        self.nolyr.clicked.connect(self._open_no_lyrics)
        self.nolyr.hide()
        srow.addWidget(self.nolyr, 0, Qt.AlignmentFlag.AlignTop)
        v.addLayout(srow)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1000)
        self.progress.hide()
        v.addWidget(self.progress)
        self.status = _lab("", "PhMuted")
        v.addWidget(self.status)
        row = QHBoxLayout()
        self.go = _btn("Синхронизировать", "primary")
        self.go.clicked.connect(self.start)
        row.addWidget(self.go)
        self.stop = _btn("Остановить", "secondary")
        self.stop.clicked.connect(self._cancel.set)
        self.stop.hide()
        row.addWidget(self.stop)
        row.addStretch(1)
        self.apk = _btn("ECHOES Lite на карту…", "ghost")
        self.apk.clicked.connect(self._put_apk)
        row.addWidget(self.apk)
        self.ej = _btn("Извлечь карту", "secondary")
        self.ej.clicked.connect(self._eject)
        row.addWidget(self.ej)
        v.addLayout(row)

        self._replan = QTimer(self)
        self._replan.setSingleShot(True)
        self._replan.setInterval(250)
        self._replan.timeout.connect(self._make_plan)
        self._watch = QTimer(self)                                    # вставили / вынули карту — заметить самим
        self._watch.setInterval(2500)
        self._watch.timeout.connect(self._poll_drives)
        self._watch.start()
        self.destroyed.connect(lambda *_: self._cancel.set())
        self._tab = st.get("tab", "pl")
        self._set_mode(st.get("mode", "all"), save=False)
        self.refresh_drives()

    # ── настройки ── #
    def cfg(self) -> dict:
        s = getattr(self.win, "settings", None)
        if not isinstance(s, dict):
            return {}
        c = s.get("card_sync")
        if not isinstance(c, dict):
            c = s["card_sync"] = {}
        return c

    def _save(self):
        try:
            self.win._schedule_settings_save()
        except Exception:                                             # noqa: BLE001
            pass

    def _opt(self, k, on):
        self.cfg()[k] = bool(on)
        self._save()
        self._replan.start()

    # ── карта ── #
    def dest(self) -> Path | None:
        c = self.cfg()
        if c.get("custom"):
            return Path(c["custom"])
        i = self.drive_box.currentIndex()
        if 0 <= i < len(self.drives):
            return Path(self.drives[i]["root"]) / (c.get("sub") or DEFAULT_SUB)
        return None

    def refresh_drives(self):
        self.drives = removable_drives()
        want = self.cfg().get("drive", "")
        self.drive_box.blockSignals(True)
        self.drive_box.clear()
        for d in self.drives:
            self.drive_box.addItem(f"{drive_title(d)} · {d.get('fs') or ''} · {human(d['total'])}")
        if not self.drives:
            self.drive_box.addItem("Карта не найдена — вставьте её в компьютер")
        idx = next((i for i, d in enumerate(self.drives) if d["root"] == want), 0)
        self.drive_box.setCurrentIndex(idx)
        self.drive_box.blockSignals(False)
        self._drive_changed(idx)

    def _poll_drives(self):
        if self._busy or not self.isVisible():
            return
        if [d["root"] for d in removable_drives()] != [d["root"] for d in self.drives]:
            self.refresh_drives()

    def _drive_changed(self, i):
        if 0 <= i < len(self.drives) and not self.cfg().get("custom"):
            self.cfg()["drive"] = self.drives[i]["root"]
            self._save()
        d = self.dest()
        if d is None:
            self.dest_lab.setText("Нет карты. Если телефон подключён кабелем — вставьте карту в картридер "
                                  "или выберите папку кнопкой «Другая папка…».")
        else:
            extra = " · своя папка (кнопка «Другая папка…» → «Отмена» вернёт карту)" if self.cfg().get("custom") else ""
            self.dest_lab.setText(f"Папка на карте: {d}{extra}")
        self._replan.start()

    def _pick_folder(self):
        start = str(self.dest() or "")
        f = QFileDialog.getExistingDirectory(self, "Папка с музыкой на карте", start)
        c = self.cfg()
        if not f:
            if c.pop("custom", None) is not None:
                self._save()
                self._drive_changed(self.drive_box.currentIndex())
            return
        f = str(Path(f))
        root = next((d["root"] for d in self.drives if f.upper().startswith(d["root"].upper())), None)
        if root is not None:                                          # папка на той же карте — запомнить как подпапку
            c.pop("custom", None)
            c["drive"], c["sub"] = root, (f[len(root):] or DEFAULT_SUB)
            self.refresh_drives()
        else:
            c["custom"] = f
            self._drive_changed(self.drive_box.currentIndex())
        self._save()

    # ── выбор ── #
    def _set_mode(self, m, save=True):
        self.b_all.setChecked(m == "all")
        self.b_pick.setChecked(m == "pick")
        self.pick.setVisible(m == "pick")
        self.filler.setVisible(m != "pick")
        for b in self.tabs.values():
            b.setVisible(m == "pick")
        if save:
            self.cfg()["mode"] = m
            self._save()
        if m == "pick":
            self._set_tab(self._tab)
        self._replan.start()

    def _set_tab(self, k):
        self._tab = k
        for kk, b in self.tabs.items():
            b.setChecked(kk == k)
        self.cfg()["tab"] = k
        self._fill()

    def _groups(self, k) -> list[tuple[str, str, int]]:
        """(ключ, подпись, сколько треков) для вкладки."""
        lib = [t for t in getattr(self.win, "library", []) or [] if isinstance(t, dict)]
        if k == "tr":                                                 # отдельные треки: «исполнитель — название»
            out, seen = [], set()
            for t in lib:
                p = str(t.get("path") or "")
                if not p or key(p) in seen or Path(p).suffix.lower() not in AUDIO:
                    continue
                seen.add(key(p))
                who, name = str(t.get("artist") or "").strip(), str(t.get("title") or "").strip() or Path(p).stem
                tag = "   [FLAC]" if p.lower().endswith(".flac") else ""
                out.append((key(p), (f"{who} — {name}" if who else name) + tag, -1))
            out.sort(key=lambda x: x[1].lower())
            return out
        if k == "pl":
            out = []
            for name, v in (getattr(self.win, "playlists", {}) or {}).items():
                out.append((name, str(name), len(_pl_tracks(v))))
            return out
        groups: dict[str, list] = {}
        for t in lib:
            g = artist_key(t) if k == "ar" else album_key(t)
            if g:
                groups.setdefault(g, []).append(t)
        out = []
        for g, ts in groups.items():
            if k == "ar":
                out.append((g, str(ts[0].get("artist") or "").strip(), len(ts)))
            else:
                art = {str(t.get("artist") or "").strip() for t in ts}
                who = next(iter(art)) if len(art) == 1 else "разные исполнители"
                out.append((g, f"{str(ts[0].get('album') or '').strip()} — {who}", len(ts)))
        out.sort(key=lambda x: x[1].lower())
        return out

    def _fill(self):
        chosen = set(self.cfg().get(self._tab) or ())
        self.list.blockSignals(True)
        self.list.clear()
        for g, text, n in self._groups(self._tab):
            it = QListWidgetItem(text if n < 0 else f"{text}   ·   {tracks_word(n)}")
            it.setData(_ROLE, g)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if g in chosen else Qt.CheckState.Unchecked)
            self.list.addItem(it)
        if not self.list.count():
            it = QListWidgetItem({"pl": "Плейлистов пока нет", "ar": "Исполнителей нет",
                                  "al": "Альбомов нет — у треков не указан альбом",
                                  "tr": "Медиатека пуста"}[self._tab])
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list.addItem(it)
        self.list.blockSignals(False)
        self._filter(self.find.text())

    def _filter(self, text):
        q = (text or "").strip().lower()
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setHidden(bool(q) and q not in it.text().lower())

    def _item_changed(self, it):
        g = it.data(_ROLE)
        if g is None:
            return
        cur = list(self.cfg().get(self._tab) or [])
        if it.checkState() == Qt.CheckState.Checked and g not in cur:
            cur.append(g)
        elif it.checkState() != Qt.CheckState.Checked and g in cur:
            cur.remove(g)
        self.cfg()[self._tab] = cur
        self._save()
        self._replan.start()

    def selection(self) -> dict:
        c = self.cfg()
        return {"mode": c.get("mode", "all"), "pl": c.get("pl") or [], "ar": c.get("ar") or [],
                "al": c.get("al") or [], "tr": c.get("tr") or []}

    # ── план ── #
    def _make_plan(self):
        if self._busy:
            return
        d = self.dest()
        self._gen += 1
        gen = self._gen
        if d is None:
            self.plan = None
            self._show_plan(None, None)
            return
        lib = list(getattr(self.win, "library", []) or [])
        pls = dict(getattr(self.win, "playlists", {}) or {})
        sel, tags, prune = self.selection(), self.o_tags.isChecked(), self.o_prune.isChecked()
        mx = mx_sig(self.o_down.isChecked(), self.o_declip.isChecked())
        cache = lyrics_cache(self.win) if self.o_lyr.isChecked() else None
        self.summary.setText("Сверяю карту с медиатекой…")

        def work():
            try:
                tracks = select_tracks(lib, pls, sel)
                plan = make_plan(tracks, d, tags, prune, mx)
                plan.n_sel = len(tracks)
                if cache is not None:
                    plan.no_lyr, plan.n_net = lyrics_counts(tracks, cache)
            except Exception as e:                                    # noqa: BLE001
                print("[card] plan:", e)
                plan = None
            self._bridge.emit(lambda: gen == self._gen and self._show_plan(plan, d))
        threading.Thread(target=work, daemon=True, name="card-plan").start()

    def _alive(self) -> bool:
        from PyQt6 import sip
        return not sip.isdeleted(self)

    def _show_plan(self, plan, d):
        if not self._alive():
            return
        self.plan = plan
        if plan is None:
            self.bar.set_parts([])
            for w in (self.l_music, self.l_add, self.l_other, self.l_free):
                w.lab.setText("")
            self.summary.setText("Выберите карту." if d is None else "Не получилось прочитать карту.")
            self._sync_buttons()
            return
        used = plan.total - plan.free if plan.total > 0 else 0
        other = max(0, used - plan.music_bytes)
        add = max(0, plan.add_bytes)
        free_after = max(0, plan.free - plan.add_bytes) if plan.free >= 0 else 0
        self.bar.set_parts([(plan.music_bytes + min(0, plan.add_bytes), C_MUSIC), (add, C_ADD),
                            (other, C_OTHER), (free_after, C_FREE)] if plan.total > 0 else [])
        self.l_music.lab.setText(f"Музыка ECHOES · {human(plan.music_bytes)}")
        self.l_add.lab.setText(f"Добавится · {human(add)}" if plan.add_bytes >= 0
                               else f"Освободится · {human(-plan.add_bytes)}")
        self.l_other.lab.setText(f"Другое · {human(other)}")
        self.l_free.lab.setText(f"Свободно · {human(plan.free)}" if plan.free >= 0 else "Свободно · ?")
        new = sum(1 for _t, _n, w in plan.copy if w == "new")
        upd = len(plan.copy) - new
        parts = [f"Выбрано: {tracks_word(getattr(plan, 'n_sel', 0))}", f"на карте сейчас: {plan.on_card}"]
        if new:
            parts.append(f"докопировать: {new} ({human(plan.copy_bytes)})")
        if upd:
            parts.append(f"обновить: {upd}")
        if plan.remove:
            parts.append(f"убрать: {len(plan.remove)}")
        if not getattr(plan, "n_sel", 0):
            parts.append("ничего не выбрано — отметьте плейлисты, исполнителей или альбомы")
        elif not plan.copy and not plan.remove:
            parts.append("всё уже на карте — «Синхронизировать» обновит плейлисты и обложки")
        text = " · ".join(parts) + "."
        n_sel = getattr(plan, "n_sel", 0)
        lyr_on = self.o_lyr.isChecked() and n_sel > 0
        if lyr_on:
            text += f" Тексты с таймингами: {n_sel - len(plan.no_lyr)} из {n_sel}"
            if plan.n_net and self.o_net.isChecked():
                text += f", ещё {plan.n_net} поищу в интернете при синхронизации"
            text += "."
        self.nolyr.setVisible(lyr_on and bool(plan.no_lyr))
        self.nolyr.setText(f"Без текста: {len(plan.no_lyr)}…")
        if plan.stale:
            text += (f" Ещё {tracks_word(len(plan.stale))} на карте сняты с выбора — их уберёт галочка "
                     "«Убирать с карты…».")
        if not plan.fits:
            text += (f" Не влезает: не хватает {human(plan.add_bytes - plan.free + RESERVE)} — снимите часть "
                     "выбора или включите «Убирать с карты…».")
        self.summary.setText(text)
        self._sync_buttons()

    def _sync_buttons(self):
        ok = (self.plan is not None and self.plan.fits and not self._busy
              and getattr(self.plan, "n_sel", 0) > 0)              # пустой выбор + «Убирать» не стирает всю карту
        self.go.setEnabled(ok)
        self.ej.setEnabled(not self._busy and bool(self.drives) and not self.cfg().get("custom"))
        self.apk.setEnabled(not self._busy and self.dest() is not None)
        for w in (self.b_all, self.b_pick, self.o_tags, self.o_prune, self.o_lyr, self.o_down, self.o_declip, self.o_tone,
                  self.drive_box, self.list):
            w.setEnabled(not self._busy)
        self.o_net.setEnabled(not self._busy and self.o_lyr.isChecked())

    # ── синхронизация ── #
    def start(self):
        plan = self.plan
        if plan is None or self._busy or not plan.fits or not getattr(plan, "n_sel", 0):
            return
        self._busy = True
        self._cancel.clear()
        self._sync_buttons()
        self.go.hide()
        self.stop.show()
        self.progress.setValue(0)
        self.progress.show()
        self.status.setText("Начинаю…")
        known = known_tracks(getattr(self.win, "library", []), getattr(self.win, "playlists", {}))
        pls = dict(getattr(self.win, "playlists", {}) or {})
        tags = self.o_tags.isChecked()
        lyr, net = self.o_lyr.isChecked(), self.o_net.isChecked()
        down, declip, tone = self.o_down.isChecked(), self.o_declip.isChecked(), self.o_tone.isChecked()
        cache = lyrics_cache(self.win) if lyr else None
        token = str((getattr(self.win, "settings", {}) or {}).get("genius_token", "") or "")
        cancel, bridge, win = self._cancel, self._bridge, self.win

        def prog(frac, text):
            bridge.emit(lambda: self._progress(frac, text))

        def remember(batch):                                          # найденное — в кэш текстов ECHOES
            bridge.emit(lambda b=list(batch): remember_lyrics(win, b))

        def work():
            try:
                res = sync(plan, known, pls, tags, cancel, prog, lyr, cache, net, remember, token, down, declip, tone)
            except Exception as e:                                    # noqa: BLE001
                print("[card] sync:", e)
                res = {"error": str(e)}
            bridge.emit(lambda: self._done(res))
        threading.Thread(target=work, daemon=True, name="card-sync").start()

    def _progress(self, frac, text):
        if not self._alive():
            return
        self.progress.setValue(int(1000 * max(0.0, min(1.0, frac))))
        self.status.setText(text)

    def _done(self, res):
        if not self._alive():
            return
        self.progress.hide()
        self._busy = False
        self.stop.hide()
        self.go.show()
        if res.get("error"):
            text = f"Синхронизация прервалась: {res['error']}"
        elif res.get("gone"):
            text = "Карта отключилась. Вставьте её снова и нажмите «Синхронизировать» — продолжу с того же места."
        else:
            bits = []
            if res["copied"]:
                bits.append(f"скопировано {tracks_word(res['copied'])}")
            if res["updated"]:
                bits.append(f"обновлено {res['updated']}")
            if res["removed"]:
                bits.append(f"убрано {res['removed']}")
            bits.append(f"обложек {res['covers']}")
            if res.get("toned"):
                bits.append(f"поправок тембра {res['toned']}")
            if self.o_lyr.isChecked():
                bits.append(f"текстов {res.get('lyrics', 0)}"
                            + (f" (новых из интернета: {res['found']})" if res.get("found") else ""))
            head = "Остановлено" if res["cancelled"] else "Карта заполнилась" if res["full"] else "Готово"
            text = f"{head}: " + ", ".join(bits) + "."
            if res["full"]:
                text += " Карта заполнена — снимите часть выбора."
            if res.get("offline"):
                text += f" Нет интернета — тексты для {tracks_word(res['offline'])} поищу в следующий раз."
            if res["failed"]:
                text += f" Не вышло: {len(res['failed'])} — " + "; ".join(n for n, _e in res["failed"][:3])
            if not res["cancelled"] and not res["full"]:
                text += " Можно нажать «Извлечь карту» и вставить её в телефон."
            try:
                self.win._toast("Музыка на карте обновлена" if not res["cancelled"] else "Синхронизация остановлена")
            except Exception:                                         # noqa: BLE001
                pass
        self.status.setText(text)
        self._make_plan()

    def _open_no_lyrics(self):
        plan = self.plan
        if plan is None or not plan.no_lyr or self._busy:
            return
        dlg = NoLyricsDialog(self.win, plan.no_lyr, on_found=lambda: self._alive() and self._replan.start())
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._nolyr_dlg = dlg
        try:
            import inapp
            inapp.present(self.win, dlg, "Треки без текста")
        except Exception:                                             # noqa: BLE001
            dlg.show()

    def _eject(self):
        i = self.drive_box.currentIndex()
        if self._busy or not 0 <= i < len(self.drives):
            return
        root = self.drives[i]["root"]
        self.status.setText("Извлекаю карту…")
        self.ej.setEnabled(False)
        bridge = self._bridge

        def work():
            err = eject(root)
            bridge.emit(lambda: self._ejected(root, err))
        threading.Thread(target=work, daemon=True, name="card-eject").start()

    def _ejected(self, root, err):
        if not self._alive():
            return
        self.status.setText(f"Не получилось извлечь: {err}" if err else
                            f"Карту {root.rstrip(chr(92))} можно доставать и вставлять в телефон.")
        self.refresh_drives()

    def _put_apk(self):
        d = self.dest()
        if d is None:
            return
        start = self.cfg().get("apk") or str(Path.home() / "Downloads" / "ECHOES_PHONE" / "android" / "build")
        f, _ = QFileDialog.getOpenFileName(self, "ECHOES Lite (APK)", start, "Android (*.apk)")
        if not f:
            return
        self.cfg()["apk"] = str(Path(f).parent)
        self._save()
        try:
            shutil.copy2(f, Path(d.anchor) / Path(f).name)
            self.status.setText(f"{Path(f).name} — в корне карты. На телефоне: «Мои файлы» → карта → нажать на APK.")
        except OSError as e:
            self.status.setText(f"APK не скопирован: {e}")


class CardSyncDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.setWindowTitle("Музыка на телефон")
        self.resize(760, 720)
        ph, _pw = _ph()
        if ph is not None and getattr(win, "settings", {}).get("ya_layout", "phantom") == "phantom":
            try:
                self.setStyleSheet(ph.app_qss() + ph.qss() + f"QDialog{{background:{ph.BG_RAISED};}}")
            except Exception:                                         # noqa: BLE001
                pass
        v = QVBoxLayout(self)                                         # заголовок и «×» / «‹ Назад» — у панели
        v.setContentsMargins(22, 16, 22, 18)
        self.tool = CardSync(win, self)
        v.addWidget(self.tool, 1)

    def done(self, r):
        if self.tool._busy:                                           # не бросать копирование на полпути
            self.tool._cancel.set()
        super().done(r)


def open_page(win):
    """Настройки → Медиатека → «Музыка на телефон». В Phantom — страницей внутри настроек (с «‹ Назад»)."""
    dlg = getattr(win, "_card_sync_dlg", None)
    try:
        if dlg is not None and dlg.isVisible():
            dlg.raise_()
            return dlg
    except RuntimeError:
        pass
    dlg = CardSyncDialog(win)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    win._card_sync_dlg = dlg
    dlg.destroyed.connect(lambda *_: setattr(win, "_card_sync_dlg", None))
    try:
        import inapp
        inapp.present(win, dlg, "Музыка на телефон")
    except Exception:                                                 # noqa: BLE001
        dlg.show()
    return dlg
