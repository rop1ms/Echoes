# track_trim.py
"""
«Обрезать…» в меню трека: оставить кусок песни и либо заменить им сам трек (с откатом), либо сохранить копией.

Качество не теряется: MP3, M4A, OGG и Opus режутся по готовым кускам без пересжатия (точность — сотые доли секунды), FLAC
и WAV — точно по отсчётам. Теги и обложка переезжают, время строк в тексте сдвигается.

Замена: прежний файл сначала копируется в ~/Echoes/trim_backup и записывается в index.json, и только потом на его место
встаёт обрезанный. Путь к файлу тот же, поэтому плейлисты, лайки и история остаются. «Вернуть до обрезки» в том же меню
возвращает самый первый вариант, даже если резали несколько раз.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import data_home

COPY = {".mp3", ".m4a", ".mp4", ".aac", ".ogg", ".opus", ".wma"}      # режутся без пересжатия
EXACT = {".flac", ".wav"}                                            # без потерь: перекодируются бит в бит
MIN_LEN = 1.0
_LOCK = threading.Lock()


# ══════════════════════════ файлы ══════════════════════════ #

def can(path) -> bool:
    p = Path(str(path or ""))
    return p.suffix.lower() in COPY | EXACT and p.is_file()


def fmt(sec: float, tenths=True) -> str:
    t = max(0, int(round(sec * 10)))
    m, s = divmod(t // 10, 60)
    return f"{m}:{s:02d}" + (f".{t % 10}" if tenths else "")


def parse(text: str) -> float | None:
    """«1:02.5», «62,5» → секунды."""
    m = re.fullmatch(r"\s*(?:(\d+):)?(\d+(?:[.,]\d+)?)\s*", str(text or ""))
    return int(m[1] or 0) * 60 + float(m[2].replace(",", ".")) if m else None


def duration(path) -> float:
    import mutagen
    m = mutagen.File(str(path))
    return float(m.info.length) if m is not None and m.info is not None else 0.0


_TS = re.compile(r"\[(\d{1,3}):(\d{2})(?:([.:])(\d{1,3}))?\]")
_WTS = re.compile(r"<(\d{1,3}):(\d{2})\.(\d{2,3})>")


def shift_lrc(text: str, a: float, b: float) -> str:
    """Текст с таймингами → для куска a…b. Строки, которых в куске нет, убираются; обычный текст не меняется."""
    def sec(m, frac):
        return int(m[1]) * 60 + int(m[2]) + (float("0." + frac) if frac else 0.0)

    def word(m):
        t = max(0.0, sec(m, m[3]) - a)
        return f"<{int(t // 60):02d}:{t % 60:05.2f}>"
    out = []
    for line in (text or "").splitlines():
        ts = list(_TS.finditer(line))
        if not ts:
            out.append(line)
            continue
        keep = [sec(m, m[4]) - a for m in ts if a - 0.05 <= sec(m, m[4]) < b]
        if keep:
            body = _WTS.sub(word, _TS.sub("", line))
            out.append("".join(f"[{int(max(0, t) // 60):02d}:{min(59.99, max(0.0, t) % 60):05.2f}]" for t in keep) + body)
    return "\n".join(out)


def copy_tags(src, dst, title=None, cut=None):
    """Все теги и обложка src → dst. title — новое название; cut=(a, b) — сдвинуть время в тексте песни."""
    import mutagen
    from mutagen.flac import FLAC
    from mutagen.id3 import ID3, TIT2
    from mutagen.mp3 import MP3
    from mutagen.mp4 import MP4
    s, d = mutagen.File(str(src)), mutagen.File(str(dst))
    if s is None or d is None or s.tags is None and not title:
        return
    if isinstance(s.tags, ID3) or isinstance(d, MP3):          # MP3 и WAV
        if d.tags is None:
            d.add_tags()
        for f in (s.tags or ID3()).values():
            if cut and f.FrameID == "SYLT":
                f.text = [(x, int(ms - cut[0] * 1000)) for x, ms in f.text if cut[0] * 1000 <= ms < cut[1] * 1000]
            elif cut and f.FrameID == "USLT":
                f.text = shift_lrc(f.text, *cut)
            elif f.FrameID in ("TLEN", "CHAP", "CTOC"):        # старая длина и главы больше не верны
                continue
            d.tags.add(f)
        if title:
            d.tags.setall("TIT2", [TIT2(encoding=3, text=title)])
        if isinstance(d, MP3):
            d.save(v2_version=3 if s.tags is not None and s.tags.version[:2] == (2, 3) else 4)
        else:
            d.save()
        return
    if d.tags is None:
        d.add_tags()
    d.tags.clear()
    for k, v in (s.tags or {}).items():
        d[k] = v
    for k in list(d.keys()):
        if cut and k.lower() in ("lyrics", "unsyncedlyrics", "syncedlyrics", "\xa9lyr"):
            d[k] = [shift_lrc(str(x), *cut) for x in d[k]]
    if title:
        d["\xa9nam" if isinstance(d, MP4) else "title"] = [title]
    if isinstance(s, FLAC) and isinstance(d, FLAC):
        d.clear_pictures()
        for p in s.pictures:
            d.add_picture(p)
    d.save()


def cut(src, dst, a: float, b: float, title=None):
    """Кусок a…b файла src → dst (то же расширение). Ошибка — исключением, недоделанный dst удаляется."""
    import daw_dsp
    ff = daw_dsp.ffmpeg_exe()
    if not ff:
        raise RuntimeError("нет ffmpeg — нечем резать")
    ext = Path(src).suffix.lower()
    codec = ["-c", "copy"]
    if ext == ".flac":
        codec = ["-c:a", "flac"]
    elif ext == ".wav":
        r = subprocess.run([ff, "-hide_banner", "-nostdin", "-i", str(src)], capture_output=True, creationflags=daw_dsp._NOWIN)
        m = re.search(r"Audio: (pcm_\w+)", r.stderr.decode("utf-8", "ignore"))
        codec = ["-c:a", m[1] if m else "pcm_s16le"]
    # -ss после -i: отсчёт с начала файла — у MP3 с плавающим битрейтом быстрый переход промахивается на секунды
    cmd = [ff, "-v", "error", "-nostdin", "-y", "-i", str(src), "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-map", "0:a:0",
           "-map_metadata", "-1", "-map_chapters", "-1", *codec, str(dst)]
    try:
        r = subprocess.run(cmd, capture_output=True, creationflags=daw_dsp._NOWIN | daw_dsp._LOWPRI, timeout=300)
        if r.returncode or not os.path.isfile(dst):
            err = r.stderr.decode("utf-8", "ignore").strip().splitlines()
            raise RuntimeError(err[-1] if err else "ffmpeg не справился")
        n = duration(dst)
        if abs(n - (b - a)) > 0.5:
            raise RuntimeError(f"получилось {fmt(n)} вместо {fmt(b - a)}")
        copy_tags(src, dst, title, (a, b))
    except Exception:
        Path(dst).unlink(missing_ok=True)
        raise


# ── откат ── #

def _dir() -> Path:
    return data_home.root() / "trim_backup"


def _key(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _index() -> dict:
    try:
        d = json.loads((_dir() / "index.json").read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_index(d: dict):
    f = _dir() / "index.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, f)


def backup_of(path) -> dict | None:
    """Запись о прежнем файле, если трек обрезали и его можно вернуть."""
    e = _index().get(_key(path))
    return e if e and (_dir() / e["file"]).is_file() else None


def _copy(src, dst):
    shutil.copy2(src, dst)
    if os.path.getsize(src) != os.path.getsize(dst):
        raise OSError("копия вышла неполной")


def keep_original(path, lyrics=None):
    """Прежний файл (и .lrc рядом) — в запас. Резали раньше — остаётся самый первый."""
    with _LOCK:
        _dir().mkdir(parents=True, exist_ok=True)
        if backup_of(path):
            return
        name = hashlib.sha1(f"{_key(path)}|{time.time_ns()}".encode("utf-8", "replace")).hexdigest()[:20]
        ext = Path(path).suffix
        _copy(path, _dir() / (name + ext))
        lrc = Path(path).with_suffix(".lrc")
        if lrc.is_file():
            _copy(lrc, _dir() / (name + ".lrc"))
        d = _index()
        d[_key(path)] = {"file": name + ext, "lrc": name + ".lrc" if lrc.is_file() else "", "lyrics": lyrics,
                         "ts": int(time.time())}
        _save_index(d)


def forget_backup(path):
    with _LOCK:
        d = _index()
        e = d.pop(_key(path), None)
        if e:
            _save_index(d)
            for n in (e["file"], e.get("lrc")):
                if n:
                    (_dir() / n).unlink(missing_ok=True)


def tmp_for(path) -> str:
    p = Path(path)
    return str(p.with_name(f".echoes-trim-{time.time_ns():x}{p.suffix}"))


def copy_name(path) -> str:
    """Свободное имя рядом: «Песня (фрагмент).mp3», «Песня (фрагмент 2).mp3»…"""
    p = Path(path)
    for n in range(1, 1000):
        q = p.with_name(f"{p.stem} (фрагмент{'' if n == 1 else f' {n}'}){p.suffix}")
        if not q.exists() and not q.with_suffix(".lrc").exists():
            return str(q)
    raise OSError("слишком много копий рядом")


# ══════════════════════════ плеер ══════════════════════════ #

def _swap(win, path, tmp, place, done):
    """Поставить tmp на место path. Если трек открыт в плеере, отпустить файл и открыть снова; place(сек) → новое место.
    done("") или done(текст ошибки)."""
    from PyQt6.QtCore import QTimer
    eng = win.engine
    path = str(path)
    mine = str(eng.current_path or "") == path
    was, pos = mine and eng.is_playing(), eng.get_position() if mine else 0.0
    if mine:
        eng.stop()
    eng._preload_cache.pop(path, None)
    eng._preload_urls.pop(path, None)
    t0 = time.monotonic()

    def reopen(at):
        if not mine or str((win._current_track() or {}).get("path", "")) != path:
            return
        eng.load(path, autoplay=was, start_sec=at)
        win._set_playing_ui(was)

    def go():
        try:
            os.replace(tmp, path)
        except OSError as e:
            if time.monotonic() - t0 < 4:                  # VLC отпускает файл не мгновенно
                QTimer.singleShot(120, go)
                return
            Path(tmp).unlink(missing_ok=True)
            reopen(pos)
            done(f"файл занят другой программой ({e.__class__.__name__})")
            return
        _changed(win, path)
        reopen(place(pos))
        done("")
    go()


def _changed(win, path):
    """Файл по этому пути теперь другой: длина и волна — заново."""
    n = duration(path)
    for t in win._all_track_dicts(path):
        t["duration"] = n
    try:
        import ya_decor
        ya_decor._PEAKS.pop(path, None)
    except Exception:                                      # noqa: BLE001
        pass
    win._save_library()
    win._save_playlists()
    win._library_changed_refresh()


def _lyrics_set(win, path, entry):

    c = win._lyrics_cache()
    if entry is None:
        c.pop(path, None)
    else:
        c[path] = entry
    import sys
    m = sys.modules[next((k.__module__ for k in type(win).__mro__ if k.__name__ == "MainWindow"), type(win).__module__)]
    m.save_json(m.LYRICS_CACHE_FILE, c)


def _after(win, path):
    if str((win._current_track() or {}).get("path", "")) == path:
        win._load_lyrics()
        dec = getattr(getattr(win, "_ya", None), "decor", None)
        if dec is not None and hasattr(dec, "_request_peaks"):
            dec._request_peaks(win._current_track())


def replace(win, path, a, b, done):
    """Заменить трек куском a…b; прежний — в запас. done(ошибка или "")."""
    path = str(path)
    entry = dict(win._lyrics_cache().get(path) or {}) or None
    tmp = tmp_for(path)

    def work():
        try:
            cut(path, tmp, a, b)
            keep_original(path, entry)
            err = ""
        except Exception as e:                             # noqa: BLE001
            Path(tmp).unlink(missing_ok=True)
            err = str(e) or e.__class__.__name__
        win._ui_bridge.call.emit(lambda: ready(err))

    def ready(err):
        if err:
            done(err)
            return
        _swap(win, path, tmp, lambda pos: min(max(0.0, pos - a), b - a - 0.5) if a <= pos < b else 0.0, swapped)

    def swapped(err):
        if not err:
            lrc = Path(path).with_suffix(".lrc")
            try:
                if lrc.is_file():
                    lrc.write_text(shift_lrc(lrc.read_text("utf-8"), a, b), "utf-8")
            except (OSError, UnicodeError) as e:
                print("[trim] lrc:", e)
            if entry and entry.get("synced"):
                _lyrics_set(win, path, dict(entry, text=shift_lrc(entry.get("text", ""), a, b)))
            _after(win, path)
        done(err)
    threading.Thread(target=work, name="echoes-trim", daemon=True).start()


def restore(win, path, done=None):
    """«Вернуть до обрезки»: прежний файл — на своё место."""
    path = str(path)
    done = done or (lambda err: win._toast(f"Не удалось вернуть: {err}" if err else "Трек снова целый"))
    e = backup_of(path)
    if not e:
        done("прежнего файла нет в запасе")
        return
    tmp = tmp_for(path)

    def work():
        try:
            _copy(_dir() / e["file"], tmp)
            err = ""
        except OSError as x:
            Path(tmp).unlink(missing_ok=True)
            err = str(x)
        win._ui_bridge.call.emit(lambda: done(err) if err else _swap(win, path, tmp, lambda _pos: 0.0, swapped))

    def swapped(err):
        if not err:
            try:
                if e.get("lrc"):
                    _copy(_dir() / e["lrc"], Path(path).with_suffix(".lrc"))
            except OSError as x:
                print("[trim] lrc:", x)
            if e.get("lyrics"):
                _lyrics_set(win, path, e["lyrics"])
            forget_backup(path)
            _after(win, path)
        done(err)
    threading.Thread(target=work, name="echoes-untrim", daemon=True).start()


def save_copy(win, path, a, b, title, done):
    """Кусок a…b — новым треком рядом с исходным и в коллекцию. done(ошибка, новый путь)."""
    path = str(path)
    entry = dict(win._lyrics_cache().get(path) or {}) or None

    def work():
        new, err = "", ""
        try:
            new = copy_name(path)
            cut(path, new, a, b, title)
            lrc = Path(path).with_suffix(".lrc")
            if lrc.is_file():
                Path(new).with_suffix(".lrc").write_text(shift_lrc(lrc.read_text("utf-8"), a, b), "utf-8")
        except Exception as e:                             # noqa: BLE001
            err = str(e) or e.__class__.__name__
        win._ui_bridge.call.emit(lambda: ready(err, new))

    def ready(err, new):
        if not err:
            new = str(Path(new).resolve())
            win._register_track(new)
            src = next(iter(win._all_track_dicts(path)), {})
            for t in win._all_track_dicts(new):            # чего не было в тегах файла, но знает коллекция
                for k in ("artist", "album", "genre", "cover"):
                    if not t.get(k) and src.get(k):
                        t[k] = src[k]
                t["title"] = title or t.get("title")
            if entry and entry.get("text"):
                _lyrics_set(win, new, dict(entry, text=shift_lrc(entry["text"], a, b) if entry.get("synced") else entry["text"]))
            win._save_library()
            win._library_changed_refresh()
        done(err, new)
    threading.Thread(target=work, name="echoes-trim-copy", daemon=True).start()


def actions(win, menu, t):
    """Пункты для меню трека."""
    path = str((t or {}).get("path", ""))
    if path.startswith("stream:"):
        a = menu.addAction("Обрезать… (сначала скачайте трек)")
        a.setEnabled(False)
        return
    if can(path):
        menu.addAction("Обрезать…", lambda: open_for(win, t))
        if backup_of(path):
            menu.addAction("Вернуть до обрезки", lambda: restore(win, path))


def open_for(win, t):
    import inapp
    import trim_ui
    inapp.present(win, trim_ui.TrimDialog(win, t))
