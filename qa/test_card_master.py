"""card_master: разбор тембра и клиппинга, копия 16/44,1 для телефона, деклиппер, поправки тембра."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import numpy as np                                                    # noqa: E402
import card_master as cm                                              # noqa: E402

FF = cm.ffmpeg()


def write(path, x, sr, fmt):
    """float [-1..1] стерео → файл через ffmpeg (fmt: s16 / s32 для 24 бит FLAC)."""
    raw = Path(path).with_suffix(".f32")
    x.astype(np.float32).tofile(raw)
    extra = ["-sample_fmt", fmt] + (["-bits_per_raw_sample", "24"] if fmt == "s32" else [])
    subprocess.run([FF, "-v", "error", "-y", "-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", str(raw), *extra,
                    "-c:a", "flac", str(path)], check=True)
    raw.unlink()


def tone(sr, sec, bass=1.0, treb=1.0, seed=1):
    rng = np.random.default_rng(seed)
    n = sr * sec
    w = rng.standard_normal(n)
    f = np.fft.rfft(w)
    hz = np.fft.rfftfreq(n, 1 / sr)
    shape = 1 / np.sqrt(np.maximum(hz, 20))                           # розовый шум
    shape[hz < 150] *= bass
    shape[hz > 4000] *= treb
    y = np.fft.irfft(f * shape, n)
    y = y / np.abs(y).max() * 0.5
    return np.stack([y, y], 1)


@unittest.skipIf(FF is None, "нет ffmpeg")
class T(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="cmtest"))
        cm.CACHE = self.d / "cache.json"

    def test_measure_tone_and_clip(self):
        a, b = self.d / "a.flac", self.d / "b.flac"
        write(a, tone(44100, 6), 44100, "s16")
        x = tone(44100, 6, bass=2.0) * 4                              # громче в 4 раза и срезано
        write(b, np.clip(x, -0.99, 0.99), 44100, "s16")
        ma, mb = cm.measure(str(a)), cm.measure(str(b))
        self.assertLess(ma["cl"], 0.1)
        self.assertGreater(mb["cl"], cm.CLIP_RATE)
        self.assertAlmostEqual(mb["b"] - ma["b"], 6.0, delta=1.0)    # бас ×2 = +6 дБ

    def test_tones_toward_median(self):
        st = {f"t{i}": {"b": -10.0, "t": -20.0} for i in range(10)}
        st["boomy"] = {"b": -4.0, "t": -20.0}
        st["dark"] = {"b": -10.0, "t": -30.0}
        got = cm.tones(st)
        self.assertEqual(got["boomy"], [-3.0, 0.0])
        self.assertEqual(got["dark"], [0.0, 3.0])
        self.assertNotIn("t0", got)
        self.assertEqual(cm.tones({"a": {"b": 0, "t": 0}}), {})     # мало треков — не с чем сравнить

    def test_master_24_96_to_16_44(self):
        src, dst = self.d / "hi.flac", self.d / "out.flac"
        write(src, tone(96000, 4), 96000, "s32")
        info = cm.probe(str(src))
        self.assertEqual((info["sr"], info["bits"]), (96000, 24))
        todo = cm.plan_for(str(src), False, info)
        self.assertTrue(todo["down"])
        self.assertTrue(cm.master(str(src), str(dst), todo))
        o = cm.probe(str(dst))
        self.assertEqual((o["sr"], o["bits"]), (44100, 16))
        self.assertEqual(cm.plan_for(str(dst), False), {"down": False, "declip": False})
        self.assertEqual(cm.plan_for(str(self.d / "x.mp3"), True), {"down": False, "declip": False})

    def test_declip_restores_peaks(self):
        src, dst = self.d / "clip.flac", self.d / "fix.flac"
        sr = 44100
        t = np.arange(sr * 4) / sr
        clean = 0.5 * np.sin(2 * np.pi * 220 * t) + 0.3 * np.sin(2 * np.pi * 331 * t)
        x = np.clip(clean * 1.6, -0.7, 0.7)
        write(src, np.stack([x, x], 1), sr, "s16")
        from mutagen.flac import FLAC
        f = FLAC(str(src))
        f["REPLAYGAIN_TRACK_GAIN"] = "-5.00 dB"
        f["REPLAYGAIN_TRACK_PEAK"] = "0.700000"
        f.save()
        st = cm.measure(str(src))
        todo = cm.plan_for(str(src), True, None, st)
        self.assertTrue(todo["declip"])
        self.assertTrue(cm.master(str(src), str(dst), todo))
        y = np.fromfile(self._pcm(dst), np.float32).reshape(-1, 2)[:, 0]
        ref = clean * 1.6 * 10 ** (-cm.DECLIP_HEADROOM / 20)
        n = min(len(y), len(ref))
        err_fixed = np.sqrt(np.mean((y[sr:n - sr] - ref[sr:n - sr]) ** 2))
        err_clip = np.sqrt(np.mean((x[sr:n - sr] * 10 ** (-cm.DECLIP_HEADROOM / 20) - ref[sr:n - sr]) ** 2))
        print(f"\nдеклиппер: ошибка формы {20*np.log10(err_fixed/np.sqrt(np.mean(ref**2))):.1f} дБ "
              f"против срезанного {20*np.log10(err_clip/np.sqrt(np.mean(ref**2))):.1f} дБ")
        self.assertLess(err_fixed, err_clip * 0.5)
        g = FLAC(str(dst))
        self.assertEqual(g["REPLAYGAIN_TRACK_GAIN"][0], "-2.00 dB")
        self.assertGreater(float(g["REPLAYGAIN_TRACK_PEAK"][0]), 0.6)

    def _pcm(self, p):
        out = self.d / "pcm.f32"
        subprocess.run([FF, "-v", "error", "-y", "-i", str(p), "-f", "f32le", "-ac", "2", str(out)], check=True)
        return out

    def test_cache(self):
        a = self.d / "a.flac"
        write(a, tone(44100, 3), 44100, "s16")
        r1 = cm.analyze_many([str(a)])
        self.assertIsNotNone(cm.cached(str(a)))
        self.assertEqual(cm.analyze_many([str(a)])[str(a)], r1[str(a)])


if __name__ == "__main__":
    unittest.main()
