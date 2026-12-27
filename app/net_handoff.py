# net_handoff.py
"""
«Продолжить с 1:42?» — музыка переходит между своими устройствами (net_devsync): слушал на телефоне, сел за ПК — и наоборот.

Каждое устройство рассказывает остальным СВОИМ устройствам, что у него играет: при смене трека, паузе, перемотке и раз в
минуту, пока музыка идёт. Едет это внутри обычного сообщения devsync (старые версии лишнее поле не замечают):
    now  = {artist, title, album, duration, url?, thumb_url?, pos, play, age, pl}   age — сколько секунд назад это звучало
    take = 1                                                                        «я продолжаю у себя, поставь на паузу»
Само ничего не включается: приходит карточка, музыка начинается только по нажатию.
"""
from __future__ import annotations

import time

from PyQt6.QtCore import QObject, Qt, QTimer
from PyQt6.QtWidgets import QApplication

BEAT = 60                                                  # раз в столько секунд — место в играющем треке
FRESH = 12 * 3600                                          # что звучало раньше — не предлагать
HEAD, TAIL = 10, 15                                        # самое начало и самый конец продолжать незачем


def key(t) -> tuple:
    return (str((t or {}).get("artist") or "").strip().lower(), str((t or {}).get("title") or "").strip().lower())


def clock(sec) -> str:
    sec = max(0, int(sec))
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


def _num(v, hi) -> float:
    try:
        f = float(v or 0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return max(0.0, min(hi, f)) if f == f else 0.0


class Remote:
    """Что играет на другом устройстве."""

    def __init__(self, meta, m, now):
        self.meta, self.at = meta, now
        self.p, self.play = _num(m.get("pos"), 36000), bool(m.get("play"))
        self.age = _num(m.get("age"), 1e9)
        self.pl = str(m.get("pl") or "")[:120]

    def pos(self, now) -> float:
        p = self.p + (min(now - self.at, BEAT + 15) if self.play else 0)   # замолчало без паузы — дальше не считаем
        d = float(self.meta.get("duration") or 0)
        return min(p, d) if d else p

    def heard(self, now) -> float:
        """Сколько секунд назад оно звучало."""
        return self.age + max(0.0, now - self.at - (BEAT + 15 if self.play else 0))

    def plays(self, now) -> bool:
        return self.play and now - self.at < BEAT + 15


class Handoff(QObject):
    def __init__(self, net):
        super().__init__(net)
        self.net = net
        self.remote: dict = {}                             # устройство → Remote
        self.offered: dict = {}                            # устройство → (трек, место или -1, когда предлагали)
        self.last = None                                   # (трек, играет) — что рассказали последним
        self.sent = self.heard_t = 0.0
        self.pos = 0.0
        app = QApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(self._active)
        self.t = QTimer(self)
        self.t.setInterval(2000)
        self.t.timeout.connect(self.tick)
        self.t.start()

    @property
    def win(self):
        return self.net.win

    def _to(self) -> list:
        import net_devsync
        nd = self.net.node
        if nd is None or not self.net.running():
            return []
        return [o for o in net_devsync.devices(nd) if self.net._online(o)]

    # ── что играет здесь ── #

    def state(self):
        """(трек, место, играет) или None."""
        w = self.win
        t = w._current_track()
        if not t or not (t.get("title") or t.get("artist")):
            return None
        path = str(t.get("path", ""))
        if str(w.engine.current_path or "") == path:
            return t, float(w.engine.get_position() or 0), bool(w.engine.is_playing())
        at_path, at = getattr(w, "_heard_at", ("", 0.0))
        return t, float(at) if at_path == path else 0.0, False

    def message(self):
        from net_core import clean_track
        s = self.state()
        if s is None:
            return None
        t, pos, play = s
        now = clean_track(t)
        if now is None:
            return None
        if play:
            self.heard_t = time.time()
        elif not self.heard_t:
            return None                                    # после запуска ещё ничего не звучало: старое место не навязываем
        if not now.get("duration"):
            now["duration"] = int(self.win.engine.duration or 0)
        ctx = str(self.win.queue_context or "")
        if ctx != "library" and not ctx.startswith("\u2063") and ctx in self.win.playlists:
            now["pl"] = ctx[:120]
        now.update(pos=round(pos, 1), play=int(play), age=0 if play else int(time.time() - self.heard_t))
        return {"t": "devsync", "pls": {}, "now": now}

    def tell(self, onion=None):
        nd = self.net.node
        to = [onion] if onion else self._to()
        m = self.message() if to else None
        if m is None:
            return
        self.sent = time.time()
        import net_devsync
        for o in to:
            if net_devsync.is_phone(nd, o) and o not in net_devsync.get(self.net)._got:
                continue                                   # телефон ещё не получил списки: сначала они
            nd.call(nd.quiz_send, o, m)

    def tick(self):
        import net_devsync
        nd = self.net.node
        if nd is None or not net_devsync.devices(nd):
            return
        s = self.state()
        if s is None:
            return
        t, pos, play = s
        if play:
            self.heard_t = time.time()
        k = (key(t), play)
        jump = abs(pos - self.pos) > 8                     # перемотали (за 2 секунды само столько не проходит)
        self.pos = pos
        if k != self.last or jump and self.heard_t or play and time.time() - self.sent > BEAT:
            self.last = k
            self.tell()

    # ── что пришло ── #

    def got(self, onion, m):
        from net_core import clean_track
        if m.get("take"):
            s = self.state()
            if s and s[2]:
                self.win.engine.pause()
                self.win._set_playing_ui(False)
                self.net.toast(f"Музыка продолжилась на другом устройстве: {self.name(onion)}")
            return
        now = m.get("now")
        meta = clean_track(now) if isinstance(now, dict) else None
        if meta is None:
            return
        self.remote[onion] = Remote(meta, now, time.time())
        if QApplication.applicationState() == Qt.ApplicationState.ApplicationActive:
            self.offer(onion)

    def name(self, onion) -> str:
        return ((self.net.node.store.contact(onion) or {}).get("name") or "телефон").strip()

    def _active(self, st):
        if st == Qt.ApplicationState.ApplicationActive:
            QTimer.singleShot(400, self.offer)

    def best(self, only=None):
        """Устройство, чью музыку стоит предложить продолжить; None — нечего."""
        now = time.time()
        here = self.state()
        if here and here[2]:
            return None                                    # здесь уже играет
        own_age = now - self.heard_t if self.heard_t else 1e9
        good = []
        for o, r in self.remote.items():
            if only and o != only:
                continue
            p, d, age = r.pos(now), float(r.meta.get("duration") or 0), r.heard(now)
            if p < HEAD or d and p > d - TAIL or age > FRESH or age > own_age:
                continue
            if here and key(here[0]) == key(r.meta) and abs(here[1] - p) < 10:
                continue                                   # мы и так на этом месте
            good.append((age, o))
        return min(good)[1] if good else None

    def offer(self, only=None) -> bool:
        o = self.best(only)
        if o is None:
            return False
        now, r = time.time(), self.remote[o]
        was = self.offered.get(o)
        if was:
            if r.play and now - was[2] < 1800:               # там слушают прямо сейчас — напоминать раз в полчаса
                return False
            if not r.play and was[0] == key(r.meta) and was[1] >= 0 and abs(was[1] - r.p) < 5:
                return False                               # про это место уже спрашивали
        self.offered[o] = (key(r.meta), -1 if r.play else r.p, now)
        who = " — ".join(x for x in (r.meta["artist"], r.meta["title"]) if x)
        return self.net.notifier.show("handoff", f"Продолжить с {clock(r.pos(now))}?", f"{who} · {self.name(o)}",
                                      None, lambda: self.take(o), key="handoff")

    def take(self, onion=None) -> bool:
        """Продолжить здесь с того же места; там — пауза."""
        onion = onion or self.best()
        r = self.remote.get(onion)
        if r is None:
            self.net.toast("На других устройствах продолжать нечего")
            return False
        import net_devsync
        import ui_anim
        now, w, k = time.time(), self.win, key(r.meta)
        pos = r.pos(now)
        if r.plays(now):
            nd = self.net.node
            nd.call(nd.quiz_send, onion, {"t": "devsync", "pls": {}, "take": 1})
        r.play, r.p, r.at = False, pos, now
        ui_anim.bring_front(w)
        rows = (w.playlists.get(r.pl) or {}).get("tracks") or [] if r.pl and not r.pl.startswith("\u2063") else []
        i = next((n for n, t in enumerate(rows) if key(t) == k), -1)
        if i >= 0:                                         # тот же плейлист есть и здесь — дальше пойдёт он
            w._play_index(i, r.pl, start_sec=pos)
            return True
        t = net_devsync.get(self.net)._map([r.meta])[0]
        path = str(t.get("path", ""))
        i = next((n for n, x in enumerate(w.library) if str(x.get("path", "")) == path), -1)
        if i >= 0:
            w._play_index(i, "library", start_sec=pos)
        else:
            w.stream_tracks([t], start_sec=pos)
        return True


def get(net) -> Handoff:
    h = net.__dict__.get("_handoff")
    if h is None:
        h = net.__dict__["_handoff"] = Handoff(net)
    return h
