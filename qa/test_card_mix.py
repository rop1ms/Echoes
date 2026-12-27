"""Переходы «Микса» для телефона (card_mix): кусочек начинается чистой A, кончается чистой B в родном темпе."""
import json
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import card_mix as cm  # noqa: E402
import card_sync as cs  # noqa: E402
import mix_engine as me  # noqa: E402

SR = 44100


def song(path, bpm, seed, sec=100, sr=SR):
    """Песня из шума и ударов: у каждого места свой звук, стык можно найти до отсчёта."""
    r = np.random.default_rng(seed)
    n = int(sec * sr)
    x = r.normal(0, .02, n)
    k = np.exp(-np.arange(int(.1 * sr)) / (.02 * sr))
    beats, t = [], .1
    while t < sec - .2:
        i = int(t * sr)
        x[i:i + len(k)] += .5 * k * np.sin(2 * np.pi * r.uniform(60, 900) * np.arange(len(k)) / sr)
        beats.append(t)
        t += 60 / bpm
    raw = (np.clip(np.repeat(x[:, None], 2, 1), -1, 1) * 32767).astype("<i2").tobytes()
    codec = ["-c:a", "libmp3lame", "-b:a", "320k"] if str(path).endswith(".mp3") else ["-c:a", "flac"]
    subprocess.run([me.ffmpeg(), "-v", "error", "-y", "-f", "s16le", "-ar", str(sr), "-ac", "2", "-i", "-", *codec,
                    str(path)], input=raw, check=True)
    return {"dur": sec, "beats": beats, "downbeats": beats[::4], "bpm": bpm, "conf": 1.0, "steady": True, "start": 0.0,
            "end": sec, "camelot": "8A", "drops": [], "mix_out": [], "energy": []}


def pcm(path):
    r = subprocess.run([me.ffmpeg(), "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                       capture_output=True, check=True)
    return np.frombuffer(r.stdout, "<f4")


def lag(a, b):
    """На сколько отсчётов b (короткий) стоит внутри a и насколько они похожи."""
    n = 1 << (len(a) + len(b)).bit_length()
    c = np.fft.irfft(np.fft.rfft(a, n) * np.conj(np.fft.rfft(b, n)), n)[:len(a) - len(b)]
    i = int(np.argmax(c))
    w = a[i:i + len(b)]
    return i, float(np.dot(w, b) / np.sqrt(np.dot(w, w) * np.dot(b, b))), float(np.sqrt(np.dot(b, b) / np.dot(w, w)))


class Clips(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cmix_"))
        self.dest = self.tmp / "card"
        pc = self.tmp / "pc"
        pc.mkdir()
        self.info, self.tracks = {}, []
        for i, (n, bpm) in enumerate((("a.mp3", 120), ("b.mp3", 124), ("c.flac", 118), ("d.flac", 121))):
            self.info[str(pc / n)] = song(pc / n, bpm, i)
            self.tracks.append({"path": str(pc / n), "title": n, "artist": "QA", "duration": 100})
        self.modes, self.specs = {}, {}
        info = self.info
        mix = types.SimpleNamespace(
            is_on=lambda s: s == "m1", album_scope=lambda n: "", mode=lambda s, a, b: self.modes.get(a["title"], "auto"),
            spec=lambda s, a, b: self.specs.get(a["title"]), info=lambda t: info[t["path"]],
            an=types.SimpleNamespace(get=lambda p: info[p]))
        self.win = types.SimpleNamespace(mix=mix, playlists={"Сет": {"mix_id": "m1", "tracks": self.tracks}})
        self.sync()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sync(self):
        known = cs.known_tracks([], self.win.playlists)
        plan = cs.make_plan(cs.select_tracks([], self.win.playlists, {"mode": "all"}), self.dest)
        self.res = cs.sync(plan, known, self.win.playlists, mix=self.win)
        return json.loads((self.dest / cm.FILE).read_text("utf-8"))["pairs"]

    def test_edges_are_the_songs_themselves(self):
        rows = json.loads((self.dest / cm.FILE).read_text("utf-8"))["pairs"]
        self.assertEqual([(r[0], r[1]) for r in rows], [("a.mp3", "b.mp3"), ("b.mp3", "c.flac"), ("c.flac", "d.flac")],
                         self.res)
        self.assertEqual([r[2][-4:] for r in rows], [".mp3", "flac", "flac"])
        for a, b, clip, t0, end, ln in rows:
            x, A, B = pcm(self.dest / clip), pcm(self.dest / a), pcm(self.dest / b)
            self.assertLess(abs(len(x) / SR - ln / 1000), .06)
            for song_x, part, at in ((A, x[int(.4 * SR):int(1.6 * SR)], t0 / 1000 + .4),
                                     (B, x[len(x) - int(1.5 * SR):len(x) - int(.4 * SR)], end / 1000 - 1.5)):
                i, r, g = lag(song_x, part)
                print(f"{a}>{b}: сдвиг {(i / SR - at) * 1000:+.1f} мс, похожесть {r:.4f}, громкость {g:.3f}")
                self.assertLess(abs(i / SR - at), .08)
                self.assertGreater(r, .95)
                self.assertLess(abs(g - 1), .03)

    def test_second_time_is_free_and_edits_remake_one(self):
        before = {f.name: f.stat().st_mtime_ns for f in (self.dest / cm.DIR).iterdir()}
        self.sync()
        self.assertEqual(self.res["mixes_new"], 0)
        self.assertEqual(before, {f.name: f.stat().st_mtime_ns for f in (self.dest / cm.DIR).iterdir()})
        self.modes["b.mp3"] = "off"
        rows = self.sync()
        self.assertEqual([r[0] for r in rows], ["a.mp3", "c.flac"])
        self.assertEqual(len([f for f in (self.dest / cm.DIR).iterdir() if f.suffix]), 2)

    def test_gap_and_empty_space(self):
        """Переход, поставленный в пустоту после конца A и до начала B."""
        import mix_core
        self.specs["a.mp3"] = {"mode": "custom", "preset": "fade", "bars": 2, "beats": 8, "out_start_sec": 103.0,
                               "in_start_sec": -3.0, "curves": mix_core.preset_curves("fade", 8, 4)}
        r = self.sync()[0]
        self.assertEqual(r[0], "a.mp3")
        self.assertLess(r[3], 97000)
        x = pcm(self.dest / r[2])
        self.assertGreater(lag(pcm(self.dest / "b.mp3"), x[len(x) - int(1.5 * SR):len(x) - int(.4 * SR)])[1], .98)
        self.modes["a.mp3"] = self.modes["b.mp3"] = self.modes["c.flac"] = "off"
        cm.build(self.win, self.dest, json.loads((self.dest / cs.MANIFEST).read_text("utf-8"))["files"])
        self.assertFalse((self.dest / cm.FILE).exists())


if __name__ == "__main__":
    unittest.main()
