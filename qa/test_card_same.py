"""Синхронизация с картой: то, что там уже есть, второй раз не копируется — и обратная дорога с телефона."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import card_back as cb  # noqa: E402
import card_id  # noqa: E402
import card_sync as cs  # noqa: E402
import data_home  # noqa: E402
import mix_engine as me  # noqa: E402


def make(path, f=440, sec=3, sr=44100, bits=16):
    path.parent.mkdir(parents=True, exist_ok=True)
    c = {".mp3": ["-c:a", "libmp3lame", "-b:a", "128k"], ".m4a": ["-c:a", "aac"],
         ".wav": ["-c:a", "pcm_s16le"]}.get(path.suffix, ["-c:a", "flac", "-sample_fmt", "s32" if bits > 16 else "s16"])
    subprocess.run([me.ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=f={f}:d={sec}:r={sr}", "-ac", "2", *c,
                    str(path)], check=True)
    return str(path)


def trk(path, title, artist="QA", dur=3):
    return {"path": path, "title": title, "artist": artist, "album": "", "genre": "", "duration": dur, "cover": ""}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="same_"))
        self.pc, self.dest = self.tmp / "pc", self.tmp / "card"
        self.lib, self.pls = [], {}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self, mx="16", **k):
        return cs.make_plan(cs.select_tracks(self.lib, self.pls, {"mode": "all"}), self.dest, mx=mx, **k)

    def sync(self, **k):
        p = self.plan(**k)
        r = cs.sync(p, cs.known_tracks(self.lib, self.pls), self.pls, down="16" in k.get("mx", "16"))
        self.assertFalse(r["failed"], r)
        return p, r

    def card(self):
        return sorted(cs.card_files(self.dest))

    def index(self):
        return json.loads((self.dest / cs.INDEX).read_text("utf-8"))


class Same(Base):
    def test_signature_ignores_tags_and_cover(self):
        for x in (".mp3", ".flac", ".m4a", ".wav"):
            p = Path(make(self.pc / f"a{x}"))
            s = card_id.audio_sig(p)
            self.assertTrue(s, x)
            if x != ".wav":
                self.assertTrue(cs.write_tags(str(p), trk(str(p), "Новое имя" * 40), b"\xff\xd8" + os.urandom(90000)), x)
                self.assertEqual(card_id.audio_sig(p), s, x)
            self.assertNotEqual(card_id.audio_sig(make(self.pc / f"b{x}", 500)), s, x)

    def test_flac_copied_before_the_mark_is_not_copied_again(self):
        """Ошибка, с которой всё началось: опись без пометки «16» — и все FLAC ехали на карту заново."""
        self.lib = [trk(make(self.pc / "a.flac"), "Aa"), trk(make(self.pc / "b.flac", 500), "Bb")]
        self.sync()
        m = json.loads((self.dest / cs.MANIFEST).read_text("utf-8"))
        for e in m["files"].values():
            e.pop("mx"), e.pop("au")
        (self.dest / cs.MANIFEST).write_text(json.dumps(m), "utf-8")
        self.assertEqual(self.plan().copy, [])
        self.assertEqual(self.plan(mx="16dc").copy, [])

    def test_flac_put_on_the_card_by_hand_is_recognised(self):
        """На карте вместо MP3 уже лежит FLAC (без описи), на ПК трек теперь тоже FLAC — или всё ещё MP3."""
        old = make(self.pc / "old.mp3")
        self.lib = [trk(old, "Song One")]
        self.sync()
        flac = make(self.pc / "Song One - QA.flac")
        (self.dest / "old.mp3").unlink()
        shutil.copy2(flac, self.dest / "Song One.flac")
        cs.write_tags(str(self.dest / "Song One.flac"), trk("", "Song One"), None)
        self.assertEqual(self.plan().copy, [])                            # на ПК MP3: худшее вместо лучшего не кладём
        self.lib = [trk(flac, "Song One")]
        self.pls = {"Дорога": {"tracks": [dict(self.lib[0])]}}
        p, r = self.sync()
        self.assertEqual((p.copy, self.card()), ([], ["Song One.flac"]))
        self.assertEqual(self.index()["playlists"], [{"n": "Дорога", "f": ["Song One.flac"]}])
        self.assertEqual(self.plan().copy, [])

    def test_mp3_becomes_flac_once(self):
        self.lib = [trk(make(self.pc / "one.mp3"), "Song One")]
        self.sync()
        self.lib = [trk(make(self.pc / "one.flac"), "Song One")]
        p, r = self.sync()
        self.assertEqual((r["copied"], r["replaced"], self.card()), (1, 1, ["one.flac"]))
        self.assertEqual(self.plan().copy, [])

    def test_mp3_and_its_flac_make_one_file(self):
        a, b = trk(make(self.pc / "one.mp3"), "Song One"), trk(make(self.pc / "x" / "one.flac"), "Song One")
        self.lib = [a, b]
        self.pls = {"Старый": {"tracks": [a]}, "Новый": {"tracks": [b]}}
        self.sync()
        self.assertEqual(self.card(), ["one.flac"])
        self.assertEqual([x["f"] for x in self.index()["playlists"]], [["one.flac"], ["one.flac"]])
        self.assertEqual(self.plan(prune=True).remove, [])

    def test_versions_and_lengths_stay_apart(self):
        self.lib = [trk(make(self.pc / "1.mp3", 300), "Song"), trk(make(self.pc / "2.mp3", 310), "Song (slowed)"),
                    trk(make(self.pc / "3.mp3", 320, 9), "Song", dur=9), trk(make(self.pc / "4.mp3", 330), "Song", "Other"),
                    trk(make(self.pc / "5.mp3", 340), "_", "MZLFF"), trk(make(self.pc / "6.mp3", 350), "_", "MZLFF")]
        self.assertEqual(len(self.plan().copy), 6)

    def test_moved_renamed_and_retagged(self):
        a = make(self.pc / "a.mp3")
        self.lib = [trk(a, "Aa"), trk(make(self.pc / "b.flac", 500), "Bb")]
        self.sync()
        os.makedirs(self.pc / "new")
        os.replace(a, self.pc / "new" / "другое имя.mp3")
        self.lib[0]["path"] = str(self.pc / "new" / "другое имя.mp3")
        self.lib[0]["title"] = "Совсем другое"
        cs.write_tags(self.lib[1]["path"], trk("", "Bb 2"), b"\xff\xd8" + os.urandom(9000))
        p, _r = self.sync()
        self.assertEqual((p.copy, self.card()), ([], ["a.mp3", "b.flac"]))
        self.assertEqual(self.index()["tracks"]["a.mp3"]["t"], "Совсем другое")
        self.assertEqual(self.plan().copy, [])

    def test_hires_is_made_lighter_once(self):
        self.lib = [trk(make(self.pc / "h.flac", 440, 3, 96000, 24), "Hi")]
        self.sync(mx="")
        self.assertEqual(self.plan(mx="").copy, [])
        self.assertEqual([w for *_x, w in self.plan().copy], ["update"])
        self.sync()
        self.assertFalse(card_id.hires(self.dest / "h.flac"))
        self.assertEqual(self.plan().copy, [])

    def test_playlist_only_tracks_and_reasons(self):
        x = trk(make(self.pc / "x.mp3"), "Only list")
        self.pls = {"P": {"tracks": [x, trk("stream:sc:1", "Net"), trk(str(self.pc / "gone.mp3"), "Gone")]}}
        self.assertEqual([t["title"] for t in cs.select_tracks([], self.pls, {"mode": "all"})], ["Only list"])
        why = {t["title"]: w for t, w in cs.skipped_tracks([], self.pls, {"mode": "all"})}
        self.assertIn("онлайн", why["Net"])
        self.assertIn("пропал", why["Gone"])


class Back(Base):
    def setUp(self):
        super().setUp()
        self.lib = [trk(make(self.pc / f"{n}.mp3", 300 + 40 * i), n * 3) for i, n in enumerate("abcd")]
        a, b, c, d = self.lib
        self.pls = {cs.LIKED: {"tracks": [a]}, "Дорога": {"tracks": [a, b]}, "Старый": {"tracks": [c]}}
        self.sync()
        os.environ["ECHOES_QA"] = "1"
        self.old, data_home.root = data_home.root, lambda: self.tmp
        self.saved = 0

        def save():
            self.saved += 1
        self.win = types.SimpleNamespace(playlists=self.pls, settings={}, _save_playlists=save)

    def tearDown(self):
        data_home.root = self.old
        super().tearDown()

    def phone(self, **o):
        (self.dest / cb.BACK).write_text(json.dumps({"v": 1, **o}, ensure_ascii=False), "utf-8")

    def read(self):
        return cb.read(self.dest, cs.known_tracks(self.lib, self.pls), self.pls, cb.diary_keys(cb.diary()))

    def names(self, pl):
        return [t["title"] for t in self.pls[pl]["tracks"]]

    def test_likes_and_lists_come_home(self):
        self.phone(liked=["d.mp3", "a.mp3"], playlists=[{"n": "Дорога", "f": ["a.mp3", "b.mp3", "c.mp3"]},
                                                       {"n": "С телефона", "f": ["b.mp3", "нет такого.mp3"]}])
        ch = self.read()
        self.assertEqual(ch.text(), "лайки +1, «Дорога» +1, «С телефона» +1")
        self.assertEqual(ch.lost, ["нет такого.mp3"])
        cb.apply(self.win, ch)
        self.assertEqual(self.names(cs.LIKED), ["ddd", "aaa"])
        self.assertEqual(self.names("Дорога"), ["aaa", "bbb", "ccc"])
        self.assertEqual(self.names("С телефона"), ["bbb"])
        self.assertEqual(self.saved, 1)
        cs.sync(self.plan(), cs.known_tracks(self.lib, self.pls), self.pls, back=ch)
        self.pls["Дорога"]["tracks"].pop()                                # убрали на ПК, телефон ещё не видел
        self.assertEqual(self.read().lists, 0)                            # тот же файл второй раз не разбираем

    def test_old_phone_never_removes(self):
        self.phone(liked=[], playlists=[])
        self.assertEqual(self.read().lists, 0)

    def test_removed_on_the_phone(self):
        st = self.index()["stamp"]
        minus = {"liked": ["a.mp3"], "playlists": [{"n": "Дорога", "f": ["b.mp3"]}]}
        self.phone(liked=[], playlists=[{"n": "Дорога", "f": ["a.mp3"]}], minus=minus, rev=7, stamp="другая выгрузка")
        self.assertEqual(self.read().lists, 0)
        self.phone(liked=[], playlists=[{"n": "Дорога", "f": ["a.mp3"]}], minus=minus, rev=7, stamp=st)
        ch = self.read()
        self.assertEqual(ch.text(), "лайки −1, «Дорога» −1")
        cb.apply(self.win, ch)
        self.assertEqual((self.names(cs.LIKED), self.names("Дорога")), ([], ["aaa"]))
        cs.sync(self.plan(), cs.known_tracks(self.lib, self.pls), self.pls, back=ch)
        self.assertEqual(self.index()["merged"], 7)

    def test_list_deleted_on_the_pc_does_not_return(self):
        self.phone(liked=["a.mp3"], playlists=[{"n": "Старый", "f": ["c.mp3", "d.mp3"]}])
        del self.pls["Старый"]
        self.assertEqual(self.read().lists, 0)
        self.sync()
        self.assertEqual(self.index()["gone"], ["Старый"])
        self.sync()
        self.assertEqual(self.index()["gone"], ["Старый"])

    def test_diary(self):
        t = 1798200000
        rows = [(t, 180, 200, "a.mp3"), (t + 190, 5, 200, "b.mp3"), (t + 200, 190, 200, "a.mp3"),
                (t + 90000, 40, 200, "c.mp3")]
        (self.dest / cb.DIARY).write_text("".join("%d\t%d\t%d\t%s\n" % r for r in rows) + "17982\t3", "utf-8")
        ch = self.read()
        self.assertEqual(len(ch.plays), 4)
        cb.apply(self.win, ch)
        self.assertEqual(self.win.settings["play_history"][self.lib[0]["path"]]["count"], 2)
        self.assertNotIn(self.lib[1]["path"], self.win.settings["play_history"])
        self.assertEqual(self.read().plays, [])                           # второй раз не считаем
        w = cb.evenings(cb.diary())
        self.assertEqual([len(x) for x in w], [1, 3])
        s = cb.summary(w[1])
        self.assertEqual((s["top"]["t"], s["times"], s["skips"], s["songs"], s["sec"]), ("aaa", 2, 1, 2, 375))


if __name__ == "__main__":
    unittest.main()
