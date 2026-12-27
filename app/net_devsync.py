# net_devsync.py
"""
Синхронизация между своими ПК / ноутбуком (через Echoes.NET — без облака и аккаунтов).

Привязка: на одном ПК «Показать код для другого ПК» (код живёт 10 минут) → на другом «Привязать этот ПК»
и вставить код. Устройства становятся друзьями с пометкой «моё устройство» (заявка принимается сама).

Что синхронизируется: плейлисты и «Мне нравится» (треки ищутся в своей коллекции, нет — добавляются
как онлайн-треки), ник и статус, оформление профиля (рамка, шапка, витрина). Правило: при первой
синхронизации плейлисты объединяются; дальше побеждает последнее изменение; удаление плейлиста тоже
доходит. Ник/оформление переносятся, когда их меняют (привязка ничего не затирает).
Состояние напоминается раз в минуту, пока устройство в сети, — догонит, если было выключено.

Телефон (приложение Echoes для Android) привязывается QR-кодом: в нём тот же код и адреса этого ПК в домашней
сети. У телефона свой ключ; снимок ему уходит, только когда что-то поменялось («sh» — отпечаток снимка).
"""
from __future__ import annotations

import data_home
import hashlib
import json
import secrets
import time
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer

MAX_TRACKS = 3000
PAIR_TTL = 600


def devices(nd) -> list:
    return list(nd.settings.get("my_devices") or [])


def is_device(nd, onion) -> bool:
    return onion in devices(nd)


def add_device(nd, onion, phone=False):
    d = devices(nd)
    if phone and not is_phone(nd, onion):
        nd.settings["my_phones"] = phones(nd) + [onion]
    if onion not in d:
        nd.settings["my_devices"] = d + [onion]
    nd.save_settings()


def phones(nd) -> list:
    return list(nd.settings.get("my_phones") or [])


def is_phone(nd, onion) -> bool:
    return onion in phones(nd)


def drop_device(nd, onion) -> bool:
    """Убрать из своих устройств. Телефон убирается и из друзей: потерянный больше ничего не получит."""
    if onion not in devices(nd):
        return False
    phone = is_phone(nd, onion)
    nd.settings["my_devices"] = [x for x in devices(nd) if x != onion]
    nd.settings["my_phones"] = [x for x in phones(nd) if x != onion]
    nd.save_settings()
    return phone


async def _bye(nd, onion, phone):
    import asyncio
    try:
        p = await nd._peer_for(onion)
        if p is not None:
            await p.send({"t": "devunpair"})
            await asyncio.sleep(0.3)
    finally:
        if phone:
            nd.remove_friend(onion)


def unlink(nd, onion):
    """Кнопка «Отвязать»: сказать устройству (если оно в сети) и забыть его."""
    phone = drop_device(nd, onion)
    nd.call(_bye, nd, onion, phone)


def pair_code(nd) -> str:
    tok = secrets.token_hex(4)
    nd.settings["sync_pair"] = {"token": tok, "until": time.time() + PAIR_TTL}
    nd.save_settings()
    return f"ECHOES-SYNC {nd.code} {tok}"


def phone_code(nd) -> str:
    """Текст QR-кода: тот же одноразовый код + адреса этого ПК в домашней сети. Всё заглавными — QR мельче не станет."""
    from net_direct import is_private
    lan = [f"{ip}:{port}" for ip, port in (nd.__dict__.get("direct_cands") or []) if ":" not in ip and is_private(ip)]
    return " ".join([pair_code(nd)] + lan[:3]).upper()


def pair_ok(nd, token) -> bool:
    """Проверить и погасить одноразовый код привязки."""
    sp = nd.settings.get("sync_pair") or {}
    if token and sp.get("token") == token and time.time() < float(sp.get("until") or 0):
        nd.settings.pop("sync_pair", None)
        return True
    return False


def parse(text) -> tuple:
    parts = str(text or "").strip().split()
    if len(parts) >= 3 and parts[0].upper() == "ECHOES-SYNC":
        return parts[1].lower(), parts[2].lower()
    return "", ""


def _h(obj) -> str:
    return hashlib.sha1(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def _tk(t):
    return (str(t.get("artist") or "").strip().lower(), str(t.get("title") or "").strip().lower())


class DevSync(QObject):
    def __init__(self, net):
        super().__init__(net)
        self.net = net
        self._sent = {}                                        # onion → когда слали снимок
        self._got = {}                                         # телефон → что у него уже есть (см. _phone_send)
        self._n = 0
        self.t = QTimer(self)
        self.t.setInterval(20000)
        self.t.timeout.connect(self.tick)
        self.t.start()

    @property
    def win(self):
        return self.net.win

    def state(self) -> dict:
        return self.win.settings.setdefault("devsync_state", {"pls": {}, "prof": {}, "deco": {}})

    # ── что синхронизируется ── #

    def _syncable(self) -> dict:
        from yamusic_theme import AUTO_PLAYLISTS
        return {n: p for n, p in self.win.playlists.items()
                if n not in AUTO_PLAYLISTS and isinstance(p, dict) and not p.get("shared")
                and not str(n).startswith("\u2063")}           # служебные очереди (main.HIDDEN_PL)

    def _prof(self) -> dict:
        p = self.win.profile or {}
        return {"nickname": str(p.get("nickname") or ""), "status": str(p.get("status") or "")}

    def _deco(self) -> dict:
        return dict(self.win.settings.get("ya_profile_deco") or {})

    def detect(self) -> bool:
        """Заметить свои изменения (новые метки времени). True — что-то поменялось."""
        st = self.state()
        now = time.time()
        changed = False
        pls = st.setdefault("pls", {})
        cur = self._syncable()
        for n, p in cur.items():
            h = _h([_tk(t) for t in p.get("tracks") or []])
            e = pls.get(n)
            if e is None:
                pls[n] = {"h": h, "ts": now, "init": True}
                changed = True
            elif e.get("del") or e.get("h") != h:
                pls[n] = {"h": h, "ts": now}
                changed = True
        for n, e in list(pls.items()):
            if n not in cur and not e.get("del"):
                pls[n] = {"h": "", "ts": now, "del": True}
                changed = True
        for key, val in (("prof", self._prof()), ("deco", self._deco())):
            e = st.get(key) or {}
            h = _h(val)
            if not e:
                st[key] = {"h": h, "ts": now, "init": True}
            elif e.get("h") != h:
                st[key] = {"h": h, "ts": now}
                changed = True
        return changed

    def snapshot(self) -> dict:
        from net_core import clean_track
        self.detect()
        st = self.state()
        cur = self._syncable()
        pls = {}
        for n, e in st["pls"].items():
            if e.get("del"):
                pls[n] = {"ts": e["ts"], "del": True}
            elif n in cur:
                tr = [x for x in (clean_track(t) for t in (cur[n].get("tracks") or [])[:MAX_TRACKS]) if x]
                for x in tr:
                    x.pop("thumb_url", None)
                pls[n] = {"ts": e["ts"], "init": bool(e.get("init")), "tracks": tr}
                if len(cur[n].get("tracks") or []) > MAX_TRACKS:
                    pls[n]["cut"] = True                       # телефон не станет присылать обрезанный список назад
        out = {"t": "devsync", "pls": pls}
        if not st["prof"].get("init"):
            out["prof"] = dict(self._prof(), ts=st["prof"]["ts"])
        if not st["deco"].get("init"):
            out["deco"] = {"ts": st["deco"]["ts"], "d": self._deco()}
        return out

    def _phone_send(self, nd, o, snap):
        """Телефону — только то, чего у него нет: через релеи каждый раз гонять все плейлисты нельзя.
        «sh» — отпечаток всего снимка: телефон называет его при подключении, и если он другой, шлём всё заново.
        Ник и оформление уходят, даже если их не меняли: иначе телефону нечего показать."""
        got = self._got.setdefault(o, {"sh": "", "pls": {}, "x": {}})
        full = dict({k: v for k, v in snap.items() if k != "pls"}, prof0=self._prof(), deco0=self._deco())
        ver = {n: [e.get("ts"), bool(e.get("init")), bool(e.get("del"))] for n, e in snap["pls"].items()}
        x = {k: _h(v) for k, v in full.items()}
        sh = _h([ver, x])
        if got["sh"] == sh:
            return
        out = {k: v for k, v in full.items() if k == "t" or got["x"].get(k) != x[k]}
        out["pls"] = {n: e for n, e in snap["pls"].items() if got["pls"].get(n) != ver[n]}
        out["sh"] = sh
        self._got[o] = {"sh": sh, "pls": ver, "x": x}
        nd.call(nd.quiz_send, o, out)

    def phone_has(self, o, sh):
        """Телефон назвал отпечаток последнего снимка, который дошёл. Не совпал с нашим — начать с полного."""
        if (self._got.get(o) or {}).get("sh") != sh:
            self._got.pop(o, None)
            st = self.state().setdefault("phones", {}).get(o) or {}
            if sh and st.get("sh") == sh:                      # ПК перезапускали: что ушло в прошлый раз, записано
                self._got[o] = {"sh": sh, "pls": dict(st["pls"]), "x": dict(st["x"])}

    # ── отправка ── #

    def send_all(self, force=False, only_phones=False):
        nd = self.net.node
        if nd is None or not self.net.running():
            return
        snap = None
        for o in devices(nd):
            if not self.net._online(o):
                continue
            if is_phone(nd, o):
                snap = snap or self.snapshot()
                self._phone_send(nd, o, snap)
                self.state().setdefault("phones", {})[o] = self._got[o]
                continue
            if only_phones or not force and time.time() - self._sent.get(o, 0) < 25:
                continue
            snap = snap or self.snapshot()
            self._sent[o] = time.time()
            nd.call(nd.quiz_send, o, snap)

    def tick(self):
        nd = self.net.node
        if nd is None or not devices(nd):
            return
        self._n += 1
        if self._n % 3:                                        # раз в 20 с — только телефоны, остальное раз в минуту
            if any(self.net._online(o) for o in phones(nd)):
                if self.detect():
                    self.send_all(force=True)
                else:
                    self.send_all(only_phones=True)
            return
        changed = self.detect()
        self.send_all(force=changed)
        try:
            self.win.save_settings()
        except Exception:                                      # noqa: BLE001
            pass

    def on_presence(self, onion):
        nd = self.net.node
        if nd is not None and is_device(nd, onion):
            QTimer.singleShot(1500, lambda: self.send_all())
            if not is_phone(nd, onion):                        # телефон спросит сам, как только свяжется
                import net_handoff
                QTimer.singleShot(2500, lambda: net_handoff.get(self.net).tell(onion))

    # ── приём ── #

    def _map(self, metas) -> list:
        import net_music
        import stream_core
        out = []
        have = {}                                              # уже известные треки — как есть: с обложкой и ссылкой
        for p in self._syncable().values():
            for t in p.get("tracks") or []:
                have.setdefault(_tk(t), t)
        for m in metas:
            known = have.get(_tk(m))
            if known is not None:
                out.append(dict(known))
                continue
            _i, local = net_music.library_match(self.win, m)
            out.append(dict(local) if local is not None else stream_core.make_track(m))
        return out

    def apply(self, m: dict) -> list:
        """Принять снимок с другого своего ПК. Возвращает, что поменялось (для подсказки)."""
        from net_core import clean_track, clip
        self.detect()
        st = self.state()
        pls_state = st["pls"]
        cur = self.win.playlists
        done = []
        rem = m.get("pls") if isinstance(m.get("pls"), dict) else {}
        for name, e in list(rem.items())[:300]:
            if not isinstance(e, dict):
                continue
            name = clip(name, 120).strip()
            try:
                rts = float(e.get("ts") or 0)
            except (TypeError, ValueError):
                continue
            if not name or rts > time.time() + 86400:
                continue
            le = pls_state.get(name) or {}
            from yamusic_theme import AUTO_PLAYLISTS
            if name in AUTO_PLAYLISTS or (cur.get(name) or {}).get("shared"):
                continue
            if e.get("del"):
                if name in cur and rts > float(le.get("ts") or 0) and not le.get("del"):
                    cur.pop(name, None)
                    pls_state[name] = {"h": "", "ts": rts, "del": True}
                    done.append(f"удалён «{name}»")
                continue
            metas = [x for x in (clean_track(t) for t in (e.get("tracks") or [])[:MAX_TRACKS]) if x]
            if name not in cur or le.get("del"):
                if le.get("del") and float(le.get("ts") or 0) >= rts:
                    continue                                   # у нас удалён позже
                cur[name] = {"tracks": self._map(metas), "desc": ""}
                done.append(f"новый «{name}»")
            elif le.get("init") or e.get("init"):              # первая встреча — объединить
                have = {_tk(t) for t in cur[name].get("tracks") or []}
                add = [x for x in metas if _tk(x) not in have]
                if add:
                    cur[name].setdefault("tracks", []).extend(self._map(add))
                    done.append(f"«{name}» +{len(add)}")
                h = _h([_tk(t) for t in cur[name].get("tracks") or []])
                pls_state[name] = {"h": h, "ts": time.time() if add or not e.get("init") else max(rts, float(le.get("ts") or 0))}
                continue
            elif rts > float(le.get("ts") or 0):               # дальше — побеждает последнее изменение
                if [_tk(t) for t in cur[name].get("tracks") or []] != [_tk(x) for x in metas]:
                    cur[name]["tracks"] = self._map(metas)
                    done.append(f"обновлён «{name}»")
            else:
                continue
            pls_state[name] = {"h": _h([_tk(t) for t in cur[name].get("tracks") or []]), "ts": rts}
        if done:
            try:
                self.win._ya_save_playlists() if hasattr(self.win, "_ya_save_playlists") else self.win._save_playlists()
            except Exception:                                  # noqa: BLE001
                pass
        pr = m.get("prof") if isinstance(m.get("prof"), dict) else None
        if pr and float(pr.get("ts") or 0) > float((st.get("prof") or {}).get("ts") or 0):
            nick, status = clip(pr.get("nickname"), 40).strip(), clip(pr.get("status"), 120)
            if nick:
                self.win.profile.update(nickname=nick, status=status)
                try:
                    p = data_home.root() / "profile.json"
                    p.write_text(json.dumps(self.win.profile, ensure_ascii=False, indent=2), encoding="utf-8")
                except OSError:
                    pass
                st["prof"] = {"h": _h(self._prof()), "ts": float(pr["ts"])}
                done.append("ник и статус")
        dc = m.get("deco") if isinstance(m.get("deco"), dict) else None
        if dc and float(dc.get("ts") or 0) > float((st.get("deco") or {}).get("ts") or 0):
            from net_showcase import clean_deco
            d = clean_deco(dc.get("d")) or {}
            d.pop("aura", None)
            self.win.settings["ya_profile_deco"] = d
            st["deco"] = {"h": _h(self._deco()), "ts": float(dc["ts"])}
            done.append("оформление профиля")
            try:
                self.net._deco_changed()
            except Exception:                                  # noqa: BLE001
                pass
        try:
            self.win.save_settings()
        except Exception:                                      # noqa: BLE001
            pass
        if done:
            try:
                sh = self.net.shell
                sh._liked_cache = None                         # сердечки у треков — по новым спискам
                sh.refresh_sidebar()
            except Exception:                                  # noqa: BLE001
                pass
        return done


def on_message(net, data):
    nd = net.node
    o = data.get("from", "")
    m = data.get("m") or {}
    if nd is None:
        return
    if m.get("t") == "devpair":
        if pair_ok(nd, str(m.get("token") or "")):
            add_device(nd, o, phone=m.get("dev") == "phone")
            net.toast("Устройство привязано — синхронизация пошла")
            QTimer.singleShot(500, lambda: get(net).send_all(force=True))
        return
    if m.get("t") == "devunpair":                              # отвязали на той стороне
        if is_device(nd, o):
            name = (nd.store.contact(o) or {}).get("name") or "Устройство"
            if drop_device(nd, o):
                nd.call(nd.remove_friend, o)
            net.toast(f"{name}: отвязано")
            net._fill_net()
        return
    if not is_device(nd, o):
        if m.get("t") == "devsync":
            nd.call(nd.quiz_send, o, {"t": "devunpair"})
        return
    import net_handoff
    if "now" in m or m.get("take"):                            # что играет на том устройстве (net_handoff)
        net_handoff.get(net).got(o, m)
    done = get(net).apply(m)
    if m.get("ack"):                                           # телефон: «получено» и, если отстал, свежий снимок
        ds = get(net)
        if "have" in m:
            ds.phone_has(o, str(m.get("have") or ""))
        nd.call(nd.quiz_send, o, {"t": "devsync", "pls": {}, "ack": m["ack"]})
        ds.send_all(only_phones=True)
        net_handoff.get(net).tell(o)
    if done:                                                   # ответить своим состоянием — сойдёмся быстрее
        QTimer.singleShot(300, lambda: get(net).send_all(force=True))
        net.toast(("Синхронизация с телефоном: " if is_phone(nd, o) else "Синхронизация с вашим ПК: ") + ", ".join(done[:4]) + ("…" if len(done) > 4 else ""))


def get(net) -> DevSync:
    ds = getattr(net, "_devsync", None)
    if ds is None:
        ds = net._devsync = DevSync(net)
        import net_handoff
        net_handoff.get(net)
    return ds


def join(net, text) -> str:
    """Привязать этот ПК по коду с другого. Возвращает сообщение для пользователя."""
    from net_core import normalize_code
    nd = net.node
    code, tok = parse(text)
    onion = normalize_code(code) if code else ""
    if not onion or not tok:
        return "Это не код синхронизации (он начинается с «ECHOES-SYNC»)"
    if onion == nd.me.onion:
        return "Это код этого же ПК — введите его на другом"
    add_device(nd, onion)
    c = nd.store.contact(onion)
    if c and c.get("status") == "friend":
        nd.call(nd.quiz_send, onion, {"t": "devpair", "token": tok})
    else:
        nd.call(nd.add_friend, code, "ECHOES-SYNC:" + tok)
    return "Привязка отправлена — как только оба ПК в сети, начнётся синхронизация"


def phone_box(net):
    """«Привязать телефон»: QR-код на 10 минут. Страница настроек может перестроиться — код остаётся тем же."""
    from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
    from net_page import accent_btn, ghost_btn, lbl
    nd = net.node
    box = QWidget()
    bv = QVBoxLayout(box)
    bv.setContentsMargins(0, 0, 0, 0)
    text = net.__dict__.get("_phone_qr") or ""

    def left() -> int:
        sp = nd.settings.get("sync_pair") or {}
        return int(float(sp.get("until") or 0) - time.time()) if sp.get("token") == parse(text)[1] else 0

    if text and left() > 0:
        import qr_mini
        row = QHBoxLayout()
        row.setSpacing(18)
        pic = QLabel()
        pic.setPixmap(qr_mini.pixmap(text, 240))
        pic.setObjectName("PhoneQr")
        row.addWidget(pic)
        col = QVBoxLayout()
        col.addStretch(1)
        col.addWidget(lbl("Привязка телефона", "NetName"))
        col.addWidget(lbl("В Echoes на телефоне: Настройки → Связь с ПК → Сканировать QR. "
                          "Код одноразовый, никому его не показывайте.", "YaSub", wrap=True))
        clock = lbl("", "YaSub")
        col.addWidget(clock)
        hide = ghost_btn("Скрыть код")

        def close(_=False):
            if left() > 0:
                nd.settings.pop("sync_pair", None)             # спрятанный код больше не действует
                nd.save_settings()
            net._phone_qr = ""
            net._fill_net()
        hide.clicked.connect(close)
        col.addWidget(hide)
        col.addStretch(1)
        row.addLayout(col, 1)
        bv.addLayout(row)
        t = QTimer(box)

        def tick():
            s = left()
            if s <= 0:                                         # телефон привязался или время вышло
                t.stop()
                net._phone_qr = ""
                QTimer.singleShot(0, net._fill_net)
                return
            clock.setText(f"Действует ещё {s // 60}:{s % 60:02d}")
        t.timeout.connect(tick)
        t.start(1000)
        tick()
        return box
    b = accent_btn("Привязать телефон (QR-код)")

    def do_qr(_=False):
        if not net.running():
            net.toast("Сначала включите Echoes.NET")
            return
        net._phone_qr = phone_code(nd)
        net._fill_net()
    b.clicked.connect(do_qr)
    row = QHBoxLayout()
    row.addWidget(b)
    row.addStretch(1)
    bv.addLayout(row)
    return box


def settings_card(net):
    from PyQt6.QtWidgets import QApplication, QHBoxLayout, QInputDialog, QLineEdit
    from net_page import accent_btn, card, ghost_btn, lbl
    nd = net.node
    f, v = card()
    v.addWidget(lbl("МОИ УСТРОЙСТВА (СИНХРОНИЗАЦИЯ)", "Section"))
    v.addWidget(lbl("Плейлисты, «Мне нравится», ник и оформление профиля — одинаковые на ваших ПК и телефоне. "
                    "Без облака: напрямую через Echoes.NET, когда оба устройства в сети.", "YaSub", wrap=True))
    for o in devices(nd):
        c = nd.store.contact(o) or {}
        on = net._online(o)
        st = "в сети" if on else "не в сети"
        if c.get("status") != "friend":
            st = "ждёт подтверждения"
        h = QHBoxLayout()
        h.addWidget(lbl(f"\U000f1001  {c.get('name') or o[:8]}  ·  {st}", "NetName"), 1)
        import net_devfeed
        fon = net_devfeed.share_on(nd, o)
        fb = ghost_btn("Лента и друзья: вкл" if fon else "Лента и друзья: выкл")
        fb.setToolTip("Передавать этому устройству (например, телефону Echoes Lite) ваших друзей и ленту. "
                      "Реакции и посты с него уходят от имени этого ПК. Работает, пока этот ПК в сети.")

        def toggle_feed(_=False, o=o, on=fon):
            nd.call(net_devfeed.set_share, nd, o, not on)
            net.toast("Лента для устройства " + ("выключена" if on else "включена"))
            QTimer.singleShot(150, net._fill_net)
        fb.clicked.connect(toggle_feed)
        if not is_phone(nd, o):                                # в телефонном Echoes ленты нет
            h.addWidget(fb)
        else:
            fb.deleteLater()
        un = ghost_btn("Отвязать")

        def do_unlink(_=False, o=o):
            unlink(nd, o)
            net.toast("Устройство отвязано")
            QTimer.singleShot(400, net._fill_net)
        un.clicked.connect(do_unlink)
        h.addWidget(un)
        v.addLayout(h)
    v.addWidget(phone_box(net))
    h = QHBoxLayout()
    show = ghost_btn("Показать код для другого ПК")
    code_lbl = QLineEdit()
    code_lbl.setReadOnly(True)
    code_lbl.hide()

    def do_show():
        code_lbl.setText(pair_code(nd))
        code_lbl.show()
        QApplication.clipboard().setText(code_lbl.text())
        net.toast("Код скопирован — вставьте его на другом ПК в течение 10 минут")
    show.clicked.connect(do_show)
    h.addWidget(show)
    j = ghost_btn("Привязать этот ПК по коду…")

    def do_join():
        text, ok = QInputDialog.getText(net, "Привязать этот ПК", "Код с другого ПК (ECHOES-SYNC …):")
        if ok and text.strip():
            net.toast(join(net, text))
            net._fill_net()
    j.clicked.connect(do_join)
    h.addWidget(j)
    if devices(nd):
        s = ghost_btn("Синхронизировать сейчас")
        s.clicked.connect(lambda: (get(net).detect(), get(net).send_all(force=True), net.toast("Отправлено")))
        h.addWidget(s)
    h.addStretch(1)
    v.addLayout(h)
    v.addWidget(code_lbl)
    return f
