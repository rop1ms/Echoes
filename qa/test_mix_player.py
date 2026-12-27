"""«Микс» в настоящем окне ECHOES: временная папка данных, синтетические треки, звуковая карта — имитация (тишина).

python qa/test_mix_player.py [play|switch|random|normal|extra] — без аргумента все сценарии подряд.
"""
import faulthandler
import json
import os
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np

WHAT = [a for a in sys.argv[1:] if not a.startswith("-")] or ["play", "switch", "random", "normal", "extra", "gap"]
_src = Path(__file__).with_name("ui_smoke.py").read_text("utf-8")
exec(compile(_src.split("win = None")[0], str(Path(__file__).with_name("ui_smoke.py")), "exec"))
faulthandler.enable()
SR = 48000
FREQ = [400, 900, 1600, 2600]
fails = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg, flush=True)
    if not cond:
        fails.append(msg)


music = audit_home / "music"
music.mkdir()
paths = []
for k, f in enumerate(FREQ):                                   # тон своей частоты + щелчки 120 BPM
    t = np.arange(14 * SR) / SR
    x = .2 * np.sin(2 * np.pi * f * t)
    n = np.arange(int(.02 * SR)) / SR
    for b in np.arange(0.0, 13.9, .5):
        i = int(b * SR)
        x[i:i + len(n)] += .3 * np.sin(2 * np.pi * 60 * n) * np.exp(-n * 200)
    p = music / f"t{k}.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((np.repeat(x[:, None], 2, 1) * 32767).astype("<i2").tobytes())
    paths.append(str(p))
lib = [{"path": p, "title": f"Трек {k}", "artist": "Тест", "album": "", "genre": "", "duration": 14.0, "cover": ""}
       for k, p in enumerate(paths)]
(data / "library.json").write_text(json.dumps(lib), encoding="utf-8")
(data / "playlists.json").write_text(json.dumps({"P": {"cover": "", "desc": "", "tracks": [dict(t) for t in lib]}}), encoding="utf-8")
_st = json.loads((data / "settings.json").read_text("utf-8"))
_st.update(own_audio_output=True, loudness_norm=False, volume=100, vinyl_pause_fx=False)
(data / "settings.json").write_text(json.dumps(_st), encoding="utf-8")

import audio_engine  # noqa: E402,F401 — первым, как в плеере: он находит VLC
import audio_native  # noqa: E402
import audio_out  # noqa: E402

mixer = audio_native.NativeMixer(open_stream=False)
audio_out.create_mixer = lambda *a, **k: mixer


class Card(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.out, self.t0, self.on = [], time.perf_counter(), True
        self.late = 0.0

    def run(self):
        buf, nxt = np.zeros(960, np.float32), time.perf_counter()
        while self.on:
            mixer.lib.na_render(mixer.handle, buf.ctypes.data, 480, 0.15, 0)
            self.out.append(buf[::2].copy())
            nxt += .01
            d = nxt - time.perf_counter()
            if d > 0:
                time.sleep(d)
            elif d < -.02:                      # настоящая карта после заминки не «догоняет» рывком
                self.late = max(self.late, -d)
                nxt = time.perf_counter()

    def halt(self):
        self.on = False
        self.join(1)

    def mark(self):
        return len(self.out)

    def tones(self, a, b=None, win=5):
        """По кускам 50 мс: уровни каждого трека."""
        x = np.concatenate(self.out[a:b])
        n = win * 480
        k = len(x) // n
        x = x[:k * n].reshape(k, n) * np.hanning(n)
        t = np.arange(n) / SR
        return np.stack([np.abs(x @ np.exp(-2j * np.pi * f * t)) * 4 / n for f in FREQ], 1)


card = Card()
card.start()
import atexit  # noqa: E402

atexit.register(card.halt)
import main  # noqa: E402

main.WindowsMediaKeyFilter.register = lambda self: None
win = main.MainWindow()
win.show()
settle(.8)
eng, mix = win.engine, win.mix
check(eng.mix_available(), "движок «Микса» доступен")
print("библиотека:", len(win.library), "плейлисты:", list(win.playlists))


def run(sec):
    end = time.perf_counter() + sec
    while time.perf_counter() < end:
        app.processEvents()
        time.sleep(.004)


def until(fn, sec=10):
    end = time.perf_counter() + sec
    while time.perf_counter() < end:
        app.processEvents()
        if fn():
            return True
        time.sleep(.004)
    return False


T = win.playlists["P"]["tracks"]
scope = mix.make_scope("P")
mix.set_on(scope, True, T)
check(until(lambda: all(isinstance(mix.an.head(p), tuple) for p in paths), 60), "треки разобраны в фоне")
print("темпы:", [mix.an.head(p) for p in paths])


def fade(out, into, bars=1, preset="fade", after="return"):
    import mix_core
    spec = {"mode": "custom", "preset": preset, "bars": bars, "out_start_sec": out, "in_start_sec": into, "tempo_sync": True,
            "tempo_after": after, "handoff": .5}
    p = mix_core.plan(mix.info(T[0]), mix.info(T[1]), spec)
    return mix_core.spec_from_plan(p)


def silent(tn):
    """Самая длинная тишина, с."""
    worst = n = 0
    for v in tn.max(1) < .05:
        n = n + 1 if v else 0
        worst = max(worst, n)
    return worst * .05


def cur():
    return win.current_index


if "play" in WHAT:
    mix.set_spec(scope, T[0], T[1], fade(4.0, 1.0))
    mix.set_mode(scope, T[1], T[2], "off")
    win._play_index(0, "P")
    check(eng.mix_active, "плейлист с «Миксом» играет через сведение")
    run(.5)
    a = card.mark()
    check(until(lambda: cur() == 1, 8), "после перехода играет второй трек")
    pos = eng.get_position()
    check(1.8 < pos < 2.4, f"позиция второго трека на середине перехода: {pos:.2f} с (ждали ≈2)")
    check(eng.duration and abs(eng.duration - 14) < .2 or until(lambda: abs(eng.duration - 14) < .2, 2), "длительность обновилась")
    run(2)
    tn = card.tones(a)
    both = int(((tn[:, 0] > .03) & (tn[:, 1] > .03)).sum())
    if not 30 <= both <= 42:
        print("УРОВНИ", len(tn), " ".join(f"{p:.2f}/{q:.2f}" for p, q in tn[:, :2]), "поз", pos, "сейчас", eng.get_position())
    check(30 <= both <= 42, f"оба трека слышны вместе {both * .05:.2f} с (переход 2 с)")
    check(silent(tn) == 0, "без тишины на переходе")
    print(f"имитация карты опаздывала до {card.late * 1000:.0f} мс")
    eng.seek(12.0)
    run(.4)
    b = card.mark()
    check(until(lambda: cur() == 2, 6), "«Выкл»: третий трек включился")
    run(1)
    tn = card.tones(b)
    both = int(((tn[:, 1] > .03) & (tn[:, 2] > .03)).sum())
    check(both <= 1 and silent(tn) <= .05, f"«Выкл» — без сведения и без паузы (вместе {both}, тишина {silent(tn):.2f} с)")

if "switch" in WHAT:
    mix.set_spec(scope, T[0], T[1], fade(6.0, 1.0, 2))
    win._play_index(0, "P")
    run(1)
    a = card.mark()
    win.next_track()
    run(.8)
    tn = card.tones(a)
    check(cur() == 1 and silent(tn) <= .1 and tn[-1, 1] > .1 and tn[-1, 0] < .01, f"«Вперёд»: быстрый переход, тишина {silent(tn):.2f} с")
    win._play_index(0, "P")
    run(.5)
    eng.seek(7.0)                                              # внутрь перехода 6…10 с
    run(1.0)
    st = eng._mx.status()
    tn = card.tones(card.mark() - 10)
    check(st["on"] and tn[-1, 0] > .03 and tn[-1, 1] > .03, f"перемотка внутрь перехода: играют оба ({tn[-1].round(2)})")
    ds, alone = [], 0
    for _ in range(40):                                        # сверяем, пока звучат оба; до вступления B сверять нечего
        run(.02)
        w = eng.mix_where()
        if not w or w["other"] < 0:
            alone += 1
            continue
        pa, pb = max(w["pos"], w["opos"]), min(w["pos"], w["opos"])     # A на 6…10 с, B на 1…5 с
        ds.append((pb - 1.0) - (pa - 6.0))
    check(len(ds) >= 10 and max(map(abs, ds)) < .02, f"треки не разъехались: {max(map(abs, ds), default=9) * 1000:.1f} мс ({len(ds)} сверок, один трек — {alone})")
    win.toggle_play()
    run(.4)
    p0 = eng.get_position()
    a = card.mark()
    run(.5)
    check(card.tones(a).max() < .001 and abs(eng.get_position() - p0) < .02 and not eng.is_playing(), "пауза посреди перехода: тишина, позиция стоит")
    win.toggle_play()
    run(.3)
    tn = card.tones(card.mark() - 10)
    check(eng.is_playing() and tn[-1].max() > .05, "продолжение после паузы")
    a = card.mark()
    win.next_track()
    run(.8)
    tn = card.tones(card.mark() - 10)
    check((tn[-1] > .03).sum() == 1, f"«Вперёд» посреди перехода: играет один трек ({tn[-1].round(2)}, индекс {cur()})")
    win._play_index(0, "P")
    run(.4)
    eng.seek(4.5)
    run(.9)
    win.queue_add([win.library[3]], next_=True)                # очередь изменилась прямо перед переходом
    check(until(lambda: str(eng.current_path) == paths[3], 12), "трек из очереди сыграл следующим")
    check(eng.mix_active, "и тоже через «Микс»")
    win.repeat_mode = 2
    win._play_index(1, "P")
    run(.3)
    eng.seek(12.5)
    a = card.mark()
    run(2.6)
    tn = card.tones(a)
    check(cur() == 1 and silent(tn[6:]) <= .05 and eng.get_position() < 3, f"повтор одного трека — сам в себя без пауз ({eng.get_position():.1f} с)")
    win.repeat_mode = 0
    eng.stop()
    t0, free = time.perf_counter(), False
    while not free and time.perf_counter() - t0 < 6:           # стоп обязан отпустить файл
        run(.1)
        try:
            os.rename(paths[1], paths[1] + ".x")
            free = True
        except PermissionError:
            pass
    check(free, f"после «Стоп» файл свободен через {time.perf_counter() - t0:.1f} с")
    win._play_index(0, "P")
    run(.3)
    eng.seek(13.0)
    run(2.5)
    check(cur() == 2 and eng.is_playing(), f"пропавший файл пропущен (индекс {cur()}, играет {eng.is_playing()})")
    os.rename(paths[1] + ".x", paths[1])

if "gap" in WHAT:
    for out, into, what in ((16.0, .5, "2 с тишины после конца первого"), (9.0, -1.5, "второй вступает через 1,5 с после начала перехода")):
        s = fade(9.0, 1.0)
        s.update(out_start_sec=out, in_start_sec=into, curves=dict(s["curves"], volume_a=[[0, 1], [.3, 0], [1, 0]], volume_b=[[0, 1], [1, 1]]))
        mix.set_spec(scope, T[0], T[1], s)
        win._play_index(0, "P")
        run(.4)
        eng.seek(7.0)
        run(.3)
        a, top = card.mark(), []
        t1 = time.perf_counter() + 14
        while time.perf_counter() < t1 and cur() == 0:
            run(.05)
            top.append(eng.get_position())
        run(1.0)
        tn = card.tones(a)
        q = np.nonzero(tn[:, 0] > .03)[0][-1], np.nonzero(tn[:, 1] > .03)[0][0]
        gap = (q[1] - q[0] - 1) * .05
        want = 2.0 if out > 14 else .9
        check(cur() == 1 and eng.mix_active and abs(gap - want) < .25, f"{what}: тишина {gap:.2f} с (ждали ≈{want})")
        check(max(top) <= 14.05 and min(top) >= 0 and eng.get_position() >= 0, f"позиция не выходит за трек ({min(top):.1f}…{max(top):.1f} с)")
        check(until(lambda: cur() == 2, 25) if out < 14 else True, "дальше список играет сам")

if "random" in WHAT:
    import random
    random.seed(7)
    for a, b in zip(T, T[1:]):
        mix.set_spec(scope, a, b, fade(4.0, 1.0, 2, random.choice(["fade", "blend", "drop", "rise"])))
    win._play_index(0, "P")
    t0 = time.perf_counter()
    for k in range(100):
        op = random.choice(["seek", "pause", "next", "prev", "seek", "queue"])
        if op == "seek":
            eng.seek(random.uniform(0, 13.5))
        elif op == "pause":
            win.toggle_play()
        elif op == "next":
            win.next_track()
        elif op == "prev":
            win.prev_track()
        elif len(win.user_queue) < 2:
            win.queue_add([win.library[random.randrange(4)]], next_=True)
        run(random.uniform(.02, .35))
        if cur() < 0 or not eng.current_path:
            win._play_index(0, "P")
    win.user_queue.clear()
    win._play_index(0, "P")
    run(1.2)
    tn = card.tones(card.mark() - 20)
    check(tn[-1, 0] > .1 and (tn[-1] > .03).sum() == 1, f"100 случайных действий за {time.perf_counter() - t0:.0f} с: играет ровно один трек {tn[-1].round(2)}")
    x = np.concatenate(card.out)
    check(np.isfinite(x).all() and np.abs(x).max() <= 1.0, f"звук без NaN и перегруза (пик {np.abs(x).max():.2f})")

if "normal" in WHAT:
    win._play_index(0, "P")
    a = card.mark()
    run(1.5)
    mix.set_on(scope, False)
    run(1.2)
    tn = card.tones(card.mark() - 10)
    check(not eng.mix_active and tn[-1, 0] > .1 and -.75 < eng.get_position() - (card.mark() - a) / 100 < .3,
          f"«Микс» выключили на ходу: обычный движок, {eng.get_position():.2f} с (карта сыграла {(card.mark() - a) / 100:.2f})")
    mix.set_on(scope, True, T)
    run(1)
    tn = card.tones(card.mark() - 10)
    check(eng.mix_active and tn[-1, 0] > .1 and (tn[-1] > .03).sum() == 1 and -1.3 < eng.get_position() - (card.mark() - a) / 100 < .3,
          f"включили на ходу: {eng.get_position():.2f} с (карта сыграла {(card.mark() - a) / 100:.2f})")
    win._play_index(2, "library")
    run(1.2)
    tn = card.tones(card.mark() - 10)
    check(not eng.mix_active and tn[-1, 2] > .1 and tn[-1, 0] < .01, "трек из коллекции играет как раньше, без «Микса»")
    from mix_store import MixStore
    mix.set_spec(scope, T[0], T[1], fade(4.0, 1.0))
    again = MixStore(mix.root)
    check(again.on(scope) and again.mode(scope, *[__import__("mix_store").entry_id(T[k]) for k in (0, 1)]) == "custom", "после перезапуска режим и переход на месте")

if "extra" in WHAT:
    import mix_editor
    import mix_extra
    from PyQt6.QtCore import QPoint, QPointF, Qt
    from PyQt6.QtTest import QTest
    sh = win._ya
    sh.open_playlist("P")
    settle(.3)
    # редактор: пресет, перетаскивание волны с привязкой, точка кривой, прослушивание, сохранение
    d = mix_editor.open_for(win, scope, T[0], T[1])
    settle(.2)
    d._preset("fade")
    d._bars(1)
    s0, v = d.spec["out_start_sec"], d.view
    y = int(v.lane("a").center().y()) + 40
    far = QPoint(int(v.x(-1.0)), y)
    QTest.mousePress(v, Qt.MouseButton.LeftButton, pos=far)
    v._drag and QTest.mouseMove(v, far + QPoint(120, 0))
    settle(.05)
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtCore import QEvent
    for dx in (60, 180):
        q = QPointF(far + QPoint(dx, 0))
        v.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, q, q, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
    QTest.mouseRelease(v, Qt.MouseButton.LeftButton, pos=far)
    s1 = d.spec["out_start_sec"]
    g = __import__("mix_core").grid_of(d.a)
    i = g.index(s1)
    check(s1 < s0 - .3 and abs(i - round(i)) < .01, f"волна тянется и липнет к биту: {s0:.2f} → {s1:.2f} с (бит {i:.2f})")
    # края перехода: Ctrl — куда угодно, без него — к битам
    ctrl, no = Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.NoModifier

    def pull(edge, dx, mod, shot=None):
        x, y = v.x(v.plan["length"] if edge == "end" else 0.0), v.lane("b").center().y()
        QTest.mousePress(v, Qt.MouseButton.LeftButton, mod, QPoint(round(x), round(y)))
        for k in (.3, .7, 1.0):
            q = QPointF(round(x) + dx * k, y)
            v.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, q, q, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, mod))
        seen = v.x(v.plan["length"] if edge == "end" else 0.0)
        if shot:
            d.grab().save(shot)
        QTest.mouseRelease(v, Qt.MouseButton.LeftButton, mod, QPoint(round(x + dx), round(y)))
        return seen - x - dx
    keep = mix_editor.copy.deepcopy(d.spec)
    p0 = dict(v.plan)
    off = pull("end", 37, ctrl, os.environ.get("SHOT"))
    p1 = dict(v.plan)
    check(abs(off) < 1.5 and p1["length"] > p0["length"] and abs(p1["beats"] - round(p1["beats"])) > .02 and p1["out_start"] == p0["out_start"],
          f"Ctrl: конец перехода встал посреди бита: {p0['beats']:g} → {p1['beats']:.2f} бита, край под мышью ({off:+.1f} px)")
    off = pull("start", 23, ctrl)
    p2 = dict(v.plan)
    check(abs(off) < 1.5 and abs(p2["out_start"] + p2["length"] - p1["out_start"] - p1["length"]) < .003
          and abs((p2["in_start"] - p2["out_start"]) - (p1["in_start"] - p1["out_start"])) < .003,
          f"Ctrl: начало сдвинуто ({p1['out_start']:.3f} → {p2['out_start']:.3f} с), конец и треки на месте ({off:+.1f} px)")
    d._save()
    from mix_store import MixStore
    st = MixStore(mix.store.file.parent).get(scope, *(__import__("mix_store").entry_id(t) for t in T[:2]))
    q2 = mix.plan(T[0], T[1], st)
    check(all(abs(q2[k] - p2[k]) < .001 for k in ("out_start", "in_start", "length")), f"после перезапуска тот же переход ({q2['length']:.3f} с)")
    d = mix_editor.open_for(win, scope, T[0], T[1])
    settle(.2)
    v = d.view
    check(abs(v.plan["length"] - p2["length"]) < .001 and "," in d.l_bars.text(), f"редактор показывает «{d.l_bars.text()}»")
    pull("end", 30, no)
    i = g.index(v.plan["out_start"] + v.plan["length"])
    check(abs(i - round(i)) < .01, f"без Ctrl край липнет к биту ({i:.2f})")
    d._bars(2)
    check(v.plan["beats"] == 8 and d.bars[2].isChecked(), "кнопка тактов возвращает ровную длину")
    d._preset("cut")
    pull("end", 60, ctrl)
    check(v.plan["length"] > .1 and d.spec["preset"] == "fade", "из Cut можно вытянуть переход")
    # пустое место: B раньше своего начала, A позже своего конца
    d.spec, d.touched = mix_editor.copy.deepcopy(keep), False
    d.spec.update(out_start_sec=round(d.a['dur'] / 2, 3), in_start_sec=1.0)   # у начала A влево тянуть некуда
    d.refresh()
    ls = []
    for _ in range(4):
        pull("start", -150, ctrl)
        ls.append(round(v.plan["in_start"], 2))
    check(ls[-1] < -1 and v.plan["length"] > 3, f"край уходит в пустоту до начала второго трека: {ls}")
    if os.environ.get("SHOT"):
        d.grab().save(os.environ["SHOT"])
    d._save()
    d = mix_editor.open_for(win, scope, T[0], T[1])
    settle(.2)
    v = d.view
    check(abs(v.plan["in_start"] - ls[-1]) < .01, f"пустота сохранилась ({v.plan['in_start']:.2f} с)")
    d.spec, d.touched = mix_editor.copy.deepcopy(keep), False
    d.refresh()
    for _ in range(4):
        x, y = 700, v.lane("a").center().y() + 60
        QTest.mousePress(v, Qt.MouseButton.LeftButton, ctrl, QPoint(x, round(y)))
        q = QPointF(x - 500, y)
        v.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, q, q, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, ctrl))
        QTest.mouseRelease(v, Qt.MouseButton.LeftButton, ctrl, QPoint(x - 500, round(y)))
    check(14 < v.plan["out_start"] <= 44, f"переход встал после конца первого трека: {v.plan['out_start']:.2f} с из 14")
    d.spec, d.touched = keep, False
    d.refresh()
    v._drag = ("pt", "a", 3)
    q = QPointF(v.x(.3 * v.plan["length"]), v._y("a", .5))
    v.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, q, q, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
    v._drag = None
    check(d.touched and abs(d.spec["curves"]["volume_a"][3][1] - .5) < .02, "точка кривой двигается")
    win._play_index(3, "P")
    run(.5)
    a = card.mark()
    d._listen()
    run(2.2)
    tn = card.tones(card.mark() - 10)
    check(tn[-1, 0] > .05 and tn[-1, 3] < .01, f"прослушивание играет, основной трек молчит {tn[-1].round(2)}")
    check(until(lambda: not d.tick.isActive(), 20), "прослушивание кончилось само")
    run(.4)
    tn = card.tones(card.mark() - 10)
    check(tn[-1, 3] > .1 and tn[-1, 1] < .01, "основной трек продолжился")
    d._save()
    check(abs(mix.spec(scope, T[0], T[1])["out_start_sec"] - s1) < 1e-3 and mix.mode(scope, T[0], T[1]) == "custom", "«Сохранить» записал переход")
    # порядок и возврат
    was = [t["path"] for t in win.playlists["P"]["tracks"]]
    trs = list(win.playlists["P"]["tracks"])
    now = eng.current_path
    mix_extra.apply_order(sh, "P", [trs[k] for k in (0, 2, 3, 1)])
    sh._mix_undo = ("P", trs)
    check(win._current_track()["path"] == now and win.current_index == 2 and eng.is_playing(), "после перестановки играет тот же трек")
    check(mix.mode(scope, T[0], T[2]) == "auto", "у новой пары — «Авто»")
    mix_extra.undo(sh, "P")
    check([t["path"] for t in win.playlists["P"]["tracks"]] == was and mix.mode(scope, T[0], T[1]) == "custom", "порядок вернулся, ручной переход тоже")
    # экспорт
    ps = mix_extra.plans(mix, scope, T)
    for ext in ("wav", "flac"):
        f = str(audit_home / f"mix.{ext}")
        job = mix_extra._Job(win, paths, ps, [1.0] * 4, f, 50.0)
        res = []
        job.end.connect(res.append)
        t0 = time.perf_counter()
        threading.Thread(target=job.run, daemon=True).start()
        until(lambda: res, 40)
        import subprocess
        from mix_engine import ffmpeg
        raw = subprocess.run([ffmpeg(), "-v", "error", "-i", f, "-f", "f32le", "-ac", "1", "-ar", "48000", "-"], capture_output=True).stdout
        x = np.frombuffer(raw, np.float32)
        full = 14 * 4 - sum((14 - p["out_end"]) + p["in_end"] for p in ps if p)
        n = 2400
        k = len(x) // n
        lv = np.abs(x[:k * n].reshape(k, n)).max(1)
        check(res == [""] and abs(len(x) / SR - full) < .1 and lv[1:-1].min() > .05,
              f"экспорт {ext}: {len(x) / SR:.1f} с (ждали {full:.1f}), без тишины, за {time.perf_counter() - t0:.1f} с")

if errors:
    check(False, f"исключения: {len(errors)}")
print(f"процесс: {time.perf_counter() - card.t0:.0f} с"); print("ПРОВАЛЕНО: " + "; ".join(fails) if fails else "ВСЁ ПРОШЛО", flush=True)
t = time.perf_counter()
card.halt()
win.close()
settle(.3)
print(f"закрылся за {time.perf_counter() - t:.1f} с", flush=True)
late = [e for e in errors if "access violation" in str(e)]
if late:
    print("FAIL обращение к закрытому звуку", flush=True)
    fails.append("закрытый звук")
import atomic_json  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402
atomic_json.flush(8.0)
sys.stdout.flush()
main._dispose_qt(QApplication.instance(), win)              # выход как у приложения: сначала окна Qt, потом Python
sys.exit(1 if fails else 0)
