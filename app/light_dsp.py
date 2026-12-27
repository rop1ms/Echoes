# light_dsp.py
"""
Две функции SciPy на одном numpy: медианный фильтр и поиск пиков.

import scipy.signal — это ~70 МБ памяти плеера до конца его работы, а анализу жанра и сцене нужны были
только они. Результат совпадает со SciPy (qa/test_light_dsp.py).
"""
from __future__ import annotations

import math

import numpy as np


def median_filter(a, size, mode: str = "reflect"):
    """scipy.ndimage.median_filter для нечётных окон по одной или нескольким осям, mode reflect/nearest."""
    a = np.asarray(a)
    size = (size,) * a.ndim if isinstance(size, int) else tuple(size)
    if any(s % 2 == 0 for s in size):
        raise ValueError("median_filter: окно должно быть нечётным")
    pad = np.pad(a, [(s // 2, s // 2) for s in size], mode={"reflect": "symmetric", "nearest": "edge"}[mode])
    n = math.prod(size)
    out = np.empty_like(a)
    step = max(1, 2_000_000 // max(1, n * math.prod(a.shape[1:])))   # кусками: окна не копируются все разом
    for i in range(0, a.shape[0], step):
        j = min(a.shape[0], i + step)
        win = np.lib.stride_tricks.sliding_window_view(pad[i:j + size[0] - 1], size)
        flat = win.reshape(win.shape[:a.ndim] + (n,))
        out[i:j] = np.partition(flat, n // 2, axis=-1)[..., n // 2]
    return out


def _local_maxima(x):
    """Середины вершин и «плато» — как scipy.signal._peak_finding_utils._local_maxima_1d."""
    n = len(x)
    if n < 3:
        return np.empty(0, np.intp)
    starts = np.flatnonzero(np.r_[True, x[1:] != x[:-1]])      # начала участков равных значений
    ends = np.r_[starts[1:], n] - 1
    v = x[starts]
    k = np.flatnonzero((v[1:-1] > v[:-2]) & (v[1:-1] > v[2:])) + 1
    return (starts[k] + ends[k]) // 2


def find_peaks(x, height=None, prominence=None, distance=None):
    """scipy.signal.find_peaks с height (число или массив), distance и prominence. Возвращает (номера, {})."""
    x = np.asarray(x, dtype=np.float64)
    peaks = _local_maxima(x)
    if height is not None:
        h = np.asarray(height)
        peaks = peaks[x[peaks] >= (h[peaks] if h.ndim else h)]
    if distance is not None:
        d = math.ceil(distance)
        keep = np.ones(len(peaks), bool)
        for j in np.argsort(x[peaks])[::-1]:                   # от самого высокого: соседи ближе d уходят
            if not keep[j]:
                continue
            k = j - 1
            while k >= 0 and peaks[j] - peaks[k] < d:
                keep[k] = False
                k -= 1
            k = j + 1
            while k < len(peaks) and peaks[k] - peaks[j] < d:
                keep[k] = False
                k += 1
        peaks = peaks[keep]
    if prominence is not None:
        keep = np.zeros(len(peaks), bool)
        for i, p in enumerate(peaks):
            higher = np.flatnonzero(x[:p] > x[p])
            lo = x[(higher[-1] if len(higher) else 0):p + 1].min()
            higher = np.flatnonzero(x[p + 1:] > x[p])
            hi = x[p:(p + 1 + higher[0] if len(higher) else len(x))].min()
            keep[i] = x[p] - max(lo, hi) >= prominence
        peaks = peaks[keep]
    return peaks, {}
