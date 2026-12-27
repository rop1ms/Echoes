"""Режим «Микс»: расчёты и звук сведения. Весь звук синтетический, рендер — тем же кодом, что играет в плеере."""
import json
import math
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import mix_core as mc  # noqa: E402
import mix_engine as me  # noqa: E402

SR = 48000
TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)


def wav(name, x):
    p = str(Path(TMP.name) / name)
    x = np.atleast_2d(np.asarray(x, float))
    x = x.T if x.shape[0] == 2 else np.repeat(x.T, 2, 1)
    with wave.open(p, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    return p


def clicks(bpm, sec, f=1500.0, off=0.25, jitter=None):
    x = np.zeros(int(sec * SR)); t = off; beats = []
    n = int(0.012 * SR); k = np.sin(2 * np.pi * f * np.arange(n) / SR) * np.exp(-np.arange(n) / (0.002 * SR))
    while t < sec - 0.05:
        i = int(round(t * SR)); x[i:i + n] += 0.7 * k[:len(x[i:i + n])]; beats.append(i / SR)
        t += 60 / bpm * (1 + (jitter(t) if jitter else 0))
    return x, beats


def an(bpm, beats, dur, cam="8A", **kw):
    return dict({"bpm": bpm, "beats": beats, "downbeats": beats[::4], "conf": 1.0, "steady": True, "dur": dur, "start": 0.0,
                 "end": dur, "camelot": cam, "drops": [], "mix_out": [], "energy": []}, **kw)


def onsets(x, thr=0.12, gap=0.12):
    a = np.abs(x); idx = np.nonzero(a > thr)[0]; out = []
    for i in idx:
        if not out or i - out[-1] > gap * SR:
            out.append(int(i))
    return np.array(out) / SR


def custom(**kw):
    return dict({"mode": "custom", "preset": "fade", "bars": 2, "tempo_sync": True, "tempo_after": "return"}, **kw)


class Math(unittest.TestCase):
    def test_ratio(self):
        self.assertAlmostEqual(mc.tempo_ratio(160, 150)[0], 1.0667, 4)
        self.assertAlmostEqual(mc.tempo_ratio(170, 85)[0], 1.0, 9)
        self.assertAlmostEqual(mc.tempo_ratio(85, 170)[0], 1.0, 9)

    def test_eight_beats(self):
        _, ba = clicks(160, 40); _, bb = clicks(150, 40)
        p = mc.plan(an(160, ba, 40), an(150, bb, 40), custom(out_start_sec=ba[40], in_start_sec=bb[8]))
        self.assertAlmostEqual(p["length"], 3.0, 3)
        self.assertAlmostEqual(p["in_end"] - p["in_start"], 3.2, 3)

    def test_camelot(self):
        self.assertEqual([mc.camelot(0, True), mc.camelot(7, True), mc.camelot(9, False), mc.camelot(0, False)],
                         ["8B", "9B", "8A", "5A"])
        for a, b, ok in (("9B", "5A", False), ("12A", "1A", True), ("8A", "8B", True), ("8A", "9B", False), ("3B", "4B", True)):
            self.assertEqual(mc.keys_match(a, b), ok, (a, b))

    def test_auto_rules(self):
        _, ba = clicks(160, 200); _, bb = clicks(150, 200); _, bc = clicks(125, 200)
        a = an(160, ba, 200)
        self.assertEqual(mc.auto_choice(a, an(150, bb, 200, drops=[{"t": bb[64], "score": .9}])), ("drop", 4))
        self.assertEqual(mc.auto_choice(a, an(150, bb, 200, "9A")), ("blend", 8))
        self.assertEqual(mc.auto_choice(a, an(150, bb, 200, "2B")), ("rise", 4))
        self.assertEqual(mc.auto_choice(a, an(125, bc, 200)), ("fade", 2))
        self.assertEqual(mc.auto_choice(a, an(125, bc, 200, energy=[-10] * 200)), ("cut", 0))
        self.assertEqual(mc.auto_choice(a, an(0, [], 200)), ("fade", -1))
        for b in (an(150, bb, 200, drops=[{"t": bb[64], "score": .9}]), an(150, bb, 200), an(125, bc, 200), an(0, [], 200)):
            p = mc.plan(a, b)
            self.assertGreaterEqual(p["out_start"], 0.6 * 200 - .1)
            self.assertLessEqual(p["out_end"], 200.01)

    def test_short_track_and_order(self):
        _, ba = clicks(160, 14); _, bb = clicks(150, 200)
        a = an(160, ba, 14)
        p = mc.plan(a, an(150, bb, 200))
        self.assertTrue(p is None or (p["out_start"] >= 14 * .6 - .1 and p["length"] < 6))
        o = mc.smart_order([{"bpm": 160, "camelot": "8A"}, {"bpm": 90, "camelot": "2B"}, {"bpm": 158, "camelot": "8A"},
                            {"bpm": 92, "camelot": "3B"}, {"bpm": 154, "camelot": "9A"}])
        self.assertEqual(o[:3], [0, 2, 4]); self.assertEqual(sorted(o), list(range(5)))

    def test_spec_roundtrip(self):
        _, ba = clicks(160, 60); _, bb = clicks(150, 60)
        a, b = an(160, ba, 60), an(150, bb, 60)
        p = mc.plan(a, b, custom(preset="drop", bars=4, out_start_sec=ba[80], in_start_sec=bb[16]))
        q = mc.plan(a, b, json.loads(json.dumps(mc.spec_from_plan(p))))
        for k in ("out_start", "in_start", "length", "out_end", "in_end", "curves"):
            (self.assertAlmostEqual if isinstance(p[k], float) else self.assertEqual)(p[k], q[k], **({"places": 3} if isinstance(p[k], float) else {}))


class Edges(unittest.TestCase):
    """Края перехода: с Ctrl — любое место, без Ctrl — доли; треки друг относительно друга не едут."""

    def setUp(self):
        self.a = an(160, (np.arange(400) * .375 + .1).tolist(), 150.1); self.b = an(150, (np.arange(400) * .4 + .2).tolist(), 160.2)
        ga, gb = mc.grid_of(self.a), mc.grid_of(self.b)
        self.p = mc.plan(self.a, self.b, custom(preset="fade", bars=4, out_start_sec=ga.time(200), in_start_sec=gb.time(40)))
        self.ga, self.gb = ga, gb

    def go(self, side, o, free, **kw):
        s = custom(preset="fade", **mc.move_edge(self.a, self.b, dict(self.p, **kw), side, o, free))
        return mc.plan(self.a, self.b, s), s

    def test_free_end_inside_beat(self):
        q, s = self.go("end", 5.0 * .375 + .13, True)          # 5,35 бита
        self.assertAlmostEqual(q["length"], 5 * .375 + .13, 3)
        self.assertAlmostEqual(q["out_start"], self.p["out_start"], 6); self.assertAlmostEqual(q["in_start"], self.p["in_start"], 6)
        self.assertAlmostEqual(mc.spec_from_plan(q)["beats"], s["beats"], 3)
        self.assertAlmostEqual(self.gb.index(q["in_end"]) - 40, s["beats"], 2)       # биты B идут за битами A до самого края

    def test_free_start_keeps_end_and_alignment(self):
        q, s = self.go("start", 1.0, True)
        self.assertAlmostEqual(q["out_start"] + q["length"], self.p["out_start"] + self.p["length"], 3)
        self.assertAlmostEqual(self.ga.index(q["out_start"]) - 200, self.gb.index(q["in_start"]) - 40, 2)
        self.assertAlmostEqual(q["out_start"], self.p["out_start"] + 1.0, 3)

    def test_snap_and_limits(self):
        q, s = self.go("end", 5.35 * .375, False); self.assertEqual(s["beats"], 5)
        q, s = self.go("end", 7.6 * .375, False); self.assertEqual(s["beats"], 8)
        q, s = self.go("end", -5, True); self.assertAlmostEqual(q["beats"], mc.MIN_BEATS, 3)
        q, s = self.go("start", -500, True); self.assertGreaterEqual(q["in_start"], -mc.GAP); self.assertGreaterEqual(q["out_start"], 0)
        self.assertAlmostEqual(self.ga.index(q["out_start"]) - 200, self.gb.index(q["in_start"]) - 40, 1)
        q, s = self.go("end", 500, True); self.assertLessEqual(q["out_end"], self.a["dur"] + mc.GAP + .01)

    def test_without_grids(self):
        a = dict(self.a, conf=0, beats=[]); b = dict(self.b, conf=0, beats=[])
        p = mc.plan(a, b, custom(preset="fade", bars=2, out_start_sec=100, in_start_sec=5))
        s = mc.move_edge(a, b, p, "start", 1.234, True)
        self.assertAlmostEqual(s["out_start_sec"], 101.234, 3); self.assertAlmostEqual(s["in_start_sec"], 6.234, 3)
        q = mc.plan(a, b, custom(preset="fade", **s)); self.assertAlmostEqual(q["length"], p["length"] - 1.234, 3)


class Sound(unittest.TestCase):
    @staticmethod
    def flat(both=True):
        return {f"{c}_{d}": [] for d in "ab" for c in mc.CURVES}

    def side(self, pa, pb, p, keep):
        """Рендер, где слышна только одна дека перехода."""
        q = dict(p, curves=dict(self.flat(), **{f"volume_{'b' if keep == 'a' else 'a'}": [[0, 0], [1, 0]]}))
        return me.render_pair(pa, pb, q, before=0.0, after=0.0)[:, 0]

    def beats_match(self, jitter=None, steady=True):
        xa, ba = clicks(160, 45, jitter=jitter); xb, bb = clicks(150, 45, 900)
        pa, pb = wav("ca.wav", xa), wav("cb.wav", xb)
        a, b = an(160, ba, 45, steady=steady), an(150, bb, 45)
        p = mc.plan(a, b, custom(bars=8, out_start_sec=ba[40], in_start_sec=bb[8]))
        self.assertTrue(p["sync"])
        oa, ob = onsets(self.side(pa, pb, p, "a")), onsets(self.side(pa, pb, p, "b"), .05)
        want = np.array([t - ba[40] for t in ba[41:71]])
        ea = [np.min(np.abs(oa - t)) for t in want]; eb = [np.min(np.abs(ob - t)) for t in want]
        print(f"\n  клики A ±{max(ea)*1000:.1f} мс, B ±{max(eb)*1000:.1f} мс (8 тактов)")
        self.assertLess(max(ea), .002); self.assertLess(max(eb), .010)

    def test_beats_160_150(self):
        self.beats_match()

    def test_beats_live_tempo(self):
        self.beats_match(lambda t: .02 * math.sin(t / 3), False)

    def test_drop_on_downbeat(self):
        xa, ba = clicks(160, 45); _, bb = clicks(150, 45)
        xb = np.zeros(int(45 * SR)); d = int(bb[32] * SR)
        xb[d:] = .5 * np.sin(2 * np.pi * 70 * np.arange(len(xb) - d) / SR)
        pa, pb = wav("da.wav", xa * .5), wav("db.wav", xb)
        p = mc.plan(an(160, ba, 45), an(150, bb, 45), custom(preset="drop", bars=4, out_start_sec=ba[48], in_start_sec=bb[16]))
        self.assertAlmostEqual(p["in_end"], bb[32], 3); self.assertAlmostEqual(p["out_end"], ba[64], 3)
        x = me.render_pair(pa, pb, p, before=0.0, after=3.0)[:, 0]
        k = int(p["length"] * SR); env = np.convolve(np.abs(x), np.ones(240) / 240, "same")
        at = np.nonzero(env[k - 9600:] > .08)[0][0] - 9600
        print(f"\n  дроп: {at / 48:+.1f} мс от первой доли")
        self.assertLess(abs(at) / 48, 10)
        last = x[k - int(.8 * 60 / 160 * SR):k - 960]
        self.assertLess(np.sqrt(np.mean(last ** 2)), .03, "перед дропом должна быть яма")

    def test_fade_is_even(self):
        r = np.random.default_rng(1)
        pa, pb = (wav(n, r.normal(0, .12, (2, 30 * SR))) for n in ("na.wav", "nb.wav"))
        p = mc.plan(an(0, [], 30), an(0, [], 30))
        self.assertEqual((p["preset"], p["length"]), ("fade", 4.0))
        x = me.render_pair(pa, pb, p, 3, 3)
        lv = [20 * np.log10(np.sqrt(np.mean(x[i:i + 24000] ** 2))) for i in range(0, len(x) - 24000, 12000)]
        print(f"\n  Fade: {min(lv):.2f}…{max(lv):.2f} дБ")
        self.assertLess(max(lv) - min(lv), 1.0)

    def test_peaks_nan_and_clicks(self):
        from scipy.signal import resample_poly
        r = np.random.default_rng(2); t = np.arange(40 * SR) / SR
        _, ba = clicks(160, 40); _, bb = clicks(150, 40)
        loud = np.sign(np.sin(2 * np.pi * 55 * t)) * .7 + r.normal(0, .3, len(t))
        pa, pb = wav("la.wav", loud), wav("lb.wav", loud[::-1])
        sa, sb = wav("sa.wav", .3 * np.sin(2 * np.pi * 220 * t)), wav("sb.wav", .3 * np.sin(2 * np.pi * 330 * t))
        for name in mc.PRESETS:
            p = mc.plan(an(160, ba, 40), an(150, bb, 40), custom(preset=name, bars=0 if name == "cut" else 4, out_start_sec=ba[40], in_start_sec=bb[8]))
            x = me.render_pair(pa, pb, p, 1, 1)
            self.assertTrue(np.isfinite(x).all())
            tp = np.abs(resample_poly(x.astype(float), 8, 1, axis=0)).max()
            y = me.render_pair(sa, sb, p, 1, 9 if name != "cut" else 1)[:, 0]     # синус: скачок виден по второй разности
            jump = np.abs(np.diff(y, 2))[200:-200].max()
            print(f"\n  {name}: пик {20 * math.log10(tp):.2f} dBTP, скачок {jump:.4f}", end="")
            self.assertLess(20 * math.log10(tp), -1.0)
            self.assertLess(jump, .006, name)

    def test_free_length(self):
        """Края посреди бита: биты совпадают, щелчка нет, громкость не выше предела."""
        xa, ba = clicks(160, 45); xb, bb = clicks(150, 45, 900); t = np.arange(45 * SR) / SR
        pa, pb = wav("fa.wav", xa), wav("fb.wav", xb)
        sa, sb = wav("fsa.wav", .3 * np.sin(2 * np.pi * 220 * t)), wav("fsb.wav", .3 * np.sin(2 * np.pi * 330 * t))
        a, b = an(160, ba, 45), an(150, bb, 45)
        for n in (.25, 1.4, 13.37):
            p = mc.plan(a, b, custom(out_start_sec=ba[40] + .13, in_start_sec=bb[8] + .13 * 160 / 150, beats=n))
            self.assertAlmostEqual(p["length"], n * .375, 3)
            y = me.render_pair(sa, sb, p, 1, 3)[:, 0]
            jump = np.abs(np.diff(y, 2))[200:-200].max(); self.assertLess(jump, .006, n)
            err = 0
            if n > 2:
                k = [t - p["out_start"] for t in ba[41:41 + int(n) - 1]]
                oa, ob = onsets(self.side(pa, pb, p, "a")), onsets(self.side(pa, pb, p, "b"), .05)
                err = max(max(np.min(np.abs(oa - t)), np.min(np.abs(ob - t))) for t in k); self.assertLess(err, .010)
            print(f"\n  свободная длина {n} бита: скачок {jump:.4f}, биты ±{err * 1000:.1f} мс", end="")

    def test_empty_space(self):
        """Переход в пустоте: до начала B и после конца A — ровно столько тишины, сколько поставили."""
        t = np.arange(20 * SR) / SR
        pa, pb = wav("ea.wav", .3 * np.sin(2 * np.pi * 220 * t[:10 * SR])), wav("eb.wav", .3 * np.sin(2 * np.pi * 330 * t))
        a, b = an(160, (np.arange(27) * .375).tolist(), 10.0), an(150, (np.arange(50) * .4).tolist(), 20.0)

        def loud(x):                                           # громкие отрезки, с
            e = np.abs(x[:len(x) // 240 * 240, 0].reshape(-1, 240)).max(1) > .03; d = np.diff(np.r_[0, e.astype(int), 0])
            return [(i / 200, k / 200) for i, k in zip(np.nonzero(d > 0)[0], np.nonzero(d < 0)[0])]
        flat = {"volume_b": [[0, 1], [1, 1]]}
        for sync in (False, True):                             # B начинается через 2 с после старта перехода
            r = 160 / 150 if sync else 1.0
            p = mc.plan(a, b, custom(out_start_sec=4.0, in_start_sec=-2.0 / r, beats=4, tempo_sync=sync, curves={"volume_a": [[0, 1], [.5, 0], [1, 0]]}))
            s = loud(me.render_pair(pa, pb, p, 1, 3))
            want = 1 + p["warp"].out(0.0)
            print(f"\n  B после тишины: {s[1][0]:.3f} с (ждали {want:.3f}, подгонка темпа {sync})", end="")
            self.assertEqual(len(s), 2); self.assertLess(abs(s[1][0] - want), .06 if sync else .006)
        for bars, n in ((0, None), (1, 2.5)):                  # переход через 3 с после конца A: Cut и обычный
            p = mc.plan(a, b, custom(preset="cut" if not bars else "fade", bars=bars, out_start_sec=13.0, in_start_sec=1.0, tempo_sync=False,
                                     curves=flat, **({"beats": n} if n else {})))
            self.assertEqual(p["out_start"], 13.0); self.assertTrue(p["gap"])
            m = me.Mixer(); m.jump(pa, mc.Warp(7.0), 1, .001); m.next(pb, p); s = loud(m.render(9)); m.close()
            print(f"\n  после конца A: тишина {s[0][1]:.3f}…{s[1][0]:.3f} с", end="")
            self.assertLess(abs(s[0][1] - 3), .02); self.assertLess(abs(s[1][0] - 6), .02)
            self.assertGreater(len(me.render_pair(pa, pb, p, 1, 1)), 4 * SR)      # «Прослушать» начинает там, где A ещё звучит

    def test_native_path_is_exact(self):
        r = np.random.default_rng(3)
        x = np.clip(r.normal(0, .1, (2, 12 * SR)), -.6, .6); pa = wav("e.wav", x)
        m = me.Mixer(); m.jump(pa, mc.Warp(3.0), 1.0, .001); y = m.render(5); m.close()
        with wave.open(pa) as w:
            ref = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 2) / 32768.
        self.assertLess(np.abs(y[2000:] - ref[3 * SR + 2000:3 * SR + len(y)]).max(), 1e-6)

    def test_gapless_when_off(self):
        t = np.arange(20 * SR) / SR; s = .4 * np.sin(2 * np.pi * 100 * t)
        pa, pb = wav("ga.wav", s[:10 * SR]), wav("gb.wav", s[10 * SR:])
        m = me.Mixer(); m.jump(pa, mc.Warp(5.0), 1, .001); m.next(pb, None); y = m.render(10)[:, 0]; m.close()
        self.assertLess(np.abs(y[2000:8 * SR] - s[5 * SR + 2000:13 * SR]).max(), 1e-3)

    def test_broken_file_does_not_hang(self):
        bad = str(Path(TMP.name) / "bad.mp3"); Path(bad).write_bytes(b"nope" * 100)
        xa, ba = clicks(160, 10); pa = wav("ok.wav", xa)
        m = me.Mixer(); m.jump(pa, mc.Warp(6.0), 1, .001); m.next(bad, None); y = m.render(10); m.close()
        self.assertGreater(len(y), 3.9 * SR); self.assertLess(len(y), 4.3 * SR)


if __name__ == "__main__":
    unittest.main()
