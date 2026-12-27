# lite_install.py
"""
«ECHOES Lite на телефон»: на каких телефонах идёт, установщик на карту памяти и установка по USB (отладка).

APK лежит внутри ECHOES (assets/EchoesLite.apk), интернет для него не нужен. adb для установки по USB берётся тот, что
уже есть на компьютере; если его нет, по кнопке качается с сайта Google в папку данных ECHOES (раздавать его самим
лицензия Android SDK не разрешает).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import urllib.request
import zipfile
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QComboBox, QDialog, QHBoxLayout, QScrollArea, QStackedWidget, QVBoxLayout, QWidget

import card_sync as cs
import data_home
import ph_style as ph
import ph_widgets as pw
from pocket_page import T

APK = Path(__file__).resolve().parent / "assets" / "EchoesLite.apk"
PKG = "ru.echoes.lite"
ADB_URL = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
MIN_SDK, MAX_SDK = 16, 33                   # с Android 14 система не ставит программы для таких старых версий
_ANDROID = {16: "4.1", 17: "4.2", 18: "4.3", 19: "4.4", 21: "5.0", 22: "5.1", 23: "6", 24: "7.0", 25: "7.1", 26: "8.0",
            27: "8.1", 28: "9", 29: "10", 30: "11", 31: "12", 32: "12L", 33: "13", 34: "14", 35: "15", 36: "16"}

FITS = ("Нужен Android 4.1 или новее (до 13) и сенсорный экран от 240×320. Больше всего Lite подходит маленьким "
        "телефонам 2012–2014 годов с Android 4.1–4.4:")
MODELS = ("Samsung Galaxy Star (S5280, S5282), Pocket Neo (S5310, S5312), Young (S6310, S6312), Fame (S6810), "
          "Core (I8262), Ace 3 (S7270, S7272), Trend Plus (S7580), S Duos 2 (S7582), S III mini (I8190)",
          "LG Optimus L3 II (E430), L5 II (E460), L7 II (P710)", "Sony Xperia E (C1505)")
FITS_END = ("Проверен на Galaxy Star S5282 (версия 3.1), остальные подходят по версии Android и экрану. Не пойдёт на "
            "Android 4.0 и старше, на Windows Phone и кнопочных телефонах без Android. Версию смотрите в телефоне: "
            "«Настройки» → «Об устройстве» → «Версия Android».")
CARD = ("Вставьте карту памяти телефона в компьютер и нажмите «Скопировать на карту».",
        "Верните карту в телефон.",
        "На телефоне: «Настройки» → «Безопасность» → включите «Неизвестные источники». На Android 8 и новее "
        "разрешение спросят само при установке.",
        "Откройте «Мои файлы» (или «Диспетчер файлов») → карта памяти → нажмите на EchoesLite → «Установить».",
        "Старая версия обновится поверх, плейлисты и настройки останутся.")
USB = ("Включите отладку. Android 4.1: «Настройки» → «Параметры разработчика» → «Отладка по USB». Android 4.2 и новее: "
       "сначала «Настройки» → «Об устройстве» и семь раз нажмите «Номер сборки», тогда появятся «Параметры разработчика».",
       "Подключите телефон кабелем micro-USB. Кабель нужен с передачей данных: многие умеют только заряжать.",
       "Если на экране телефона появится «Разрешить отладку по USB?», отметьте «Всегда» и нажмите «ОК».",
       "Нажмите «Установить по USB». Когда закончите, отладку лучше выключить.",
       "Телефон не находится: поставьте USB-драйвер его производителя, возьмите другой кабель или другой порт. "
       "Если не выйдет, ставьте с карты памяти, так надёжнее.")


def version() -> str:
    try:
        return str(json.loads(APK.with_suffix(".json").read_text("utf-8"))["v"])
    except (OSError, ValueError, KeyError):
        return ""


# ── карта ──

def to_card(root: str) -> Path:
    """APK — в корень карты; прежние установщики Lite оттуда убираются. Сверяет записанное."""
    root, name = Path(root), f"EchoesLite-{version() or 'new'}.apk"
    data = APK.read_bytes()
    part = root / (name + ".part")
    try:
        with open(part, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if hashlib.sha1(part.read_bytes()).digest() != hashlib.sha1(data).digest():
            raise OSError("файл записался с ошибкой, проверьте карту")
        os.replace(part, root / name)
    finally:
        part.unlink(missing_ok=True)
    for f in root.glob("EchoesLite-*.apk"):
        if f.name != name and re.fullmatch(r"EchoesLite-[\d.]+\.apk", f.name):
            f.unlink(missing_ok=True)
    return root / name


# ── USB ──

class UsbError(Exception):
    pass


def tools_dir() -> Path:
    return data_home.root() / "platform-tools"


def find_adb() -> str:
    e = os.environ
    spots = [tools_dir(), *(Path(e[k]) / "platform-tools" for k in ("ANDROID_SDK_ROOT", "ANDROID_HOME") if e.get(k)),
             Path(e.get("LOCALAPPDATA", "")) / "Android" / "Sdk" / "platform-tools"]
    for d in spots:
        if (d / "adb.exe").is_file():
            return str(d / "adb.exe")
    return shutil.which("adb") or ""


def get_adb(prog=lambda f: None) -> str:
    """Скачать adb с сайта Google — только по нажатию кнопки."""
    d = tools_dir()
    d.mkdir(parents=True, exist_ok=True)
    z = d / "adb.zip.part"
    try:
        with urllib.request.urlopen(ADB_URL, timeout=30) as r, open(z, "wb") as f:
            total, got = int(r.headers.get("Content-Length") or 0), 0
            while b := r.read(1 << 16):
                f.write(b)
                got += len(b)
                prog(got / total if total else 0)
        with zipfile.ZipFile(z) as a:
            for n in ("AdbWinApi.dll", "AdbWinUsbApi.dll", "libwinpthread-1.dll", "NOTICE.txt", "adb.exe"):
                try:
                    data = a.read("platform-tools/" + n)
                except KeyError:
                    continue
                (d / n).write_bytes(data)
    finally:
        z.unlink(missing_ok=True)
    return find_adb()


def _run(adb, *a, timeout=30) -> str:
    try:
        r = subprocess.run([adb, *a], capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise UsbError(T("телефон не отвечает. Выньте кабель, вставьте снова и повторите")) from None
    return (r.stdout + b"\n" + r.stderr).decode("utf-8", "replace")


def devices(adb) -> list[tuple[str, str]]:
    """[(номер, состояние)]"""
    out = []
    for line in _run(adb, "devices").splitlines():
        m = re.match(r"(\S+)\t(device|unauthorized|offline|recovery|sideload|no permissions)", line)
        if m:
            out.append((m[1], m[2]))
    return out


def _why(text: str) -> str:
    for code, say in (("NO_MATCHING_ABIS", "этот процессор не подходит"),
                      ("OLDER_SDK", "Android на телефоне старше 4.1"),
                      ("DEPRECATED_SDK", "Android слишком новый для Lite"),
                      ("INSUFFICIENT_STORAGE", "на телефоне не хватает места"),
                      ("VERSION_DOWNGRADE", "на телефоне уже стоит версия новее"),
                      ("UPDATE_INCOMPATIBLE", "стоит Lite с другой подписью: удалите его с телефона и повторите"),
                      ("INCONSISTENT_CERTIFICATES", "стоит Lite с другой подписью: удалите его с телефона и повторите"),
                      ("USER_RESTRICTED", "телефон запретил установку: разрешите «Установка через USB» в параметрах разработчика"),
                      ("unauthorized", "на экране телефона нажмите «ОК» в окне про отладку и повторите")):
        if code in text:
            return T(say)
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    return lines[-1][:160] if lines else T("телефон не ответил")


def _server_up() -> bool:
    with socket.socket() as s:
        s.settimeout(.3)
        return s.connect_ex(("127.0.0.1", 5037)) == 0


def usb_install(adb: str, say=lambda t: None, serial: str = "") -> str:
    """Поставить Lite на подключённый телефон и открыть его. → что получилось; UsbError — что мешает."""
    was = _server_up()                                                # чужой сервер adb после себя не гасить
    try:
        say(T("Ищу телефон…"))
        found = devices(adb)
        if serial:
            found = [x for x in found if x[0] == serial]
        ready = [x for x in found if x[1] == "device"]
        if not ready:
            if any(s == "unauthorized" for _n, s in found):
                raise UsbError(T("на экране телефона нажмите «ОК» в окне про отладку и повторите"))
            if found:
                raise UsbError(T("телефон не отвечает. Выньте кабель, вставьте снова и повторите"))
            raise UsbError(T("телефон не найден. Проверьте отладку, кабель и драйвер"))
        if len(ready) > 1:
            raise UsbError(T("подключено несколько телефонов, оставьте один"))
        n = ready[0][0]
        prop = _run(adb, "-s", n, "shell", "getprop ro.build.version.sdk; getprop ro.product.model").split("\n")
        sdk = int(prop[0].strip()) if prop[0].strip().isdigit() else 0
        model = (prop[1].strip() if len(prop) > 1 else "") or T("телефон")
        if sdk and not MIN_SDK <= sdk <= MAX_SDK:
            raise UsbError(T("{0}: Android {1}. Lite идёт на Android 4.1–13", model, _ANDROID.get(sdk, f"API {sdk}")))
        say(T("Ставлю на {0}…", model))
        out = _run(adb, "-s", n, "install", "-r", str(APK), timeout=180)
        if not re.search(r"^Success", out, re.M):
            raise UsbError(_why(out))
        _run(adb, "-s", n, "shell", f"am start -n {PKG}/.Main")
        return T("Готово: ECHOES Lite {0} стоит на {1} и уже открыт.", version(), model)
    finally:
        if not was:
            try:
                _run(adb, "kill-server", timeout=8)
            except UsbError:
                pass


# ── окно ──

class LiteInstall(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle(T("ECHOES Lite на телефон"))
        self.resize(ph.px(620), ph.px(640))
        import ph_kit
        if ph_kit.on():
            self.setStyleSheet(ph.app_qss() + ph.qss() + f"QDialog{{background:{ph.BG_RAISED};}}")
        else:                                                         # классический вид: его поля кнопок режут подписи вкладок
            self.setStyleSheet("#PhSegments{background:rgba(255,255,255,0.05);border:none;border-radius:10px;}"
                               "QPushButton#PhSegment{padding:0 10px;margin:0;border:none;border-radius:8px;"
                               "background:transparent;}"
                               "QPushButton#PhSegment:checked{background:rgba(255,255,255,0.14);}")
        self._busy = False
        self._bridge = cs._Bridge(self)
        self._bridge.call.connect(lambda fn: fn())
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 16, 22, 18)
        v.setSpacing(12)
        self.seg = pw.PhSegments([("card", T("С карты памяти")), ("usb", T("По USB")), ("fits", T("Какие телефоны"))],
                                 compact=True)
        self.seg.changed.connect(self.tab)
        v.addWidget(self.seg)
        self.pages = QStackedWidget()
        v.addWidget(self.pages, 1)

        self.drive = QComboBox()
        self.drive.setMinimumWidth(ph.px(200))
        self.b_card = pw.text_button(T("Скопировать на карту"), "primary", "download")
        self.b_card.clicked.connect(self._card)
        self.pages.addWidget(self._page(CARD, (self.drive, self.b_card)))
        self.b_usb = pw.text_button(T("Установить по USB"), "primary", "smartphone")
        self.b_usb.clicked.connect(self._usb)
        self.pages.addWidget(self._page(USB, (self.b_usb,)))
        self.pages.addWidget(self._page((), (), (FITS, *("•  " + m for m in MODELS), FITS_END)))

        self.status = pw.label("", "PhSub")
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(ph.px(40))
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.status)
        self._t = QTimer(self)                                        # карту вставили, пока окно открыто
        self._t.timeout.connect(self._drives)
        self._t.start(2000)
        self._last = None
        self._drives()
        self.tab("card")

    def _page(self, steps, buttons, text=()):
        box = QWidget()
        box.setObjectName("YaPage")
        v = QVBoxLayout(box)
        v.setContentsMargins(2, 6, 8, 6)
        v.setSpacing(10)
        for s in text:
            w = pw.label(T(s), "PhBody")
            w.setWordWrap(True)
            v.addWidget(w)
        if buttons:
            h = QHBoxLayout()
            for b in buttons:
                h.addWidget(b)
            h.addStretch(1)
            v.addLayout(h)
        for i, s in enumerate(steps, 1):
            h = QHBoxLayout()
            h.setSpacing(12)
            n = pw.label(str(i), "PhMuted")
            n.setFixedWidth(ph.px(16))
            h.addWidget(n, 0, Qt.AlignmentFlag.AlignTop)
            w = pw.label(T(s), "PhBody")
            w.setWordWrap(True)
            h.addWidget(w, 1)
            v.addLayout(h)
        v.addStretch(1)
        a = QScrollArea()
        a.setWidgetResizable(True)
        a.setFrameShape(QScrollArea.Shape.NoFrame)
        a.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        a.setWidget(box)
        return a

    def tab(self, k):
        self.seg.set_current(k)
        self.pages.setCurrentIndex(("card", "usb", "fits").index(k))
        if not self._busy:
            self.status.setText("")
        if k == "usb" and not find_adb():
            self.b_usb.setText(T("Скачать adb и установить"))
            self.status.setText(T("Для установки по USB нужна программа adb. Её на компьютере нет: по кнопке ECHOES "
                                  "скачает её с сайта Google."))

    def _drives(self):
        d = cs.removable_drives()
        if [x["root"] for x in d] == self._last:
            return
        self._last = [x["root"] for x in d]
        self.drive.clear()
        for x in d:
            self.drive.addItem(cs.drive_title(x), x["root"])
        if not d:
            self.drive.addItem(T("Карты нет"))
        self._buttons()

    def _buttons(self):
        self.b_card.setEnabled(not self._busy and bool(self._last) and APK.is_file())
        self.b_usb.setEnabled(not self._busy and APK.is_file())
        if not APK.is_file():
            self.status.setText(T("Установщика нет в этой сборке ECHOES."))

    def _go(self, work):
        self._busy = True
        self._buttons()
        call = self._bridge.call

        def say(text):
            try:
                call.emit(lambda: self.status.setText(text))
            except RuntimeError:                                      # окно закрыли
                pass

        def run():
            try:
                text = work(say)
            except (UsbError, OSError, zipfile.BadZipFile) as e:
                text = T("Не получилось: {0}", e)

            def end():
                self._busy = False
                self.status.setText(text)
                self._buttons()
            try:
                call.emit(end)
            except RuntimeError:
                pass
        threading.Thread(target=run, daemon=True, name="lite-install").start()

    def _card(self):
        root = self.drive.currentData()
        if not root or self._busy:
            return
        self.status.setText(T("Копирую…"))
        self._go(lambda say: T("{0} лежит на карте. Верните её в телефон и сделайте шаги 3 и 4.", to_card(root).name))

    def _usb(self):
        if self._busy:
            return

        def work(say):
            adb = find_adb()
            if not adb:
                say(T("Скачиваю adb с сайта Google…"))
                adb = get_adb()
                if not adb:
                    raise UsbError(T("в архиве Google не нашёлся adb"))
            return usb_install(adb, say)
        self._go(work)


def open_dialog(win, tab: str = "card"):
    dlg = LiteInstall(win)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    dlg.tab(tab)
    win._lite_dlg = dlg
    try:
        import inapp
        inapp.present(win, dlg, dlg.windowTitle())
    except Exception:                                                 # noqa: BLE001
        dlg.show()
    return dlg
