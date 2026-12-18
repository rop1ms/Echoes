# stream_head.py
"""
Мгновенный старт онлайн-треков: начала песен на диске + маленький локальный сервер для VLC.

Ссылку на поток YouTube приходится ждать 1–2 с. Поэтому первые HEAD байт каждого сыгранного или
подготовленного трека (≈12 с музыки) лежат в stream_heads: VLC сразу получает их с диска, а ссылка
и продолжение берутся, пока начало играет.

VLC открывает http://127.0.0.1:<порт>/<секрет>/<ключ трека>. Сервер слушает только этот компьютер и
отдаёт только треки, которые сам же и зарегистрировал, — произвольный адрес через него не открыть.

Склейка начала и продолжения верна, только если это один и тот же файл: сверяются формат, размер и
дата изменения из ссылки (itag, clen, lmt). Не совпало — начало выбрасывается, соединение рвётся, и
плеер переподключается обычным путём (main._resume_stream).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HEAD = 192 * 1024                    # ≈12 с при 129 кбит/с
LIMIT = 128 * 2 ** 20                # ≈680 начал; старые вытесняются
CHUNKS = (64 * 1024, 256 * 1024, 1024 * 1024)   # первый кусок маленький — звук раньше
LINK_WAIT = 20.0
KEEP_PARTS = 6                       # столько последних кусков держать в памяти (до 1 МБ каждый)
_MAGIC = b"EHD1"


def identity(url: str) -> dict | None:
    """Что за файл за ссылкой YouTube; None — не YouTube или размер неизвестен (играть напрямую)."""
    try:
        u = urlparse(url)
        if u.scheme != "https" or not (u.hostname or "").endswith(".googlevideo.com"):
            return None
        q = parse_qs(u.query)
        size = int(q["clen"][0])
        if size <= 0:
            return None
        return {"itag": q["itag"][0], "size": size, "lmt": q["lmt"][0],
                "mime": q.get("mime", ["audio/mp4"])[0]}
    except (KeyError, ValueError, IndexError):
        return None


def same(a: dict | None, b: dict | None) -> bool:
    return bool(a and b) and all(a.get(k) == b.get(k) for k in ("itag", "size", "lmt"))


_PROXY = (0.0, False)


def system_proxy() -> bool:
    """Включён системный прокси — VLC пошёл бы через него и к 127.0.0.1; тогда играем по-старому."""
    global _PROXY
    now = time.monotonic()
    if not _PROXY[0] or now - _PROXY[0] > 5:
        _PROXY = (now, any(k in ("http", "all", "socks") for k in urllib.request.getproxies()))
    return _PROXY[1]


class HeadStore:
    """Начала треков: файл = метка, длина описания, описание (json), байты."""

    def __init__(self, folder: Path, limit: int = LIMIT):
        self.dir, self.limit = Path(folder), limit
        self.lock = threading.Lock()
        self.writing = threading.Lock()                    # плеер и визуализатор дочитывают начало одновременно
        self.sizes = {}                                    # ключ → размер файла, от давних к свежим
        try:
            files = [(p.stat(), p.stem) for p in self.dir.glob("*.head")]
        except OSError:
            files = []
        for st, key in sorted(files, key=lambda x: x[0].st_mtime):
            self.sizes[key] = st.st_size

    @staticmethod
    def key(path: str) -> str:
        return hashlib.sha1(path.encode("utf-8", "replace")).hexdigest()

    def has(self, path: str) -> bool:
        key = self.key(path)
        with self.lock:
            known = key in self.sizes
        if known and not (self.dir / f"{key}.head").exists():   # папку почистили, пока плеер открыт
            with self.lock:
                self.sizes.pop(key, None)
            return False
        return known

    def get(self, path: str):
        """(описание, байты) или None; повреждённый файл удаляется."""
        if not self.has(path):
            return None
        f = self.dir / f"{self.key(path)}.head"
        try:
            raw = f.read_bytes()
            if raw[:4] != _MAGIC:
                raise ValueError("magic")
            n = int.from_bytes(raw[4:8], "big")
            meta, data = json.loads(raw[8:8 + n]), raw[8 + n:]
            if len(data) != meta["head"] or not 0 < len(data) <= meta["size"]:
                raise ValueError("length")
        except (OSError, ValueError, KeyError, TypeError):
            self.drop(path)
            return None
        try:
            os.utime(f)
        except OSError:
            pass
        with self.lock:
            self.sizes[f.stem] = self.sizes.pop(f.stem, len(raw))   # недавно нужен — вытеснять последним
        return meta, data

    def put(self, path: str, ident: dict, data: bytes):
        if len(data) != min(HEAD, ident["size"]):
            return
        with self.writing:
            if not self.has(path):
                self._put(path, ident, data)

    def _put(self, path, ident, data):
        key = self.key(path)
        meta = json.dumps(dict(ident, head=len(data))).encode()
        raw = _MAGIC + len(meta).to_bytes(4, "big") + meta + data
        tmp = self.dir / f"{key}.{threading.get_ident()}.tmp"
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(raw)
            os.replace(tmp, self.dir / f"{key}.head")
        except OSError as e:                               # начало сейчас читает VLC или диск полон
            print("[stream] head:", e)
            tmp.unlink(missing_ok=True)
            return
        with self.lock:
            self.sizes.pop(key, None)
            self.sizes[key] = len(raw)
            old = []
            while sum(self.sizes.values()) > self.limit and len(self.sizes) > 1:
                k = next(iter(self.sizes))
                self.sizes.pop(k)
                old.append(k)
        for k in old:
            self._unlink(k)

    def drop(self, path: str):
        key = self.key(path)
        with self.lock:
            self.sizes.pop(key, None)
        self._unlink(key)

    def _unlink(self, key):
        try:
            (self.dir / f"{key}.head").unlink(missing_ok=True)
        except OSError:
            pass


class Upstream:
    """Куски файла с серверов YouTube через общие открытые соединения."""

    def __init__(self):
        import requests
        from requests.adapters import HTTPAdapter
        self.s = requests.Session()
        self.s.mount("https://", HTTPAdapter(pool_connections=12, pool_maxsize=12))

    def read(self, url: str, a: int, b: int, sink) -> int:
        """Отдать байты a..b включительно в sink по мере прихода. Возвращает код ответа."""
        with self.s.get(url, headers={"Range": f"bytes={a}-{b}"}, timeout=(6, 12), stream=True) as r:
            if r.status_code == 206:
                for piece in r.iter_content(16 * 1024):
                    sink(piece)
            return r.status_code


class Part:
    """Кусок файла, который качается один раз, а читают его сразу несколько соединений (звук и визуализатор)."""

    def __init__(self, size: int):
        self.size, self.buf, self.code, self.done = size, bytearray(), 0, False
        self.cond = threading.Condition()

    def feed(self, piece):
        with self.cond:
            self.buf += piece
            self.cond.notify_all()

    def finish(self, code):
        with self.cond:
            self.code, self.done = code, True
            self.cond.notify_all()

    def ok(self) -> bool:
        return self.done and self.code == 206 and len(self.buf) == self.size

    def pieces(self):
        pos = 0
        while True:
            with self.cond:
                while len(self.buf) <= pos and not self.done:
                    self.cond.wait(30)
                data = bytes(self.buf[pos:self.size])
            if not data:
                return
            pos += len(data)
            yield data


class Local:
    """Локальный сервер. link(path, fresh) -> ссылка на поток (ждёт, если её ещё нет; '' — не вышло)."""

    def __init__(self, store: HeadStore, link, upstream=None):
        self.store, self.link = store, link
        self._up = upstream
        self.lock = threading.Lock()
        self.paths = {}                                    # ключ → путь трека
        self.parts = OrderedDict()                         # (путь, файл, начало, конец) → Part
        self.pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="stream-part")
        self.secret = secrets.token_urlsafe(18)
        self.httpd = None
        self.failed = False

    @property
    def up(self):
        with self.lock:
            if self._up is None:
                self._up = Upstream()
            return self._up

    def url(self, path: str) -> str:
        """Локальный адрес трека ('' — сервер не поднялся)."""
        with self.lock:
            if self.httpd is None and not self.failed:
                try:
                    self._start()
                except OSError as e:
                    self.failed = True
                    print("[stream] local server:", e)
            if self.httpd is None:
                return ""
            key = self.store.key(path)
            self.paths[key] = path
            return f"http://127.0.0.1:{self.httpd.server_address[1]}/{self.secret}/{key}"

    def _start(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a):
                pass

            def do_HEAD(self):
                owner._serve(self, body=False)

            def do_GET(self):
                owner._serve(self)

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, *_a):                   # VLC закрыл соединение — обычное дело
                pass

        self.httpd = Server(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, name="stream-local", daemon=True).start()

    def close(self):
        with self.lock:
            srv, self.httpd = self.httpd, None
            self.failed = True
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def part(self, path, meta, url, a, b) -> Part:
        """Кусок a..b: уже качается или в памяти — тот же самый, иначе начать."""
        key = (path, meta["itag"], meta["lmt"], a, b)
        with self.lock:
            p = self.parts.get(key)
            if p is not None and (not p.done or p.ok()):
                self.parts.move_to_end(key)
                return p
            p = self.parts[key] = Part(b - a + 1)
            for k in [k for k, x in self.parts.items() if x.done][:max(0, len(self.parts) - KEEP_PARTS)]:
                del self.parts[k]

        def run():
            code = 0
            try:
                code = self.up.read(url, a, b, p.feed)
            except Exception as e:                         # noqa: BLE001 — обрыв сети: читатель попробует ещё
                print("[stream] chunk:", type(e).__name__)
            finally:
                p.finish(code)
        self.pool.submit(run)
        return p

    def warm(self, path: str, url: str):
        """Трек включают прямо сейчас: качать первые куски, пока окно и VLC готовятся."""
        meta = identity(url)
        if meta is None or self.store.has(path) or system_proxy():
            return
        a = 0
        for n in CHUNKS[:2]:
            if a < meta["size"]:
                self.part(path, meta, url, a, min(meta["size"], a + n) - 1)
            a += n

    def fetch_head(self, path: str, url: str):
        """Заранее скачать начало (из фонового потока)."""
        ident = identity(url)
        if ident is None or self.store.has(path):
            return
        data = bytearray()
        if self.up.read(url, 0, min(HEAD, ident["size"]) - 1, data.extend) == 206:
            self.store.put(path, ident, bytes(data))

    def _serve(self, h, body=True):
        h.close_connection = True
        parts = h.path.split("/")
        path = self.paths.get(parts[2]) if len(parts) == 3 and secrets.compare_digest(
            parts[1].encode(), self.secret.encode()) else None
        if path is None:
            h.send_error(404)
            return
        got = self.store.get(path)
        meta, head = got if got else (None, b"")
        url = ""
        if meta is None:
            url = self.link(path, False)
            meta = identity(url)
            if meta is None:
                h.send_error(502)
                return
        size = int(meta["size"])
        a, b = 0, size - 1
        rng = h.headers.get("Range")
        if rng:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip())
            if m and m[1]:
                a = int(m[1])
                b = min(b, int(m[2])) if m[2] else b
            elif m and m[2]:
                a = max(0, size - int(m[2]))
            if not m or a > b:
                h.send_response(416)
                h.send_header("Content-Range", f"bytes */{size}")
                h.send_header("Content-Length", "0")
                h.end_headers()
                return
        h.send_response(206 if rng else 200)
        h.send_header("Content-Type", meta.get("mime") or "audio/mp4")
        h.send_header("Accept-Ranges", "bytes")
        h.send_header("Content-Length", str(b - a + 1))
        if rng:
            h.send_header("Content-Range", f"bytes {a}-{b}/{size}")
        h.send_header("Connection", "close")
        h.end_headers()
        if body:
            self._body(h.wfile.write, path, meta, head, url, a, b)

    def _body(self, write, path, meta, head, url, a, b):
        pos = a
        if pos < len(head):
            part = head[pos:b + 1]
            write(part)
            pos += len(part)
        save = bytearray() if a == 0 and not head else None    # начало ещё не сохранено — сохранить по пути
        want = min(HEAD, meta["size"])
        step = bad = 0
        while pos <= b:
            if not url:
                url = self.link(path, False)
            if not same(identity(url), meta):
                if url:                                    # YouTube перекодировал файл — начало уже от другого
                    self.store.drop(path)
                return
            end = min(b, pos + CHUNKS[min(step, len(CHUNKS) - 1)] - 1)
            part = self.part(path, meta, url, pos, end)
            for piece in part.pieces():
                write(piece)
                pos += len(piece)
                if save is not None:
                    save += piece
                    if len(save) >= want:
                        self.store.put(path, meta, bytes(save[:want]))
                        save = None
            if part.ok():
                bad = 0
                step += 1
                continue
            bad += 1
            if bad > 3:
                return
            if part.code in (401, 403, 404, 410):          # ссылка умерла (срок, другая сеть)
                url = self.link(path, True)
            else:
                time.sleep(0.25 * bad)
