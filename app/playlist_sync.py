# playlist_sync.py
"""
Плейлисты с площадок, которые живут дальше: импорт без скачивания (треки играют онлайн), «Обновить плейлист»
(новые треки из Яндекс Музыки, Spotify, VK… дописываются в плейлист ECHOES) и список открытых плейлистов
по ссылке на профиль Яндекс Музыки.

В плейлисте хранится, откуда он: pl["import_src"] = {"provider", "url", "seen": [ключи треков площадки],
"updated": время, "auto": обновлять раз в день}. По «seen» обновление отличает новый трек площадки от того,
который пользователь сам убрал у себя: убранный не возвращается. Треки, которые исчезли на площадке, сами
не удаляются — при обновлении вручную об этом спрашивают.
Открытые плейлисты — без входа; свои закрытые и лайки Яндекс Музыки — через yandex_account.
"""
from __future__ import annotations

import json
import re
import threading
import time
from urllib.parse import quote, urlsplit

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtWidgets import QInputDialog, QMessageBox

DAY = 24 * 3600


# ── треки: ключ, сопоставление с коллекцией ─────────────────────────────── #

def key(t: dict) -> str:
    """«первый исполнитель|название» без регистра, знаков и приписок (feat.)."""
    def n(s):
        s = str(s or "").lower().replace("ё", "е")
        s = re.sub(r"[(\[]\s*(?:feat|ft|prod|при уч)[^)\]]*[)\]]", " ", s)
        return " ".join(re.sub(r"[^\w]+", " ", s).split())
    artist = re.split(r",|;| feat\.? | ft\.? | & | x ", str(t.get("artist") or ""), maxsplit=1, flags=re.I)[0]
    return n(artist) + "|" + n(t.get("title"))


def library_index(win) -> dict:
    out = {}
    for t in win.library:
        d = float(t.get("duration") or 0)
        if 0 < d < 45:                                         # 30-секундные превью — не замена треку
            continue
        out.setdefault(key(t), t)
    return out


def to_item(t: dict, index: dict) -> dict:
    """Трек площадки → трек плейлиста: свой файл, если он есть, иначе онлайн-трек (файл не качается)."""
    mine = index.get(key(t))
    if mine is not None and (not t.get("duration") or not mine.get("duration")
                             or abs(float(mine["duration"]) - float(t["duration"])) < 20):
        return dict(mine)
    import stream_core
    src = dict(t)
    src["thumb_url"] = t.get("cover") or t.get("thumb_url") or ""
    return stream_core.make_track(src)


# ── площадки ────────────────────────────────────────────────────────────── #

def fetch(win, provider: str, url: str):
    """(название, треки, список полный?) — в фоновом потоке."""
    import platform_import
    if provider == "yandex_me":                                # свой плейлист или лайки — по входу в аккаунт
        import yandex_account
        return yandex_account.fetch(url)
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    if provider in ("", "auto"):
        provider = platform_import.detect(url)
    if provider == "spotify":
        import online_search
        s = win.settings
        name, data = online_search.spotify_tracks(url, s.get("spotify_client_id", ""), s.get("spotify_client_secret", ""))
        return name, list(data), len(data) != 100              # ровно 100 — Spotify мог отдать не всё
    if provider in ("yandex", "vk"):
        import service_playlist_import
        name, data = service_playlist_import.fetch(provider, url, "ru")
    else:
        name, data = platform_import.fetch(provider, url)
    if isinstance(data, dict):
        return name, list(data.get("tracks") or []), not data.get("warning")
    return name, list(data), True


_PROFILE = re.compile(r"^/users/([^/]+)(?:/playlists)?/?$")


def yandex_profile(url: str) -> str:
    """Логин из ссылки на профиль Яндекс Музыки (…/users/ЛОГИН или …/users/ЛОГИН/playlists), иначе ''."""
    p = urlsplit(url if "://" in url else "https://" + url)
    if not (p.hostname or "").lower().startswith("music.yandex."):
        return ""
    m = _PROFILE.match(p.path)
    return m.group(1) if m else ""


def yandex_playlists(login: str) -> list:
    """Открытые плейлисты профиля: [{"title", "count", "url"}]. «Мне нравится» — первым, если открыт."""
    import requests
    import service_playlist_import as S
    from urllib.parse import unquote
    login = quote(unquote(login), safe="@.-_")
    last = None
    with requests.Session() as s:
        for host in ("api.music.yandex.ru", "api.music.yandex.net"):
            try:
                raw, _ = S.read(s, f"https://{host}/users/{login}/playlists/list", "yandex")
                rows = json.loads(raw).get("result") or []
                break
            except (requests.RequestException, ValueError) as e:
                last = e
        else:
            raise RuntimeError("Яндекс Музыка не отдала список плейлистов: профиль закрыт или его нет") from last
    out = [{"title": S.text(r.get("title"), 80), "count": int(r.get("trackCount") or 0),
            "url": f"https://music.yandex.ru/users/{login}/playlists/{int(r['kind'])}"}
           for r in rows if isinstance(r, dict) and r.get("kind") is not None and r.get("available", True)]
    liked = f"https://music.yandex.ru/users/{login}/playlists/3"
    if not any(p["url"] == liked for p in out):
        out.insert(0, {"title": "Мне нравится", "count": 0, "url": liked})
    return out


# ── слияние ─────────────────────────────────────────────────────────────── #

def merge(pl: dict, remote: list, index: dict, at_end: bool = False) -> list:
    """Дописать в pl новые треки площадки на их места (at_end — в конец: плейлист сейчас играет, номера
    треков очереди сдвигать нельзя). Возвращает добавленные."""
    src = pl.setdefault("import_src", {})
    seen = set(src.get("seen") or [])
    tracks = pl.setdefault("tracks", [])
    have = {key(t) for t in tracks}
    added, prev = [], None
    for t in remote:
        k = key(t)
        if k not in have and k not in seen:
            item = to_item(t, index)
            at = 0
            if prev is not None:                               # после соседа сверху, как на площадке
                at = next((i + 1 for i, x in enumerate(tracks) if key(x) == prev), len(tracks))
            tracks.insert(len(tracks) if at_end else at, item)
            have.add(k)
            added.append(item)
        if k in have:
            prev = k
    src["seen"] = sorted(seen | {key(t) for t in remote})
    src["updated"] = int(time.time())
    return added


def gone(pl: dict, remote: list, before: set) -> list:
    """Треки плейлиста, которые на площадке были, а теперь убраны."""
    now = {key(t) for t in remote}
    return [t for t in pl.get("tracks", []) if key(t) in before and key(t) not in now]


# ── работа с окном ──────────────────────────────────────────────────────── #

class Sync(QObject):
    _got = pyqtSignal(str, object, object)                     # плейлист, (название, треки, полный?) | None, обратный вызов
    _covers = pyqtSignal(object)
    progress = pyqtSignal(str)

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.busy: set = set()
        self._cover_busy = False
        self._got.connect(self._on_got)
        self._covers.connect(self._on_covers)
        self.timer = QTimer(self)                              # раз в час: чей суточный срок подошёл
        self.timer.setInterval(3600 * 1000)
        self.timer.timeout.connect(self.auto)
        self.timer.start()
        QTimer.singleShot(4 * 60 * 1000, self.auto)

    # ── создать плейлист из треков площадки ── #
    def create(self, name: str, tracks: list, provider: str, url: str, auto: bool = True) -> list:
        """Плейлист из треков площадки; уже есть с этим именем — дополнить. Возвращает добавленные."""
        w = self.win
        pl = w.playlists.setdefault(name, {"tracks": [], "desc": "", "cover": ""})
        if url:
            pl["import_src"] = {"provider": provider, "url": url, "auto": bool(auto), "seen": []}
        added = merge(pl, tracks, library_index(w), w.queue_context == name)
        if not url:
            pl.pop("import_src", None)
        self._saved(name, added)
        return added

    def link(self, name: str, provider: str, url: str, tracks: list, auto: bool = True):
        """Плейлист скачивается обычным импортом — запомнить, откуда он."""
        pl = self.win.playlists.setdefault(name, {"tracks": [], "desc": "", "cover": ""})
        pl["import_src"] = {"provider": provider, "url": url, "auto": bool(auto),
                            "seen": sorted({key(t) for t in tracks}), "updated": int(time.time())}
        self.win._ya_save_playlists()

    def _saved(self, name, added):
        w = self.win
        w._ya_save_playlists()
        if added:
            w._refresh_playlists()
            w._notify_tracks_changed()
            w._collab_changed(name)
        sh = getattr(w, "_ya", None)
        if sh is not None:
            sh.refresh_sidebar()
            sh._dirty.add("collection")
            if sh._cur_page == "playlist" and sh._pl_kind == "playlist" and sh._pl_name == name:
                y = sh._page_scroll()
                y = y.value() if y is not None else 0
                sh.open_playlist(name, keep_history=True)
                sh._scroll_to(y)
        self.load_covers(name)

    # ── обновить ── #
    def refresh(self, name: str, manual: bool = True):
        src = (self.win.playlists.get(name) or {}).get("import_src") or {}
        if not src.get("url") or name in self.busy:
            return
        self.busy.add(name)
        if manual:
            self.win._toast(f"Обновляю «{name}»…")

        def work():
            try:
                res = fetch(self.win, src.get("provider", ""), src["url"])
            except Exception as e:                             # noqa: BLE001
                print("[playlist sync]", name, e)
                res = str(e) if src.get("provider") == "yandex_me" else None
            self._got.emit(name, res, manual)
        threading.Thread(target=work, daemon=True, name="playlist-sync").start()

    def _on_got(self, name, res, manual):
        self.busy.discard(name)
        w = self.win
        pl = w.playlists.get(name)
        if pl is None or not isinstance(pl.get("import_src"), dict):
            return
        if isinstance(res, str) or res is None or not res[1]:
            src = pl["import_src"]
            if not manual:                                     # не вышло само — не долбить каждый час, а завтра
                src["updated"] = int(time.time())
            if manual:
                w._toast(res if isinstance(res, str) and res else "Не получилось обновить: сервис не ответил или плейлист закрыт")
            return
        _title, remote, full = res
        before = set(pl["import_src"].get("seen") or [])
        lost = gone(pl, remote, before) if full else []
        added = merge(pl, remote, library_index(w), w.queue_context == name)
        self._saved(name, added)
        n = len(added)
        if manual:
            w._toast(f"«{name}»: новых треков — {n}" if n else f"«{name}»: новых треков нет")
        elif n:
            w._toast(f"«{name}» обновлён, новых треков — {n}")
        if manual and lost:
            names = "\n".join(f"• {t.get('artist', '')} — {t.get('title', '')}" for t in lost[:8])
            more = f"\n… и ещё {len(lost) - 8}" if len(lost) > 8 else ""
            if QMessageBox.question(w, "Обновить плейлист",
                                    f"В исходном плейлисте этих треков больше нет ({len(lost)}):\n{names}{more}\n\n"
                                    f"Убрать их и из «{name}»? Сами файлы останутся.") \
                    == QMessageBox.StandardButton.Yes:
                paths = {str(t.get("path", "")) for t in lost}
                rows = [i for i, t in enumerate(pl["tracks"]) if str(t.get("path", "")) in paths]
                w.playlist_remove_rows(name, rows)
                self._saved(name, lost)

    def auto(self):
        """Раз в день — тихо; во время игры не трогаем сеть."""
        import game_mode
        if game_mode.active(self.win):
            return
        now = time.time()
        for name, pl in list(self.win.playlists.items()):
            src = pl.get("import_src") if isinstance(pl, dict) else None
            if isinstance(src, dict) and src.get("auto") and src.get("url") \
                    and now - float(src.get("updated") or 0) > DAY:
                self.refresh(name, manual=False)
                return                                         # по одному за раз

    # ── обложки онлайн-треков плейлиста: понемногу, в фоне ── #
    def load_covers(self, name: str):
        if self._cover_busy:
            return
        pl = self.win.playlists.get(name) or {}
        urls = list(dict.fromkeys(t["thumb_url"] for t in pl.get("tracks", [])
                                  if t.get("stream") and not t.get("cover") and t.get("thumb_url")))
        if not urls:
            return
        self._cover_busy = True

        def work():
            from concurrent.futures import ThreadPoolExecutor
            import artist_net
            found = {}

            def one(u):
                try:
                    p = artist_net.image(u)
                    if p:
                        found[u] = str(p)
                except Exception:                              # noqa: BLE001
                    pass
            with ThreadPoolExecutor(3) as ex:
                list(ex.map(one, urls))
            self._covers.emit((name, found))
        threading.Thread(target=work, daemon=True, name="playlist-covers").start()

    def _on_covers(self, res):
        self._cover_busy = False
        name, found = res
        pl = self.win.playlists.get(name)
        if not pl or not found:
            return
        for t in pl.get("tracks", []):
            if not t.get("cover") and t.get("thumb_url") in found:
                t["cover"] = found[t["thumb_url"]]
        self.win._ya_save_playlists()
        sh = getattr(self.win, "_ya", None)
        if sh is not None:
            if sh._cur_page == "playlist" and sh._pl_name == name:
                for r in sh.pp_list.model_.rows:
                    u = r["t"].get("thumb_url")
                    if not r["t"].get("cover") and u in found:
                        r["t"]["cover"] = found[u]
            from yamusic_theme import TrackListView
            TrackListView.refresh_visible()


def install(win) -> Sync:
    s = win.__dict__.get("_pl_sync")
    if s is None:
        s = win._pl_sync = Sync(win)
    return s


def add_menu(win, m, name: str):
    """Пункты меню плейлиста: обновить, раз в день, связать с площадкой."""
    pl = win.playlists.get(name) or {}
    src = pl.get("import_src")
    if isinstance(src, dict) and src.get("url"):
        import platform_import
        brand = "Яндекс Музыка" if src.get("provider") == "yandex_me" else (platform_import.PROVIDERS.get(src.get("provider")) or ("источника",))[0]
        m.addAction(f"Обновить из {brand}" if brand == "источника" else f"Обновить: {brand}",
                    lambda: install(win).refresh(name))
        a = m.addAction("Обновлять раз в день")
        a.setCheckable(True)
        a.setChecked(bool(src.get("auto")))

        def toggle(on):
            src["auto"] = bool(on)
            win._ya_save_playlists()
        a.triggered.connect(toggle)
    else:
        def link():
            import platform_import
            url, ok = QInputDialog.getText(win, "Связать с плейлистом", "Ссылка на открытый плейлист "
                                           "(Яндекс Музыка, Spotify, VK, SoundCloud, YouTube…):")
            url = (url or "").strip()
            if not ok or not url:
                return
            url = url if "://" in url else "https://" + url
            prov = platform_import.detect(url)
            if not prov:
                win._toast("Эта ссылка не похожа на плейлист")
                return
            pl["import_src"] = {"provider": prov, "url": url, "auto": True, "seen": []}
            win._ya_save_playlists()
            install(win).refresh(name)
        m.addAction("Обновлять по ссылке (Яндекс, Spotify…)", link)
