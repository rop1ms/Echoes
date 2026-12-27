# stream_core.py
"""
Стриминг: онлайн-треки играют сразу, без скачивания (YouTube Music / SoundCloud).

Трек в очереди — обычный словарь, только путь «потоковый»:

    {"path": "stream:https://music.youtube.com/watch?v=…", "title", "artist", "album", "duration",
     "cover": локальная картинка (качается в кэш), "thumb_url", "url": страница трека, "stream": True,
     "match": 93}                       ← процент совпадения, если трек искали по «исполнитель — название»

Путь без ссылки — «stream:find:исполнитель␟название␟длительность»: трек ищется на YouTube Music,
потом на SoundCloud (online_search.find_best), берётся вариант с совпадением ≥ 72 %.

Ссылку на сам аудиопоток достаёт yt-dlp (1–2 с) — поэтому StreamResolver держит кэш готовых ссылок
(с учётом срока жизни: у YouTube в ссылке есть expire=) и заранее готовит следующие треки очереди —
переключение на них мгновенное. Движок (AudioEngine.url_resolver) переводит «stream:…» в ссылку сам,
весь остальной плеер видит обычный путь трека.

30-секундные превью SoundCloud (Go+) отбрасываются — тогда трек ищется на YouTube Music.

Чтобы онлайн-трек включался почти сразу (раньше 2–5 с: поиск ~2.5 с + yt-dlp ~1.7 с):
  * найденная для «исполнитель — название» страница запоминается на диске навсегда (stream_cache.json),
    готовые ссылки на поток — до срока их жизни: после перезапуска и при повторе поиска уже нет;
  * наведение мыши на онлайн-трек — подсказка (hint): отдельный поток готовит ссылку, пока курсор над
    треком (берётся только последняя подсказка — проводили мышью по ряду — не копим очередь);
  * клик (urgent) — в своём пуле, не ждёт заготовки следующих треков и подсказки;
  * загрузчик yt-dlp не создаётся заново на каждый трек: ссылка приходит вдвое быстрее (2.35 → 1.18 с);
  * обложка качается уже после ссылки и звук не задерживает (on_cover сообщит, когда готова);
  * начала треков YouTube лежат на диске и играют сразу, пока ищется ссылка (stream_head).
"""
from __future__ import annotations

import data_home
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PREFIX = "stream:"
FIND = "stream:find:"
_SEP = "\x1f"
MIN_MATCH = 0.72                     # как в online_search.find_best
CACHE_FILE = data_home.root() / "stream_cache.json"
_SAVE_LOCK = threading.Lock()                          # one writer at a time: saves share the .tmp file


def is_stream(path) -> bool:
    return isinstance(path, str) and path.startswith(PREFIX)


def path_for(url: str) -> str:
    return PREFIX + url


def find_path(artist: str, title: str, duration: float = 0) -> str:
    return FIND + _SEP.join(((artist or "").strip(), (title or "").strip(), str(int(duration or 0))))


def match_percent(score) -> int:
    try:
        return max(0, min(100, int(round(float(score) * 100))))
    except (TypeError, ValueError):
        return 0


def make_track(t: dict, album: str = "") -> dict:
    """Онлайн-трек интерфейса (online_search) → элемент очереди для потокового воспроизведения."""
    url = t.get("url") or ""
    path = path_for(url) if url else find_path(t.get("artist", ""), t.get("title", ""), t.get("duration", 0))
    out = {"path": path, "title": t.get("title", "") or "", "artist": t.get("artist", "") or "",
           "album": t.get("album") or album or "", "genre": "", "duration": int(t.get("duration") or 0),
           "cover": "", "thumb_url": t.get("thumb_url") or t.get("cover_url") or "", "url": url, "stream": True,
           "src": t.get("source") or t.get("src") or ""}
    if t.get("score") is not None:
        out["match"] = match_percent(t["score"])
    try:
        import artist_net
        out["cover"] = artist_net.cached_image(out["thumb_url"])
    except Exception:                                      # noqa: BLE001
        pass
    return out


def _expiry(direct: str) -> float:
    try:
        q = parse_qs(urlparse(direct).query)
        if "expire" in q:
            return float(q["expire"][0])
        m = re.search(r"/expire/(\d+)", direct)
        if m:
            return float(m.group(1))
    except Exception:                                      # noqa: BLE001
        pass
    return time.time() + 20 * 60                           # SoundCloud и прочие — недолго


def _is_preview(direct: str, info: dict) -> bool:
    if "/preview/" in direct or "cf-preview-media" in direct:
        return True
    d = float(info.get("duration") or 0)
    return 0 < d <= 31 and "soundcloud" in (info.get("webpage_url") or info.get("original_url") or "")


KIND_TEXT = {"net": "нет связи с сервисом", "find": "такого трека в сети не нашлось",
             "age": "трек закрыт возрастным ограничением", "gone": "трек удалён или закрыт для нас",
             "busy": "сервис временно не отвечает плееру", "preview": "доступен только отрывок", "other": "сервис не отдал звук"}
TRY_OTHERS = 3                                         # запасных страниц за одно включение
OTHERS_S = 14.0                                        # и не дольше стольких секунд
BAD_S = 6 * 3600                                       # не игравшую страницу не предлагать столько


class StreamError(RuntimeError):
    """Почему онлайн-трек не включился: kind — ключ KIND_TEXT, str() — фраза для человека."""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(KIND_TEXT.get(kind, KIND_TEXT["other"]))
        self.kind, self.detail = kind, detail


def error_kind(e) -> str:
    if isinstance(e, StreamError):
        return e.kind
    s = f"{type(e).__name__} {e}".lower()
    if any(x in s for x in ("getaddrinfo", "timed out", "timeout", "connectionerror", "max retries", "failed to resolve",
                            "connection aborted", "connection reset", "unreachable", "newconnectionerror")):
        return "net"
    if "not a bot" in s or "429" in s or "too many requests" in s:
        return "busy"                                      # отказ не из-за трека: страницу плохой не считаем
    if "confirm your age" in s or "age-restricted" in s or "inappropriate" in s:
        return "age"
    if any(x in s for x in ("unavailable", "private", "removed", "not available", "404", "403", "drm", "copyright",
                            "terminated", "members-only")):
        return "gone"
    return "other"


_LOG_LOCK = threading.Lock()


def journal(**row):
    """~/Echoes/stream_log.jsonl — как включались онлайн-треки: сколько ждали, откуда, почему не вышло.
    Только на этом компьютере; больше 300 КБ — остаётся свежая половина."""
    try:
        f = CACHE_FILE.with_name("stream_log.jsonl")
        with _LOG_LOCK:
            if f.exists() and f.stat().st_size > 300_000:
                rows = f.read_text("utf-8", "replace").splitlines()
                f.write_text("\n".join(rows[len(rows) // 2:]) + "\n", "utf-8")
            with f.open("a", encoding="utf-8") as out:
                out.write(json.dumps(dict(t=time.strftime("%Y-%m-%d %H:%M:%S"), **row), ensure_ascii=False) + "\n")
    except Exception as e:                                 # noqa: BLE001
        print("[stream] log:", e)


class StreamResolver:
    """Ссылки на аудиопотоки: кэш + фоновые потоки + «приготовить заранее»."""

    def __init__(self, ui_call=None):
        self.ui_call = ui_call                             # fn(callable) — выполнить в GUI-потоке
        self.lock = threading.Lock()
        self.cache = {}                                    # путь → {"url", "exp", "page", "match", "duration"}
        self.waiting = {}                                  # путь → [колбэки]
        self.waiting_t = {}                                # путь → когда запрос ушёл (зависший запрос не держит клик)
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="stream-resolve")
        # 4, а не 2: два зависших на плохой сети запроса держали все следующие клики — трек «не включался»
        self.urgent = ThreadPoolExecutor(max_workers=4, thread_name_prefix="stream-play")
        self.errors = {}                                   # путь → (время, текст)
        self.pages = {}                                    # путь «find:…» → найденная страница (без срока)
        self.bad = {}                                      # страница → когда не сыграла (другую версию ищем без неё)
        self._hint = None                                  # последняя подсказка (наведение мыши)
        self._hint_ev = threading.Event()
        self._hint_thread = None
        self._saved = 0.0
        self.on_cover = None                               # fn(путь) — обложка докачалась (GUI-поток)
        self.covers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="stream-cover")
        self.known = {}                                    # путь → словарь трека (для повторного поиска)
        import stream_head
        self.heads = stream_head.HeadStore(CACHE_FILE.with_name("stream_heads"))
        self.local = stream_head.Local(self.heads, self._link)
        self._load()

    # ── кэш на диске ──
    def _load(self):
        try:
            d = json.loads(CACHE_FILE.read_text("utf-8"))
        except Exception:                                  # noqa: BLE001
            return
        now = time.time()
        self.pages = {k: v for k, v in (d.get("pages") or {}).items() if isinstance(v, dict) and v.get("page")}
        self.cache = {k: v for k, v in (d.get("urls") or {}).items()
                      if isinstance(v, dict) and v.get("url") and float(v.get("exp") or 0) - 90 > now}

    def _save(self, force=False):
        now = time.time()
        if not force and now - self._saved < 3.0:
            return
        self._saved = now
        with _SAVE_LOCK:
            with self.lock:
                pages = dict(list(self.pages.items())[-3000:])
                urls = {k: v for k, v in self.cache.items() if float(v.get("exp") or 0) > now}
            try:
                CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                tmp = CACHE_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps({"pages": pages, "urls": urls}, ensure_ascii=False), "utf-8")
                os.replace(tmp, CACHE_FILE)
            except Exception as e:                         # noqa: BLE001
                print("[stream] cache:", e)

    # ── кэш ──
    def cached(self, path: str) -> str | None:
        with self.lock:
            e = self.cache.get(path)
        if e and e["exp"] - 90 > time.time():
            return e["url"]
        return None

    def info(self, path: str) -> dict:
        with self.lock:
            return dict(self.cache.get(path) or {})

    # ── начала треков (stream_head) ──
    def ready(self, path: str) -> bool:
        """Можно включать прямо сейчас: есть ссылка или сохранённое начало."""
        return self.cached(path) is not None or self.has_head(path)

    def has_head(self, path: str) -> bool:
        import stream_head
        return is_stream(path) and self.heads.has(path) and not stream_head.system_proxy()

    def play_url(self, path: str) -> str | None:
        """Адрес для VLC: через локальный сервер (YouTube) или прямая ссылка (всё остальное)."""
        import stream_head
        direct = self.cached(path)
        if not stream_head.system_proxy() and (stream_head.identity(direct) if direct else self.heads.has(path)):
            url = self.local.url(path)
            if url:
                return url
        return direct

    def _link(self, path: str, fresh: bool) -> str:
        """Для локального сервера: ссылка на поток, при нужде дождаться её ('' — не вышло)."""
        import stream_head
        if fresh:
            self.forget(path)
        url = self.cached(path)
        if url:
            return url
        with self.lock:
            track = dict(self.known.get(path) or {"path": path, "url": "" if path.startswith(FIND) else path[len(PREFIX):]})
        ev = threading.Event()
        self.resolve(track, lambda _ok, _d: ev.set(), urgent=True, direct_cb=True)
        ev.wait(stream_head.LINK_WAIT)
        return self.cached(path) or ""

    # ── разрешение ──
    def resolve(self, track: dict, cb=None, urgent=False, direct_cb=False):
        """Достать ссылку в фоне. cb(ok: bool, info_or_error) — в GUI-потоке (если задан ui_call).
        urgent — трек включают прямо сейчас: свой пул, без очереди за заготовками.
        direct_cb — звать cb в том же фоновом потоке (его ждёт локальный сервер, а не интерфейс)."""
        path = str(track.get("path", ""))
        if cb and direct_cb:
            cb.direct = True
        with self.lock:
            self.known.pop(path, None)
            self.known[path] = dict(track)
            if len(self.known) > 600:
                self.known.pop(next(iter(self.known)))
        if self.cached(path):
            if cb:
                self._call(cb, True, self.info(path))
            return
        with self.lock:
            if path in self.waiting:
                if cb:
                    self.waiting[path].append(cb)
                if not (urgent and time.time() - self.waiting_t.get(path, 0) > 8):
                    return
                # трек включают, а прошлый запрос висит дольше 8 с (сеть, заготовка в очереди) — ещё один,
                # срочный; колбэки заберёт тот, что ответит первым
            else:
                self.waiting[path] = [cb] if cb else []
            self.waiting_t[path] = time.time()
        (self.urgent if urgent else self.pool).submit(self._work, dict(track), not urgent)

    def forget(self, path: str):
        """Ссылка оказалась мёртвой (VLC не открыл поток / поток оборвался) — при следующем включении взять новую."""
        with self.lock:
            self.cache.pop(str(path), None)

    def hint(self, track: dict):
        """Курсор над онлайн-треком: приготовить ссылку заранее — вдруг нажмут. Берётся только последняя
        подсказка; уже готовые, ищущиеся и недавно не найденные пропускаются."""
        path = str(track.get("path", ""))
        if not is_stream(path) or self.cached(path):
            return
        with self.lock:
            if path in self.waiting:
                return
            bad = self.errors.get(path)
            if bad and time.time() - bad[0] < 120:
                return
            self._hint = dict(track)
            if self._hint_thread is None:
                self._hint_thread = threading.Thread(target=self._hint_loop, daemon=True, name="stream-hint")
                self._hint_thread.start()
        self._hint_ev.set()

    def warm_pages(self, tracks, limit=24):
        """В простое: для треков «исполнитель — название» заранее найти страницу (только поиск, без yt-dlp) —
        первый клик по ним потом ~1.5 с вместо ~4–5. По одному, с паузами; в режиме геймера ждёт."""
        todo = []
        with self.lock:
            for t in tracks[:limit]:
                path = str(t.get("path", ""))
                if path.startswith(FIND) and path not in self.pages and path not in self.waiting:
                    todo.append(path)
        if not todo:
            return

        def run():
            import bgproc
            for path in todo:
                bgproc.idle_wait()
                with self.lock:
                    if path in self.pages:
                        continue
                a, t, d = (path[len(FIND):].split(_SEP) + ["", "", "0"])[:3]
                try:
                    found = self._find(a, t, float(d or 0))
                except Exception:                          # noqa: BLE001
                    time.sleep(1.5)
                    continue
                with self.lock:
                    self.pages.setdefault(path, {"page": found["url"], "match": match_percent(found.get("score")),
                                                 "found": {k: found.get(k) for k in ("title", "artist", "album",
                                                                                     "thumb_url", "duration", "source")}})
                time.sleep(1.5)
            self._save(force=True)
        threading.Thread(target=run, daemon=True, name="stream-warm").start()

    def _hint_loop(self):
        while True:
            self._hint_ev.wait()
            time.sleep(0.18)                               # курсор задержался, а не пролетел
            with self.lock:
                track, self._hint = self._hint, None
                self._hint_ev.clear()
                if track is None:
                    continue
                path = str(track.get("path", ""))
                if path in self.waiting or (self.cache.get(path) or {}).get("exp", 0) - 90 > time.time():
                    continue
                self.waiting[path] = []
                self.waiting_t[path] = time.time()
            self._work(track)

    def prefetch(self, track: dict):
        if is_stream(track.get("path")) and not self.cached(str(track.get("path"))):
            with self.lock:
                bad = self.errors.get(str(track.get("path")))
            if bad and time.time() - bad[0] < 120:
                return                                     # недавно не нашлось — не долбим сеть
            self.resolve(track)

    def prefetch_head(self, path: str):
        """Ссылка уже есть (запомнена с прошлого раза) — докачать и начало трека."""
        url = self.cached(path)
        if url and not self.heads.has(path):
            def run():
                try:
                    self.local.fetch_head(path, url)
                except Exception as e:                     # noqa: BLE001
                    print("[stream] head:", type(e).__name__)
            self.pool.submit(run)

    def warm_import(self):
        """В простое после запуска: загрузить yt-dlp (0.9 с), чтобы этого не ждал первый клик."""
        def run():
            import bgproc
            bgproc.idle_wait()
            try:
                import yt_dlp                              # noqa: F401
            except Exception as e:                         # noqa: BLE001
                print("[stream] yt-dlp:", e)
        threading.Thread(target=run, daemon=True, name="stream-warm-import").start()

    def _call(self, cb, ok, data):
        if self.ui_call is not None and not getattr(cb, "direct", False):
            self.ui_call(lambda: cb(ok, data))
        else:
            cb(ok, data)

    def _work(self, track, head=True):
        path = str(track.get("path", ""))
        t0 = time.monotonic()
        try:
            res = self._resolve_now(track)
            ok = True
        except Exception as e:                             # noqa: BLE001
            kind = error_kind(e)
            res, ok = KIND_TEXT.get(kind, str(e)), False
            with self.lock:
                self.errors[path] = (time.time(), res)
            print("[stream]", path[:90], "→", kind, str(getattr(e, "detail", "") or e)[:200])
            journal(ok=False, now=not head, s=round(time.monotonic() - t0, 1), kind=kind, track=self._name(track))
        else:
            journal(ok=True, now=not head, s=round(time.monotonic() - t0, 1), alt=res.get("alt", 0),
                    src="sc" if "soundcloud.com" in res.get("page", "") else "yt", match=res.get("match"),
                    track=self._name(track))
        with self.lock:
            if ok:
                self.cache[path] = res
                self.errors.pop(path, None)
                if len(self.cache) > 300:
                    for k in list(self.cache)[:60]:
                        self.cache.pop(k, None)
            cbs = self.waiting.pop(path, [])
            self.waiting_t.pop(path, None)
        if ok and not head:
            try:
                self.local.warm(path, res["url"])
            except Exception as e:                         # noqa: BLE001
                print("[stream] warm:", type(e).__name__)
        for cb in cbs:
            if cb:
                self._call(cb, ok, dict(res) if ok else res)
        if ok:
            self._save()
            if res.get("thumb") and not res.get("cover"):
                try:
                    self.covers.submit(self._fetch_cover, path, res["thumb"])
                except RuntimeError:                       # плеер закрывается
                    pass
            if head:                                       # заготовка: ещё и начало трека
                try:
                    self.local.fetch_head(path, res["url"])
                except Exception as e:                     # noqa: BLE001
                    print("[stream] head:", type(e).__name__)

    def _fetch_cover(self, path, thumb):
        try:
            import artist_net
            cover = artist_net.image(thumb)
        except Exception:                                  # noqa: BLE001
            return
        if not cover:
            return
        with self.lock:
            if path in self.cache:
                self.cache[path]["cover"] = cover
        if self.on_cover is not None:
            self._call(lambda _ok, _d: self.on_cover(path), True, None)

    def _resolve_now(self, track) -> dict:
        path = str(track.get("path", ""))
        page, match, found, user, alt = track.get("url") or "", track.get("match"), None, False, 0
        a, t, d = self._want(track)
        with self.lock:
            hit = self.pages.get(path)
        if hit and (path.startswith(FIND) or not page or hit.get("swap")):   # страница уже известна — без поиска
            page, match, found, user = hit["page"], hit.get("match"), hit.get("found"), bool(hit.get("user"))
        elif path.startswith(FIND):
            page = ""
        direct, info, err, tried = None, {}, None, set()
        try:
            if page and not user and self._is_bad(page):
                raise StreamError("gone", "страница недавно не сыграла")
            if not page:
                found = self._find(a, t, d)
                page, match = found["url"], match_percent(found.get("score"))
            tried.add(page)
            direct, info = self._direct(page)
            if direct is None:
                raise StreamError("preview")
        except Exception as e:                             # noqa: BLE001
            if error_kind(e) == "net":                     # связи нет — другие страницы не помогут
                raise
            err = e
            if error_kind(e) not in ("busy", "other") and not self._is_bad(page):
                self._mark_bad(page)
        if err is not None and hit and page == hit["page"] and not user:   # запомненная страница пропала — найти заново
            try:
                again = self._find(a, t, d)
                if again["url"] not in tried and not self._is_bad(again["url"]):
                    tried.add(again["url"])
                    direct, info = self._direct(again["url"])
                    if direct:
                        found, err, page, match = again, None, again["url"], match_percent(again.get("score"))
            except Exception as e:                         # noqa: BLE001
                if error_kind(e) == "net":
                    raise
        if err is not None:                                # не нашёлся, удалён, 18+, отрывок — берём другую страницу
            direct, info, found, alt = self._other(a, t, d, tried, err)
            page, match = found["url"], match_percent(found.get("score"))
        if found or path.startswith(FIND):
            keep = {"page": page, "match": match,
                    "found": {k: (found or {}).get(k) for k in ("title", "artist", "album", "thumb_url", "duration",
                                                                "source")}}
            if alt or (hit or {}).get("swap"):
                keep["swap"] = 1                           # вместо страницы из самого трека
            if user and not alt:
                keep["user"] = 1
            with self.lock:
                self.pages[path] = keep
            if alt:
                self.heads.drop(path)                      # сохранённое начало — от прежней записи
        out = {"alt": alt, "url": direct, "exp": _expiry(direct), "page": page, "match": match,
               "duration": float(info.get("duration") or 0),
               "codec": str(info.get("acodec") or "")}
        if found:
            out["found"] = {k: found.get(k) for k in ("title", "artist", "album", "thumb_url", "duration", "source")}
            if not out["found"].get("thumb_url"):
                out["found"].pop("thumb_url", None)
        # обложка — в локальный кэш (её видят пластинка, обложечные темы, Discord-иконка не нужна)
        thumb = track.get("thumb_url") or (found or {}).get("thumb_url") or info.get("thumbnail") or ""
        if thumb:
            try:
                import artist_net
                out["thumb"] = thumb                       # нет в кэше — докачается после ссылки
                out["cover"] = artist_net.cached_image(thumb)
            except Exception:                              # noqa: BLE001
                pass
        return out

    # ── запасные страницы ──
    @staticmethod
    def _want(track) -> tuple:
        """(исполнитель, название, длина) — что ищем."""
        path = str(track.get("path", ""))
        a, t, d = (path[len(FIND):].split(_SEP) + ["", "", "0"])[:3] if path.startswith(FIND) else \
            (track.get("artist", ""), track.get("title", ""), track.get("duration", 0))
        try:
            d = float(d or 0)
        except (TypeError, ValueError):
            d = 0.0
        return a or "", t or "", d

    def _name(self, track) -> str:
        a, t, _d = self._want(track)
        return f"{a} — {t}"[:120]

    def _is_bad(self, page) -> bool:
        with self.lock:
            return time.time() - self.bad.get(page, 0) < BAD_S

    def _mark_bad(self, page):
        if page:
            with self.lock:
                self.bad[page] = time.time()
                while len(self.bad) > 400:
                    self.bad.pop(next(iter(self.bad)))

    def _other(self, artist, title, dur, tried, err):
        """Та же песня с другой страницы: (ссылка, сведения, найденное, какая по счёту). Не вышло — исходная ошибка."""
        if not title.strip():
            raise err
        import online_search
        end, n = time.monotonic() + OTHERS_S, 0
        for allow_sc in ((None,) if error_kind(err) == "busy" else (True, None)):                      # сначала YouTube (SoundCloud — если там пусто), потом SoundCloud
            try:
                if allow_sc:
                    cands = online_search.find_candidates(title, artist, dur, limit=6)
                else:
                    best = online_search.find_best(title, artist, dur, prefer=("sc",))
                    cands = [best] if best else []
            except Exception as e:                         # noqa: BLE001
                print("[stream] other:", type(e).__name__)
                cands = []
            for c in cands:
                url = c.get("url") or ""
                if not url or url in tried or self._is_bad(url) or float(c.get("score") or 0) < MIN_MATCH:
                    continue
                if n >= TRY_OTHERS or time.monotonic() > end:
                    raise err
                tried.add(url)
                n += 1
                try:
                    direct, info = self._direct(url)
                except Exception as e:                     # noqa: BLE001
                    if error_kind(e) == "net":
                        raise
                    direct = None
                    if error_kind(e) in ("busy", "other"):
                        continue
                if direct:
                    return direct, info, c, n
                self._mark_bad(url)
        raise err

    def page_failed(self, path: str):
        """Свежая ссылка с этой страницы не играет — в следующий раз взять другую страницу."""
        path = str(path)
        with self.lock:
            page = (self.cache.get(path) or {}).get("page") or (self.pages.get(path) or {}).get("page") or \
                (path[len(PREFIX):] if not path.startswith(FIND) else "")
            hit = self.pages.get(path)
            if hit:
                hit.pop("user", None)
        self._mark_bad(page)
        self.heads.drop(path)
        self.forget(path)
        journal(ok=False, now=True, kind="play", page=page)

    def choose(self, path: str, cand: dict | None):
        """Человек сам выбрал запись для этого трека (None — снова выбирать автоматически)."""
        path = str(path)
        with self.lock:
            if cand is None:
                self.pages.pop(path, None)
            else:
                self.pages[path] = {"page": cand["url"], "match": match_percent(cand.get("score")), "swap": 1, "user": 1,
                                    "found": {k: cand.get(k) for k in ("title", "artist", "album", "thumb_url",
                                                                       "duration", "source")}}
                self.bad.pop(cand["url"], None)
            self.errors.pop(path, None)
        self.heads.drop(path)
        self.forget(path)
        self._save(force=True)

    def chosen(self, path: str) -> dict:
        with self.lock:
            return dict(self.pages.get(str(path)) or {})

    @staticmethod
    def _find(artist, title, duration, prefer=("ytm", "sc")) -> dict:
        import online_search
        best = online_search.find_best(title, artist, duration, prefer=prefer)
        if not best or float(best.get("score") or 0) < MIN_MATCH:
            raise StreamError("find", f"{artist} — {title}")
        return best

    @staticmethod
    def _direct(page):
        import yt_dlp
        opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True,
                "format": "bestaudio[ext=m4a]/bestaudio[acodec=opus]/bestaudio/best", "socket_timeout": 10}
        try:
            ydl = _YDL.pop()                               # свободный загрузчик с открытыми соединениями
        except IndexError:
            ydl = yt_dlp.YoutubeDL(opts)
        try:
            info = ydl.extract_info(page, download=False)
        except Exception:
            ydl.close()                                    # после ошибки — не переиспользовать
            raise
        _YDL.append(ydl)
        if info and info.get("entries"):
            info = next((e for e in info["entries"] if e), None) or {}
        direct = (info or {}).get("url")
        if not direct or _is_preview(direct, info or {}):
            return None, info or {}
        return direct, info


_YDL: list = []                                        # свободные YoutubeDL; одним пользуется один поток
_RESOLVER: StreamResolver | None = None


def resolver(ui_call=None) -> StreamResolver:
    global _RESOLVER
    if _RESOLVER is None:
        _RESOLVER = StreamResolver(ui_call)
    elif ui_call is not None and _RESOLVER.ui_call is None:
        _RESOLVER.ui_call = ui_call
    return _RESOLVER
