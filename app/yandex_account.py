# yandex_account.py
"""
Вход в Яндекс Музыку: свои лайки и закрытые плейлисты.

Вход идёт на настоящей странице Яндекса в отдельном окошке (ya_login/EchoesYandexLogin.exe, движок Edge, режим
InPrivate). Пароль ECHOES не видит: Яндекс после согласия сам отдаёт ключ доступа. Ключ хранится зашифрованным
средствами Windows (DPAPI — открыть может только этот пользователь на этом компьютере) и уходит только на
api.music.yandex.net. В плейлисты, синхронизацию с телефоном и резервную копию он не попадает.

Только чтение списков. Сам звук Яндекса ECHOES не берёт: файлы трека (в том числе FLAC) их сервер отдаёт лишь
на запрос, подписанный секретным ключом их собственной программы. Треки играют как обычные онлайн-треки.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs

import data_home

FILE = data_home.root() / "yandex_account.bin"
API = "https://api.music.yandex.net"
AUTH = "https://oauth.yandex.ru/authorize?response_type=token&client_id=23cabbbdc6cd418abb4b39c32c41195d&force_confirm=yes"
MANAGE = "https://id.yandex.ru/personal/data-access"
SCHEME = "yandex-me:"                                          # «ссылка» своего плейлиста: yandex-me:liked, yandex-me:1003
BATCH = 250
_lock = threading.RLock()
_mem = {"read": False, "d": None}


class LoginNeeded(RuntimeError):
    def __init__(self):
        super().__init__("Вход в Яндекс Музыку устарел — войдите ещё раз в Настройках → Медиатека")


# ── хранение ─────────────────────────────────────────────────────────────── #

class _Blob(ctypes.Structure):
    _fields_ = [("n", ctypes.c_uint32), ("p", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt, kernel = ctypes.windll.crypt32, ctypes.windll.kernel32
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    buf = ctypes.create_string_buffer(data, len(data))
    src, out = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), _Blob()
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):      # 1 — без окон
        raise OSError("DPAPI")
    try:
        return ctypes.string_at(out.p, out.n)
    finally:
        kernel.LocalFree(out.p)


def _load():
    with _lock:
        if not _mem["read"]:
            _mem["read"] = True
            try:
                _mem["d"] = json.loads(_dpapi(FILE.read_bytes(), False)) if FILE.exists() else None
            except Exception as e:                             # noqa: BLE001
                print("[yandex] ключ не прочитался:", type(e).__name__)
                _mem["d"] = None
        return _mem["d"]


def _save(d):
    with _lock:
        _mem.update(read=True, d=d)
        if d is None:
            FILE.unlink(missing_ok=True)
            return
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_bytes(_dpapi(json.dumps(d).encode(), True))
        os.replace(tmp, FILE)


def info() -> dict | None:
    """{"name", "login", "plus", "stale"} — без ключа; None — не вошли."""
    d = _load()
    if not d:
        return None
    return {"name": d.get("name") or d.get("login") or "аккаунт", "login": d.get("login", ""),
            "plus": bool(d.get("plus")), "stale": bool(d.get("stale")) or 0 < d.get("until", 0) < time.time()}


def logout():
    _save(None)


# ── запросы ──────────────────────────────────────────────────────────────── #

def _call(path: str, token: str = "", post: dict | None = None):
    import requests
    tok = token or (_load() or {}).get("token")
    if not tok:
        raise LoginNeeded()
    try:
        r = requests.request("POST" if post else "GET", API + path, data=post, timeout=(8, 25), allow_redirects=False,
                             headers={"Authorization": "OAuth " + tok, "Accept-Language": "ru"})
    except requests.RequestException as e:
        raise RuntimeError("Яндекс Музыка не ответила — проверьте интернет") from e
    if r.status_code == 401:
        with _lock:
            d = _load()
            if d and d.get("token") == tok and not d.get("stale"):
                _save(dict(d, stale=True))
        raise LoginNeeded()
    if r.status_code != 200:
        raise RuntimeError(f"Яндекс Музыка ответила ошибкой {r.status_code}")
    try:
        return r.json().get("result")
    except ValueError as e:
        raise RuntimeError("Яндекс Музыка ответила непонятно") from e


def _adopt(fragment: str) -> dict:
    """Строка «access_token=…&expires_in=…» от окошка входа → проверенный и сохранённый аккаунт."""
    q = parse_qs(fragment.strip().lstrip("#"))
    tok = (q.get("access_token") or [""])[0]
    if not re.fullmatch(r"[\w.\-]{10,400}", tok):
        raise RuntimeError("Яндекс не отдал ключ доступа")
    st = _call("/account/status", tok) or {}
    acc = st.get("account") or {}
    if not acc.get("uid"):
        raise RuntimeError("Яндекс не сообщил, чей это аккаунт")
    try:
        life = int((q.get("expires_in") or ["0"])[0])
    except ValueError:
        life = 0
    _save({"token": tok, "until": int(time.time()) + life if life > 0 else 0, "uid": str(int(acc["uid"])),
           "login": str(acc.get("login") or ""), "name": str(acc.get("displayName") or acc.get("login") or ""),
           "plus": bool((st.get("plus") or {}).get("hasPlus"))})
    return info()


# ── списки ───────────────────────────────────────────────────────────────── #

def _uid() -> str:
    d = _load()
    if not d or d.get("stale"):
        raise LoginNeeded()
    return d["uid"]


def playlists() -> list:
    """Лайки и все свои плейлисты, закрытые тоже: [{"title", "count", "url", "provider"}]."""
    uid = _uid()
    n = len(_liked_ids(uid))
    out = [{"title": "Мне нравится", "count": n, "url": SCHEME + "liked", "provider": "yandex_me"}] if n else []
    for r in _call(f"/users/{uid}/playlists/list") or []:
        if isinstance(r, dict) and r.get("kind") is not None and int(r["kind"]) != 3:       # 3 — те же лайки
            out.append({"title": str(r.get("title") or "Без названия")[:80], "count": int(r.get("trackCount") or 0),
                        "url": SCHEME + str(int(r["kind"])), "provider": "yandex_me"})
    return out


def _full_id(t: dict) -> str:
    return f"{t['id']}:{t['albumId']}" if t.get("albumId") else str(t["id"])


def _liked_ids(uid) -> list:
    lib = (_call(f"/users/{uid}/likes/tracks") or {}).get("library") or {}
    return [_full_id(t) for t in lib.get("tracks") or [] if isinstance(t, dict) and t.get("id")]


def _tracks(ids: list) -> list:
    out = []
    for i in range(0, len(ids), BATCH):
        out += _call("/tracks", post={"track-ids": ",".join(ids[i:i + BATCH]), "with-positions": "false"}) or []
    return out


def fetch(url: str):
    """(название, треки, список полный?) своего плейлиста по yandex-me:…"""
    import service_playlist_import as S
    uid, kind = _uid(), url[len(SCHEME):]
    if kind == "liked":
        name, ids = "Мне нравится", _liked_ids(uid)
        rows, want = _tracks(ids), len(ids)
    elif kind.isdigit():
        pl = _call(f"/users/{uid}/playlists/{kind}?rich-tracks=true") or {}
        name, short = str(pl.get("title") or "Яндекс Музыка"), [t for t in pl.get("tracks") or [] if isinstance(t, dict)]
        rows = [t["track"] for t in short if isinstance(t.get("track"), dict)]
        if len(rows) < len(short):                             # большой плейлист отдаёт только номера треков
            rows = _tracks([_full_id(t) for t in short if t.get("id")])
        want = max(len(short), int(pl.get("trackCount") or 0))
    else:
        raise ValueError("Неизвестный плейлист")
    tracks = [x for x in (S.track(r, "yandex") for r in rows) if x]
    return name, tracks, len(tracks) >= want


# ── окошко входа ─────────────────────────────────────────────────────────── #

_proc = {"p": None}


def _sweep():
    """Остатки прошлых окошек (движок ещё держал файлы, или ECHOES закрыли раньше)."""
    for d in Path(tempfile.gettempdir()).glob("echoes_ya_*"):
        shutil.rmtree(d, ignore_errors=True)


def login(on_done, rect=None):
    """Открыть окошко входа. on_done(info | None, ошибка) — из фонового потока; None и "" — окно просто закрыли."""
    exe = Path(__file__).resolve().parent / "ya_login" / "EchoesYandexLogin.exe"
    if _proc["p"] is not None and _proc["p"].poll() is None:
        return False
    if not sys.platform.startswith("win") or not exe.exists():
        on_done(None, "Нет окошка входа: переустановите ECHOES")
        return False
    _sweep()
    tmp = tempfile.mkdtemp(prefix="echoes_ya_")
    args = [str(exe), AUTH, tmp, "Вход в Яндекс Музыку — ECHOES"] + ([str(int(x)) for x in rect] if rect else [])
    try:
        p = _proc["p"] = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    except OSError as e:
        shutil.rmtree(tmp, ignore_errors=True)
        on_done(None, f"Окошко входа не запустилось: {e.strerror}")
        return False

    def work():
        out, err = p.communicate()
        try:
            if p.returncode == 0 and out.strip():
                on_done(_adopt(out.decode("utf-8", "replace")), "")
            elif p.returncode == 2:
                on_done(None, "Яндекс не дал доступ: согласие не подтверждено")
            elif p.returncode == 3:
                print("[yandex] окно входа:", err.decode("utf-8", "replace")[:300])
                on_done(None, "Не открылся движок Microsoft Edge WebView2 — обновите Microsoft Edge")
            else:
                on_done(None, "")
        except Exception as e:                                 # noqa: BLE001
            on_done(None, str(e))
        finally:
            for _ in range(20):                                # движок ещё секунду держит свои файлы
                shutil.rmtree(tmp, ignore_errors=True)
                if not os.path.exists(tmp):
                    break
                time.sleep(0.5)
    threading.Thread(target=work, daemon=True, name="yandex-login").start()
    return True


def cancel_login():
    p = _proc["p"]
    if p is not None and p.poll() is None:                     # попросить закрыться: движок уберёт за собой сам
        subprocess.run(["taskkill", "/PID", str(p.pid)], capture_output=True, creationflags=0x08000000)
