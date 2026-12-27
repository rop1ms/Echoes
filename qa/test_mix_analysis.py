"""Анализ «Микса» на синтетике с известным ответом: темп, первые доли, живой темп, дроп, тональность, правки."""
import math
import os
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import mix_analysis as ma  # noqa: E402

SR = 44100
TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)


def song(bpm, bars, drop_bar=None, root=0, live=0.0, off=0.31, major=False, seed=0):
    """Бочка (1 и 3), малый (2 и 4), хэты восьмыми, аккорды и бас; до drop_bar — без бочки и баса."""
    r = np.random.default_rng(seed)
    t, beats = off, []
    for i in range(bars * 4 + 1):
        beats.append(t); t += 60 / bpm * (1 + live * math.sin(i / 25))
    x = np.zeros(int((beats[-1] + .5) * SR))

    def put(at, s, g):
        i = int(at * SR); s = s[:max(0, len(x) - i)]; x[i:i + len(s)] += g * s
    n = np.arange(int(.22 * SR)) / SR
    kick = np.sin(2 * np.pi * (48 * n + 9 * (1 - np.exp(-n * 30)))) * np.exp(-n * 14)
    snare = r.normal(0, 1, len(n)) * np.exp(-n * 28); hat = np.diff(r.normal(0, 1, len(n) + 1)) * np.exp(-n * 90)
    third = 4 if major else 3
    chords = [(0, third, 7), (5, 9 if major else 8, 12), (7, 11 if major else 10, 14), (0, third, 7)]
    for b in range(bars):
        full = drop_bar is None or b >= drop_bar
        t0, t1 = beats[b * 4], beats[b * 4 + 4]; m = np.arange(int((t1 - t0) * SR)) / SR
        env = np.minimum(1, np.minimum(m, m[::-1]) / .02)
        for s in chords[b % 4]:
            f = 261.63 * 2 ** ((root + s) / 12); put(t0, (np.sin(2 * np.pi * f * m) + .4 * np.sin(4 * np.pi * f * m)) * env, .06)
        if full:
            put(t0, np.sin(2 * np.pi * 65.4 * 2 ** ((root + chords[b % 4][0]) / 12) * m) * env, .22)
        for k in range(4):
            a, c = beats[b * 4 + k], beats[b * 4 + k + 1]
            if full and k in (0, 2):
                put(a, kick, .8 if k == 0 else .55)
            if k in (1, 3):
                put(a, snare, .25 if full else .12)
            put(a, hat, .08); put((a + c) / 2, hat, .06)
    p = str(Path(TMP.name) / f"s{bpm}{bars}{drop_bar}{root}{live}{major}.wav")
    with wave.open(p, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((np.clip(x / max(1, np.abs(x).max()), -1, 1) * 32000).astype("<i2").tobytes())
    return p, beats


def octave(a, b):
    return min(abs(a / b * m - 1) for m in (1, 2, .5))


class Analysis(unittest.TestCase):
    def check_grid(self, r, beats, ms):
        d = [min(abs(b - x) for x in r["beats"]) for b in beats[8:-8]]
        self.assertLess(np.percentile(d, 95) * 1000, ms, f"биты разошлись, медиана {np.median(d) * 1000:.1f} мс")

    def test_tempo_downbeat_drop_key(self):
        for bpm, root, major, cam in ((160, 0, False, "5A"), (150, 9, False, "8A"), (124, 7, True, "9B")):
            p, beats = song(bpm, 40, 16, root, major=major)
            r = ma.analyze(p)
            d = r["drops"][0]["t"] if r["drops"] else -1
            print(f"\n  {bpm}: {r['bpm']} conf {r['conf']} {r['camelot']} дроп {d:.3f} / {beats[64]:.3f}", end="")
            self.assertLess(octave(r["bpm"], bpm), .002)
            self.check_grid(r, beats, 10)
            self.assertGreater(r["conf"], .25)
            self.assertLess(abs(d - beats[64]), .03)
            self.assertEqual(r["camelot"], cam)

    def test_live_tempo(self):
        p, beats = song(118, 44, None, 2, live=.03)
        r = ma.analyze(p)
        print(f"\n  живой темп: {r['bpm']} steady {r['steady']} conf {r['conf']}")
        self.assertFalse(r["steady"])
        self.check_grid(r, beats, 20)

    def test_noise_has_no_grid(self):
        x = np.random.default_rng(5).normal(0, .1, SR * 40)
        p = str(Path(TMP.name) / "noise.wav")
        with wave.open(p, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes((x * 32767).astype("<i2").tobytes())
        self.assertLess(ma.analyze(p)["conf"], .25)

    def test_edits(self):
        d = {"v": 1, "bpm": 75.0, "conf": .1, "steady": True, "dur": 40, "beats": [.2 + .8 * i for i in range(48)], "camelot": "8A"}
        d["downbeats"] = d["beats"][1::4]
        e = ma.apply_edit(d, {"mult": 2})
        self.assertEqual(e["bpm"], 150); self.assertAlmostEqual(e["beats"][1] - e["beats"][0], .4)
        self.assertIn(round(d["downbeats"][0], 4), e["downbeats"])
        self.assertAlmostEqual(ma.apply_edit(d, {"shift": 1})["downbeats"][0], d["beats"][2])
        b = ma.apply_edit(d, {"bpm": 150})
        self.assertAlmostEqual(b["beats"][5] - b["beats"][4], .4, 3); self.assertIn(1.0, b["downbeats"])
        self.assertEqual(ma.apply_edit(ma.apply_edit(d, {"mult": 2}), {"mult": .5})["bpm"], 75)

    def test_store_queue_cache_cancel(self):
        root = Path(TMP.name) / "store"; ready = []
        st = ma.AnalysisStore(root, ready.append)
        p, _ = song(140, 12); bad = str(Path(TMP.name) / "bad.mp3"); Path(bad).write_bytes(b"x" * 99)
        st.request([p, bad]); self.assertEqual(st.head(p), "wait")
        t = time.time()
        while st.pending() and time.time() - t < 40:
            time.sleep(.05)
        self.assertEqual(st.head(bad), "bad"); self.assertLess(octave(st.head(p)[0], 140), .01)
        st.set_edit(p, mult=2); st2 = ma.AnalysisStore(root)
        self.assertAlmostEqual(st2.head(p)[0], st.head(p)[0]); self.assertEqual(st2.request([p]), 0)
        more = [song(130 + k, 30, root=k)[0] for k in range(3)]
        st.request(more); time.sleep(.3); st.cancel(); time.sleep(.7)
        self.assertEqual(st.pending(), 0)
        time.sleep(3.5); self.assertIsNone(st._proc, "процесс анализа должен закрыться сам")


if __name__ == "__main__":
    unittest.main()
