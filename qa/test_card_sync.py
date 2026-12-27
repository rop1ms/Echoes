"""«Музыка на телефон» (card_sync): медиатека → SD-карта для ECHOES Lite — план, копирование, теги, индекс."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from PyQt6.QtGui import QColor, QImage                          # noqa: E402
from PyQt6.QtWidgets import QApplication                        # noqa: E402

import card_sync as cs                                          # noqa: E402

APP = QApplication.instance() or QApplication([])
FF = shutil.which("ffmpeg")


def wait_for(cond, sec=30):
    until = time.monotonic() + sec
    while not cond() and time.monotonic() < until:
        APP.processEvents()
        time.sleep(.01)
    return cond()


def make_mp3(path, seconds=2, title="orig"):
    path.parent.mkdir(parents=True, exist_ok=True)
    if FF:
        subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=f=440:d={seconds}", "-ac", "1",
                        "-c:a", "libmp3lame", "-b:a", "64k", "-metadata", f"title={title}", str(path)],
                       check=True, capture_output=True, timeout=60)
    else:                                                       # без ffmpeg — MPEG-кадры тишины
        frame = b"\xff\xfb\x50\xc4" + b"\x00" * 413
        path.write_bytes(frame * 60)


def make_cover(path, color="#c0392b"):
    im = QImage(900, 900, QImage.Format.Format_RGB32)
    im.fill(QColor(color))
    im.save(str(path), "PNG")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="card_qa_"))
        self.src = self.tmp / "pc"
        self.dest = self.tmp / "card" / "Music" / "Echoes"
        self.cover = self.tmp / "cover.png"
        make_cover(self.cover)
        a = self.src / "a" / "Ёлка - Город.mp3"
        b = self.src / "b" / "song.mp3"
        c = self.src / "c" / "song.mp3"                          # то же имя файла, другой трек
        for p in (a, b, c):
            make_mp3(p)
        self.lib = [
            {"path": str(a), "title": "Прованс", "artist": "Ёлка", "album": "Точки расставлены", "genre": "Поп",
             "duration": 2.0, "cover": str(self.cover)},
            {"path": str(b), "title": "Song B", "artist": "Band", "album": "", "genre": "", "duration": 2.0,
             "cover": ""},
            {"path": str(c), "title": "Song C", "artist": "Other", "album": "LP", "genre": "", "duration": 2.0,
             "cover": str(self.cover)},
        ]
        self.pls = {"Мне нравится": {"tracks": [{"path": str(a)}]},
                    "Дорога": {"tracks": [{"path": str(b)}, {"path": str(c)}, {"path": str(self.src / "gone.mp3")}]}}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_sync(self, sel=None, tags=True, prune=False, cancel=None):
        tracks = cs.select_tracks(self.lib, self.pls, sel or {"mode": "all"})
        plan = cs.make_plan(tracks, self.dest, tags, prune)
        res = cs.sync(plan, cs.known_tracks(self.lib, self.pls), self.pls, tags, cancel)
        return plan, res

    def index(self):
        return json.loads((self.dest / cs.INDEX).read_text(encoding="utf-8"))


class Names(unittest.TestCase):
    def test_safe_name(self):
        self.assertEqual(cs.safe_name('a:b?c*"d.mp3'), "a_b_c__d.mp3")
        self.assertEqual(cs.safe_name("trail. "), "trail")
        self.assertLessEqual(len(cs.safe_name("x" * 300 + ".mp3")), 124)

    def test_words_and_sizes(self):
        self.assertEqual(cs.tracks_word(1), "1 трек")
        self.assertEqual(cs.tracks_word(3), "3 трека")
        self.assertEqual(cs.tracks_word(11), "11 треков")
        self.assertEqual(cs.human(1536 * 1024), "1,5 МБ")
        self.assertEqual(cs.human(500), "500 Б")


class Sync(Base):
    def test_first_sync_copies_tags_index_and_playlists(self):
        plan, res = self.run_sync()
        self.assertEqual(res["copied"], 3, res)
        self.assertFalse(res["failed"])
        names = sorted(p.name for p in self.dest.iterdir() if p.suffix == ".mp3")
        self.assertEqual(names, ["song (2).mp3", "song.mp3", "Ёлка - Город.mp3"])
        idx = self.index()
        e = idx["tracks"]["Ёлка - Город.mp3"]
        self.assertEqual((e["t"], e["a"], e["al"], e["d"]), ("Прованс", "Ёлка", "Точки расставлены", 2))
        self.assertTrue((self.dest / e["c"]).is_file())
        self.assertTrue((self.dest / cs.COVERS / ".nomedia").is_file())
        self.assertNotIn("c", idx["tracks"]["song.mp3"])           # у трека B обложки нет
        self.assertEqual(idx["liked"], ["Ёлка - Город.mp3"])
        self.assertEqual(idx["playlists"], [{"n": "Дорога", "f": ["song.mp3", "song (2).mp3"]}])
        im = QImage(str(self.dest / e["c"]))
        self.assertLessEqual(max(im.width(), im.height()), cs.COVER_INDEX_PX)
        # оригинал не тронут, копия — с тегами ID3v2.3 и обложкой
        from mutagen.id3 import ID3
        self.assertEqual(str(ID3(self.lib[0]["path"]).get("TIT2", "orig")), "orig")
        tags = ID3(self.dest / "Ёлка - Город.mp3")
        self.assertEqual(tags.version[:2], (2, 3))
        self.assertEqual(str(tags["TIT2"]), "Прованс")
        self.assertEqual(str(tags["TPE1"]), "Ёлка")
        self.assertEqual(tags["TIT2"].encoding, 1)               # UTF-16 — кириллица на старом Android
        self.assertTrue(tags.getall("APIC"))
        self.assertFalse(list(self.dest.glob("*.part")))

    def test_second_sync_copies_nothing(self):
        self.run_sync()
        plan = cs.make_plan(cs.select_tracks(self.lib, self.pls, {"mode": "all"}), self.dest)
        self.assertEqual(plan.copy, [])
        self.assertEqual(len(plan.keep), 3)
        self.assertEqual(plan.add_bytes, 0)

    def test_changed_tags_and_changed_source_are_updated(self):
        self.run_sync()
        self.lib[1]["title"] = "Song B (new name)"
        make_mp3(Path(self.lib[2]["path"]), seconds=3)
        plan = cs.make_plan(cs.select_tracks(self.lib, self.pls, {"mode": "all"}), self.dest)
        self.assertEqual([(n, w) for _t, n, w in plan.copy], [("song (2).mp3", "update")])   # название — только в индекс
        res = cs.sync(plan, cs.known_tracks(self.lib, self.pls), self.pls)
        self.assertEqual(res["updated"], 1)
        self.assertEqual(self.index()["tracks"]["song.mp3"]["t"], "Song B (new name)")

    def test_files_from_old_export_script_are_adopted(self):
        self.dest.mkdir(parents=True)
        shutil.copy2(self.lib[0]["path"], self.dest / "Ёлка - Город.mp3")       # как клал export_to_card.py
        plan = cs.make_plan(cs.select_tracks(self.lib, self.pls, {"mode": "all"}), self.dest)
        self.assertIn("Ёлка - Город.mp3", plan.keep)
        self.assertEqual(sorted(n for _t, n, _w in plan.copy), ["song (2).mp3", "song.mp3"])

    def test_pick_and_prune_remove_only_echoes_files(self):
        self.run_sync()
        (self.dest / "чужой.mp3").write_bytes(b"\xff\xfb" + b"\x00" * 20000)
        sel = {"mode": "pick", "pl": ["Дорога"]}
        keep = cs.make_plan(cs.select_tracks(self.lib, self.pls, sel), self.dest, prune=False)
        self.assertEqual(keep.stale, ["Ёлка - Город.mp3"])
        self.assertEqual(keep.remove, [])
        plan, res = self.run_sync(sel, prune=True)
        self.assertEqual(plan.remove, ["Ёлка - Город.mp3"])
        self.assertEqual(res["removed"], 1)
        left = sorted(p.name for p in self.dest.iterdir() if p.suffix == ".mp3")
        self.assertEqual(left, ["song (2).mp3", "song.mp3", "чужой.mp3"])
        self.assertFalse((self.dest / cs.COVERS / "Ёлка - Город.jpg").exists())
        self.assertEqual(self.index()["liked"], [])

    def test_pick_by_artist_and_album(self):
        got = cs.select_tracks(self.lib, self.pls, {"mode": "pick", "ar": ["ёлка"], "al": ["lp"]})
        self.assertEqual([t["title"] for t in got], ["Прованс", "Song C"])
        self.assertEqual(cs.select_tracks(self.lib, self.pls, {"mode": "pick"}), [])

    def test_tone_goes_to_index_and_mx_replans(self):
        import card_master
        old = card_master.analyze_many, card_master.tones
        a = self.lib[0]["path"]
        card_master.analyze_many = lambda ps, *_a, **_k: {p: {"b": 0, "t": 0} for p in ps}
        card_master.tones = lambda st: {a: [-1.5, 2.0]}
        try:
            tracks = cs.select_tracks(self.lib, self.pls, {"mode": "all"})
            plan = cs.make_plan(tracks, self.dest, True, False, "16")
            res = cs.sync(plan, cs.known_tracks(self.lib, self.pls), self.pls, True, None, tone=True, down=True)
        finally:
            card_master.analyze_many, card_master.tones = old
        self.assertEqual(res["toned"], 1)
        tq = {n: e.get("tq") for n, e in self.index()["tracks"].items()}
        self.assertEqual(sorted(v for v in tq.values() if v), [[-1.5, 2.0]])
        # MP3 обработка на ПК не касается: подпись пустая, смена настроек не перекопирует
        again = cs.make_plan(tracks, self.dest, True, False, "16dc")
        self.assertEqual(again.copy, [])
        # без «tone» поправки из индекса убираются
        cs.sync(cs.make_plan(tracks, self.dest), cs.known_tracks(self.lib, self.pls), self.pls, True, None)
        self.assertFalse(any(e.get("tq") for e in self.index()["tracks"].values()))

    def test_pick_single_tracks(self):
        one = self.lib[0]
        got = cs.select_tracks(self.lib, self.pls, {"mode": "pick", "tr": [cs.key(one["path"])]})
        self.assertEqual([t["path"] for t in got], [one["path"]])
        both = cs.select_tracks(self.lib, self.pls, {"mode": "pick", "tr": [one["path"]], "ar": ["ёлка"]})
        self.assertEqual(len({cs.key(t["path"]) for t in both}), len(both))   # без повторов
        self.assertIn(cs.key(one["path"]), {cs.key(t["path"]) for t in both})

    def test_cancel_leaves_no_partial_files_and_resumes(self):
        stop = threading.Event()
        stop.set()
        plan, res = self.run_sync(cancel=stop)
        self.assertTrue(res["cancelled"])
        self.assertEqual(res["copied"], 0)
        self.assertFalse(list(self.dest.glob("*.part")))
        plan, res = self.run_sync()
        self.assertEqual(res["copied"], 3)

    def test_without_tags_copy_is_byte_identical(self):
        self.run_sync(tags=False)
        a = Path(self.lib[0]["path"]).read_bytes()
        self.assertEqual((self.dest / "Ёлка - Город.mp3").read_bytes(), a)

    def test_not_enough_space(self):
        tracks = cs.select_tracks(self.lib, self.pls, {"mode": "all"})
        plan = cs.make_plan(tracks, self.dest)
        plan.free = 10
        self.assertFalse(plan.fits)


LRC = "[00:01.00]Первая строка\n[00:05.00]Вторая строка\n[00:09.00]Третья строка\n[00:13.00]Четвёртая\n"
PLAIN = "Просто текст\nбез таймингов\nвообще"


class Lyrics(Base):
    def setUp(self):
        super().setUp()
        cs._LOCAL_LYR.clear()
        self.a, self.b, self.c = (t["path"] for t in self.lib)

    def test_sources_only_synced_or_manual(self):
        Path(self.a).with_suffix(".lrc").write_text(LRC, encoding="utf-8")
        Path(self.b).with_suffix(".lrc").write_text(PLAIN, encoding="utf-8")
        cache = {self.b: {"text": PLAIN, "src": "Genius", "synced": False},
                 self.c: {"text": PLAIN, "src": "Genius · ручной поиск", "synced": False}}
        self.assertEqual(cs.track_lyrics(self.a, cache), LRC.strip())
        self.assertIsNone(cs.track_lyrics(self.b, cache))           # только без таймингов — не берём
        self.assertEqual(cs.track_lyrics(self.c, cache), PLAIN)     # выбран вручную — берём
        cache[self.b] = {"text": LRC, "src": "LRCLIB · синхронизированный", "synced": True}
        self.assertEqual(cs.track_lyrics(self.b, cache), LRC)

    def test_needs_net(self):
        now = time.time()
        self.assertTrue(cs.needs_net(self.a, {}, now))
        self.assertFalse(cs.needs_net(self.a, {self.a: {"text": PLAIN, "ts": now}}, now))
        self.assertFalse(cs.needs_net(self.a, {self.a: {"text": "", "ts": now - 3600}}, now))
        self.assertTrue(cs.needs_net(self.a, {self.a: {"text": "", "ts": now - 8 * 86400}}, now))

    def run_lyr(self, cache, net=False, fake=None, prune=False, sel=None):
        import lyrics
        saved = []
        orig, orig_online = lyrics.fetch_lyrics_ex, cs._online
        cs._online = lambda: self.online
        if fake is not None:
            lyrics.fetch_lyrics_ex = fake
        try:
            tracks = cs.select_tracks(self.lib, self.pls, sel or {"mode": "all"})
            plan = cs.make_plan(tracks, self.dest, prune=prune)
            res = cs.sync(plan, cs.known_tracks(self.lib, self.pls), self.pls, True, None, None,
                          True, cache, net, saved.extend)
        finally:
            lyrics.fetch_lyrics_ex, cs._online = orig, orig_online
        return res, saved

    online = True

    def test_offline_marks_nothing(self):
        self.online = False
        res, saved = self.run_lyr({}, net=True, fake=lambda *a: self.fail("без интернета не ищем"))
        self.assertEqual(res["offline"], 3)
        self.assertEqual(saved, [])

    def test_lrc_files_on_card(self):
        Path(self.a).with_suffix(".lrc").write_text(LRC, encoding="utf-8")
        res, _ = self.run_lyr({})
        self.assertEqual(res["lyrics"], 1)
        f = self.dest / cs.LYRICS_DIR / "Ёлка - Город.lrc"
        self.assertEqual(f.read_text(encoding="utf-8"), LRC)
        self.assertFalse((self.dest / cs.LYRICS_DIR / "song.lrc").exists())

    def test_net_search_once_and_remember(self):
        asked = []

        def fake(title, artist, token, dur, path, album):
            asked.append(title)
            if title == "Song B":
                return {"text": LRC, "source": "LRCLIB", "synced": True, "artist": "Band", "title": "Song B"}
            if title == "Song C":
                raise OSError("нет сети")
            return None
        cache = {}
        res, saved = self.run_lyr(cache, net=True, fake=fake)
        self.assertEqual(sorted(asked), ["Song B", "Song C", "Прованс"])
        self.assertEqual(res["found"], 1)
        self.assertEqual(res["lyrics"], 1)
        got = dict(saved)
        self.assertTrue(got[self.b]["synced"])
        self.assertEqual(got[self.a]["text"], "")                  # «не нашлось» — запомнено
        self.assertNotIn(self.c, got)                              # сбой сети — не запоминаем, спросим потом
        self.assertTrue((self.dest / cs.LYRICS_DIR / "song.lrc").is_file())
        asked.clear()
        cache.update(saved)
        self.run_lyr(cache, net=True, fake=fake)
        self.assertEqual(asked, ["Song C"])                        # остальные второй раз не ищем

    def test_prune_removes_lrc(self):
        Path(self.a).with_suffix(".lrc").write_text(LRC, encoding="utf-8")
        self.run_lyr({})
        self.run_lyr({}, prune=True, sel={"mode": "pick", "pl": ["Дорога"]})
        self.assertFalse((self.dest / cs.LYRICS_DIR / "Ёлка - Город.lrc").exists())

    def test_no_lyrics_list(self):
        Path(self.a).with_suffix(".lrc").write_text(LRC, encoding="utf-8")
        missing, n_net = cs.lyrics_counts(self.lib, {self.b: {"text": "", "ts": time.time()}})
        self.assertEqual([t["title"] for t in missing], ["Song B", "Song C"])
        self.assertEqual(n_net, 1)
        w = cs.NoLyrics(object(), missing)
        self.assertEqual(w.list.count(), 2)
        self.assertIn("2 трека", w.status.text())
        w.deleteLater()


class Page(Base):
    def test_page_shows_plan_for_custom_folder(self):
        cache = {}

        class Win:
            settings = {"card_sync": {"custom": str(self.dest), "lyrics_net": False}}
            library = self.lib
            playlists = self.pls

            def _lyrics_cache(self):
                return cache
        from pocket_page import PocketPage
        page = PocketPage(win=Win())
        page.build()
        self.assertTrue(wait_for(lambda: page.plan is not None))
        self.assertIn("новых 3", page.status.text())
        self.assertEqual(page.nolyr.text(), "Без текста: 3…")
        self.assertTrue(page.go.isEnabled())
        page.start()
        self.assertTrue(wait_for(lambda: not page._busy and "Готово" in page.status.text(), 60), page.status.text())
        self.assertTrue(wait_for(lambda: page.plan and not page.plan.copy and "Всё на месте" in page.summary()))
        n = next(iter(page.look.card))                                 # убрать один трек: уходит и не возвращается
        page.set_tab("card")
        page._kill([n], True)
        self.assertTrue(wait_for(lambda: page.plan and page.plan.remove == [n]))
        page.start()
        self.assertTrue(wait_for(lambda: not page._busy and not (self.dest / n).exists(), 60))
        self.assertTrue(wait_for(lambda: page.plan and not page.plan.copy and not page.plan.remove))
        self.assertEqual(len(page.look.card), 2)
        page._set_all(False)
        self.assertTrue(wait_for(lambda: page.summary() == "Ничего не выбрано."))
        self.assertFalse(page.go.isEnabled())
        page.deleteLater()


class Embedded(unittest.TestCase):
    def test_page_over_page_keeps_the_lower_one(self):
        """Окно, встроенное в панель поверх другого встроенного, прячет нижнее — но не закрывает его, а
        поиск настроек под ними не просвечивает и возвращается, когда закрыты оба."""
        import inapp
        from PyQt6.QtWidgets import QDialog, QLineEdit, QMainWindow, QWidget
        win = QMainWindow()
        win.setCentralWidget(QWidget())
        win.resize(900, 700)
        host = QWidget(win.centralWidget())
        host.resize(800, 600)
        search = QLineEdit(host)                                # «поиск настроек» под страницами
        win.show()
        old = inapp.EMBED
        inapp.EMBED = lambda content: host
        try:
            low, top = QDialog(), QDialog()
            for d in (low, top):
                d.resize(600, 500)
            inapp.Layer(win, low, "Нижняя")
            self.assertTrue(wait_for(lambda: not search.isVisible(), 5))
            inapp.Layer(win, top, "Верхняя")
            APP.processEvents()
            self.assertEqual(len(inapp._layers), 2)
            self.assertFalse(low.isVisible())
            top.hide()                                          # «Назад» на верхней
            self.assertTrue(wait_for(lambda: len(inapp._layers) == 1, 5))
            self.assertTrue(wait_for(lambda: low.isVisible(), 5))
            self.assertFalse(search.isVisible())
            low.hide()
            self.assertTrue(wait_for(lambda: not inapp._layers and search.isVisible(), 5))
        finally:
            inapp.EMBED = old
            win.close()


if __name__ == "__main__":
    unittest.main()
