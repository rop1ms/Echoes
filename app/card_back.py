# card_back.py
"""
Обратная дорога: что изменилось на телефоне, пока карта была в нём.

ECHOES Lite кладёт рядом с треками:
  * echoes_phone.json — «Мне нравится» и плейлисты, как они сейчас на телефоне. Новый Lite (3.3) ещё пишет, что
    человек убрал сам («minus»), какую выгрузку с ПК он видел («stamp») и номер своих правок («rev»);
  * echoes_diary.log — дневник: по строке на каждое прослушивание «время⇥сколько секунд⇥длина⇥имя файла».

Лайки и плейлисты объединяются: добавленное на телефоне появляется на ПК, убранное — уходит, но только если Lite сам
сказал, что его убрали. Старый Lite этого не пишет, поэтому с ним переносятся одни добавления: пропавший с карты файл
не должен стереть трек из плейлиста на ПК.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

import card_id
import card_sync as cs

BACK = "echoes_phone.json"
DIARY = "echoes_diary.log"
STORE = "phone_diary.json"                 # на ПК: ~/Echoes/phone_diary.json
KEEP = 20000                               # столько прослушиваний храним
HEARD = 30                                 # с — столько надо слушать, чтобы трек считался прослушанным


@dataclass
class Changes:
    add: dict = field(default_factory=dict)        # плейлист → [трек ПК]
    minus: dict = field(default_factory=dict)      # плейлист → {ключ пути}
    lost: list = field(default_factory=list)       # имена на карте, которых на ПК нет
    rev: int = 0                                   # правки телефона, которые здесь учтены
    mark: str = ""                                 # отпечаток echoes_phone.json — второй раз его не разбирать
    plays: list = field(default_factory=list)      # новые прослушивания

    @property
    def lists(self) -> int:
        return sum(map(len, self.add.values())) + sum(map(len, self.minus.values()))

    def text(self) -> str:
        """«лайков +3, «Дорога» +2 −1, прослушиваний 14»"""
        out = []
        for n in dict.fromkeys(list(self.add) + list(self.minus)):
            a, m = len(self.add.get(n, ())), len(self.minus.get(n, ()))
            out.append(("лайки" if n == cs.LIKED else f"«{n}»") + (f" +{a}" if a else "") + (f" −{m}" if m else ""))
        if self.plays:
            out.append(f"прослушиваний {len(self.plays)}")
        return ", ".join(out)


def _from_phone(dest: Path, name: str) -> Path:
    """Android 4.4 пускает программы писать на карту только в их собственную папку — тогда файл лежит там."""
    a, b = Path(dest) / name, Path(Path(dest).anchor) / "Android" / "data" / "ru.echoes.lite" / "files" / name
    try:
        return b if b.is_file() and (not a.is_file() or b.stat().st_mtime > a.stat().st_mtime) else a
    except OSError:
        return a


def _lists(o: dict) -> dict[str, list[str]]:
    out = {cs.LIKED: [str(f) for f in o.get("liked") or [] if f]}
    for p in o.get("playlists") or []:
        if isinstance(p, dict):
            out.setdefault(str(p.get("n") or "Плейлист"), []).extend(str(f) for f in p.get("f") or [] if f)
    return out


def _finder(dest: Path, known: dict[str, dict]):
    """Имя файла на карте → трек ПК: по описи, а чужие файлы — по песне."""
    files = cs.load_json(dest / cs.MANIFEST, {}).get("files") or {}
    tracks = cs.load_json(dest / cs.INDEX, {}).get("tracks") or {}
    by_song: dict = {}

    def find(n: str):
        e = files.get(n) or {}
        for k in [e.get("src", "")] + list(e.get("al") or ()):
            if k in known:
                return known[k]
        if not by_song:
            by_song[""] = []
            for t in known.values():
                s = card_id.song(t)
                if s:
                    by_song.setdefault(s[0], []).append((s, t))
        s = card_id.song(card_id.card_track(dest / n, tracks.get(n)))
        return next((t for q, t in by_song.get(s[0], ()) if card_id.same_song(s, q)), None) if s else None
    return find


def read(dest: Path, known: dict[str, dict], playlists: dict, seen: set | None = None) -> Changes:
    """Что нового принёс телефон. Ничего не меняет. seen — ключи уже забранных прослушиваний (diary_keys)."""
    dest = Path(dest)
    ch = Changes()
    find = _finder(dest, known)
    try:
        raw = _from_phone(dest, BACK).read_bytes()
        phone = json.loads(raw.decode("utf-8"))
        ch.mark = hashlib.sha1(raw).hexdigest()[:16]
    except (OSError, ValueError):
        phone = {}
    index = cs.load_json(dest / cs.INDEX, {})
    if isinstance(phone, dict) and phone:
        ch.rev = int(phone.get("rev") or 0)
        if ch.mark != cs.load_json(dest / cs.MANIFEST, {}).get("phone"):
            base = _lists(index)
            for name, files in _lists(phone).items():
                if name != cs.LIKED and (playlists.get(name) is None and name in base or _auto(name)):
                    continue                                          # на ПК такой плейлист уже удалили
                old = set(base.get(name, ()))
                have = {cs.key(cs._pl_path(e)) for e in cs._pl_tracks(playlists.get(name)) if cs._pl_path(e)}
                for f in dict.fromkeys(files):
                    if f in old:
                        continue
                    t = find(f)
                    if t is None:
                        ch.lost.append(f)
                    elif cs.key(t["path"]) not in have:
                        have.add(cs.key(t["path"]))
                        ch.add.setdefault(name, []).append(t)
            if phone.get("stamp") and phone.get("stamp") == index.get("stamp"):
                for name, files in _lists(phone.get("minus") or {}).items():
                    have = {cs.key(cs._pl_path(e)) for e in cs._pl_tracks(playlists.get(name)) if cs._pl_path(e)}
                    for f in files:
                        t = find(f)
                        if t is not None and cs.key(t["path"]) in have:
                            ch.minus.setdefault(name, set()).add(cs.key(t["path"]))
    try:
        lines = _from_phone(dest, DIARY).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    seen = set() if seen is None else seen
    tracks = index.get("tracks") or {}
    cache: dict = {}
    for ln in lines:
        p = ln.split("\t")
        try:
            at, sec, dur, n = int(p[0]), int(p[1]), int(p[2]), p[3]
        except (ValueError, IndexError):
            continue                                                  # строка оборвалась вместе с батарейкой
        if (at, n) in seen or not n or sec < 1:
            continue
        if n not in cache:
            cache[n] = find(n)
        t, m = cache[n] or {}, tracks.get(n) or {}
        seen.add((at, n))
        ch.plays.append({"at": at, "sec": sec, "dur": dur, "f": n, "path": str(t.get("path") or ""),
                         "t": str(t.get("title") or m.get("t") or os.path.splitext(n)[0]),
                         "a": str(t.get("artist") or m.get("a") or "")})
    return ch


def _auto(name) -> bool:
    try:
        from yamusic_theme import AUTO_PLAYLISTS
        return name in AUTO_PLAYLISTS
    except Exception:                                                 # noqa: BLE001
        return False


# ── дневник на ПК ──────────────────────────────────────────────────────────

def _store() -> Path:
    import data_home
    return Path(data_home.root()) / STORE


def diary() -> list[dict]:
    return [e for e in cs.load_json(_store(), {}).get("plays") or [] if isinstance(e, dict) and e.get("at")]


def diary_keys(plays) -> set:
    return {(int(e["at"]), e.get("f")) for e in plays}


def evenings(plays) -> list[list[dict]]:
    """Прослушивания → прогулки: между ними больше сорока минут тишины. Новые — первыми."""
    out: list[list[dict]] = []
    for e in sorted(plays, key=lambda e: e["at"]):
        if out and e["at"] - (out[-1][-1]["at"] + out[-1][-1]["sec"]) < 2400:
            out[-1].append(e)
        else:
            out.append([e])
    return out[::-1]


def summary(walk) -> dict:
    """Главный трек прогулки, пропуски, сколько всего звучало."""
    by: dict = {}
    for e in walk:
        k = e.get("path") or e["f"]
        v = by.setdefault(k, [0, 0, e])
        v[0] += e["sec"]
        v[1] += e["sec"] >= HEARD
    top = max(by.values(), key=lambda v: (v[1], v[0]))
    return {"sec": sum(e["sec"] for e in walk), "top": top[2], "times": top[1],
            "skips": sum(skipped(e) for e in walk), "songs": len(by)}


def skipped(e) -> bool:
    return e["sec"] < min(HEARD, max(5, (e.get("dur") or 60) * .5))


# ── принять ────────────────────────────────────────────────────────────────

def apply(win, ch: Changes) -> None:
    """Внести изменения в ECHOES (в потоке окна). Прежние плейлисты — в backups."""
    if ch.lists:
        try:
            import data_home
            root = Path(data_home.root())
            src = root / "playlists.json"
            if src.is_file():
                (root / "backups").mkdir(exist_ok=True)
                shutil.copy2(src, root / "backups" / f"playlists-before-phone-{time.strftime('%Y%m%d-%H%M%S')}.json")
        except OSError as e:
            print("[card] backup:", e)
        pls = win.playlists
        for name, tracks in ch.add.items():
            pl = pls.setdefault(name, {"tracks": [], "desc": "", "cover": ""})
            if name == cs.LIKED and getattr(win, "queue_context", None) != name:
                pl["tracks"][:0] = [dict(t) for t in reversed(tracks)]     # новые лайки — сверху, как в ECHOES
            else:
                pl["tracks"].extend(dict(t) for t in tracks)
        for name, keys in ch.minus.items():
            pl = pls.get(name)
            if pl:
                pl["tracks"] = [t for t in pl["tracks"] if cs.key(cs._pl_path(t)) not in keys]
        (getattr(win, "_ya_save_playlists", None) or win._save_playlists)()
        sh = getattr(win, "_ya", None)
        if sh is not None:
            try:
                sh._liked_cache = None
                sh.refresh_sidebar()
            except Exception as e:                                    # noqa: BLE001
                print("[card] sidebar:", e)
    if ch.plays:
        import datetime
        hist = win.settings.setdefault("play_history", {})
        for e in ch.plays:
            if e["path"] and e["sec"] >= HEARD:
                h = hist.setdefault(e["path"], {"count": 0, "last": "1970-01-01"})
                h["count"] = int(h.get("count", 0)) + 1
                h["last"] = max(str(h.get("last") or ""), datetime.date.fromtimestamp(e["at"]).isoformat())
        try:
            win._schedule_settings_save()
        except AttributeError:
            pass
        cs._atomic(_store(), {"v": 1, "plays": sorted(diary() + ch.plays, key=lambda e: e["at"])[-KEEP:]})
