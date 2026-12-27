# wrong_version.py
"""
«Не та версия…» — у онлайн-трека играет не та запись (концерт вместо студии, кавер, чужая песня).

Показывает, что ещё нашлось в сети (YouTube Music, SoundCloud), выбранное включает сразу и запоминает за этим
треком (stream_core.StreamResolver.choose): дальше всегда играет оно. Выбор хранится в stream_cache.json.
"""
from __future__ import annotations

import html
import threading

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

ALL = 0.45                                                 # показываем и не очень похожее: выбирает человек


def _len(sec) -> str:
    sec = int(sec or 0)
    return f"{sec // 60}:{sec % 60:02d}" if sec else ""


def search(artist: str, title: str, dur: float) -> list:
    """Записи с обоих сервисов, самые похожие первыми, без повторов."""
    import online_search
    out, seen = [], set()
    cands = online_search.find_candidates(title, artist, dur, limit=8)
    try:
        for t in online_search.sc_search(f"{artist} {title}".strip(), 10):
            if t.get("snip") or not t.get("url"):
                continue
            from track_identity import match_score
            sc = match_score([(artist, title)], t.get("artist", ""), t.get("title", ""), t.get("duration", 0), dur)
            sc -= online_search.version_penalty(t.get("title", ""), title)
            if sc >= ALL:
                cands.append(dict(online_search._ui_track(t), score=round(sc, 3)))
    except Exception as e:                                 # noqa: BLE001
        print("[wrong version] sc:", type(e).__name__)
    for c in sorted(cands, key=lambda x: -float(x.get("score") or 0)):
        if c.get("url") and c["url"] not in seen:
            seen.add(c["url"])
            out.append(c)
    return out[:12]


class _Bus(QObject):
    found = pyqtSignal(object)


class WrongVersion(QDialog):
    def __init__(self, win, track):
        super().__init__(win)
        import net_frames
        self.win, self.t = win, track
        a, t, d = win.streams._want(track)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Не та версия")
        self.setMinimumSize(520, 460)
        self.setStyleSheet(net_frames._QSS)
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(8)
        head = QLabel(f"<b style='font-size:18px'>{html.escape(t)}</b><br>"
                      f"<span style='color:#9a9a9a'>{html.escape(a)}{' · ' + _len(d) if d else ''}</span>")
        head.setWordWrap(True)
        v.addWidget(head)
        tip = QLabel("Выберите правильную запись — она включится и запомнится за этим треком.")
        tip.setObjectName("Sub")
        tip.setWordWrap(True)
        v.addWidget(tip)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        inner = QWidget()
        inner.setStyleSheet("background:transparent;")
        self.list = QVBoxLayout(inner)
        self.list.setSpacing(4)
        self.note = QLabel("Ищу другие записи…")
        self.note.setObjectName("Sub")
        self.note.setWordWrap(True)
        self.list.addWidget(self.note)
        self.list.addStretch(1)
        sc.setWidget(inner)
        v.addWidget(sc, 1)
        bot = QHBoxLayout()
        self.b_auto = QPushButton("Подбирать автоматически")
        self.b_auto.setVisible(bool(win.streams.chosen(track["path"]).get("user")))
        self.b_auto.clicked.connect(lambda: self.pick(None))
        bot.addWidget(self.b_auto)
        bot.addStretch(1)
        c = QPushButton("Закрыть")
        c.clicked.connect(self.reject)
        bot.addWidget(c)
        v.addLayout(bot)
        self._bus = _Bus()
        self._bus.found.connect(self._show)
        bus = self._bus

        def work():
            try:
                res = search(a, t, d)
            except Exception as e:                         # noqa: BLE001
                print("[wrong version]", type(e).__name__, e)
                res = None
            try:
                bus.found.emit(res)
            except RuntimeError:                           # окно уже закрыли
                pass
        threading.Thread(target=work, daemon=True, name="wrong-version").start()

    def _show(self, res):
        if not res:
            self.note.setText("Нет связи с сервисами — попробуйте позже." if res is None else
                              "Других записей не нашлось.")
            return
        self.note.hide()
        path = self.t["path"]
        now = self.win.streams.info(path).get("page") or self.win.streams.chosen(path).get("page") or self.t.get("url")
        for c in res:
            self.list.insertWidget(self.list.count() - 1, self._row(c, c["url"] == now))

    def _row(self, c, current):
        from ya_versions import kind_of
        f = QFrame()
        f.setObjectName("VRow")
        f.setStyleSheet("QFrame#VRow{background:rgba(255,255,255,%s);border-radius:12px;}"
                        "QFrame#VRow:hover{background:rgba(255,255,255,0.12);} QLabel{background:transparent;}"
                        % ("0.1" if current else "0.04"))
        h = QHBoxLayout(f)
        h.setContentsMargins(12, 8, 12, 8)
        kind = kind_of(c.get("title", ""))
        sub = " · ".join(x for x in (c.get("artist", ""), _len(c.get("duration")),
                                     "SoundCloud" if "soundcloud.com" in c["url"] else "YouTube",
                                     "" if kind == "Оригинал" else kind) if x)
        t = QLabel(f"<b>{html.escape(str(c.get('title', '')))}</b><br>"
                   f"<span style='color:#9a9a9a'>{html.escape(sub)}</span>")
        t.setWordWrap(True)
        h.addWidget(t, 1)
        if current:
            k = QLabel("играет сейчас")
            k.setObjectName("Sub")
            h.addWidget(k)
        else:
            f.setCursor(Qt.CursorShape.PointingHandCursor)
            f.mouseReleaseEvent = lambda _e, c=c: self.pick(c)
        return f

    def pick(self, cand):
        w, path = self.win, str(self.t["path"])
        w.streams.choose(path, cand)
        self.accept()
        cur = w._current_track() or {}
        if str(cur.get("path", "")) == path and w.current_index >= 0:
            w._play_index(w.current_index, w.queue_context, rebuild_shuffle=False)   # сразу услышать выбранное
        w._toast("Запомнил эту версию" if cand else "Версию снова подбираю сам")


def open_for(win, track):
    if track and str(track.get("path", "")).startswith("stream:"):
        import inapp
        inapp.present(win, WrongVersion(win, track))
