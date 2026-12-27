# qr_mini.py
"""
Маленький генератор QR-кодов (ISO 18004, модель 2) — без библиотек: для кода привязки телефона.

matrix("ТЕКСТ") → список строк из 0/1 (1 — чёрный модуль), без белых полей. Уровень коррекции M, версии 1–20.
Режим выбирается сам: буквенно-цифровой (заглавные латинские, цифры, « $%*+-./:») или байты UTF-8.
"""
from __future__ import annotations

ALNUM = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
# уровень M: (байт коррекции на блок, блоков 1-й группы, байт данных в них, блоков 2-й группы, байт данных в них)
BLOCKS = [None, (10, 1, 16, 0, 0), (16, 1, 28, 0, 0), (26, 1, 44, 0, 0), (18, 2, 32, 0, 0), (24, 2, 43, 0, 0),
          (16, 4, 27, 0, 0), (18, 4, 31, 0, 0), (22, 2, 38, 2, 39), (22, 3, 36, 2, 37), (26, 4, 43, 1, 44),
          (30, 1, 50, 4, 51), (22, 6, 36, 2, 37), (22, 8, 37, 1, 38), (24, 4, 40, 5, 41), (24, 5, 41, 5, 42),
          (28, 7, 45, 3, 46), (28, 10, 46, 1, 47), (26, 9, 43, 4, 44), (26, 3, 44, 11, 45), (26, 3, 41, 13, 42)]
ALIGN = [None, [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34], [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50],
         [6, 30, 54], [6, 32, 58], [6, 34, 62], [6, 26, 46, 66], [6, 26, 48, 70], [6, 26, 50, 74], [6, 30, 54, 78],
         [6, 30, 56, 82], [6, 30, 58, 86], [6, 34, 62, 90]]

EXP, LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    EXP[_i], LOG[_x] = _x, _i
    _x <<= 1
    if _x & 256:
        _x ^= 0x11D
for _i in range(255, 512):
    EXP[_i] = EXP[_i - 255]


def _rs(data, n) -> list:
    gen = [1]
    for i in range(n):
        nxt = gen + [0]
        for j, g in enumerate(gen):
            if g:
                nxt[j + 1] ^= EXP[LOG[g] + i]
        gen = nxt
    rem = list(data) + [0] * n
    for i in range(len(data)):
        c = rem[i]
        if c:
            for j, g in enumerate(gen):
                if g:
                    rem[i + j] ^= EXP[LOG[g] + LOG[c]]
    return rem[len(data):]


def _bits(text):
    alnum = all(ch in ALNUM for ch in text)
    raw = text.encode("utf-8")
    for v in range(1, len(BLOCKS)):
        ec, b1, d1, b2, d2 = BLOCKS[v]
        cap = b1 * d1 + b2 * d2
        out = []

        def put(val, n):
            out.extend((val >> i) & 1 for i in range(n - 1, -1, -1))
        if alnum:
            put(2, 4)
            put(len(text), 9 if v < 10 else 11)
            for i in range(0, len(text) - 1, 2):
                put(ALNUM.index(text[i]) * 45 + ALNUM.index(text[i + 1]), 11)
            if len(text) % 2:
                put(ALNUM.index(text[-1]), 6)
        else:
            put(4, 4)
            put(len(raw), 8 if v < 10 else 16)
            for b in raw:
                put(b, 8)
        if len(out) > cap * 8:
            continue
        out += [0] * min(4, cap * 8 - len(out))
        out += [0] * (-len(out) % 8)
        data = [int("".join(map(str, out[i:i + 8])), 2) for i in range(0, len(out), 8)]
        pad = (0xEC, 0x11)
        n0 = len(data)
        data += [pad[(i - n0) % 2] for i in range(n0, cap)]
        return v, data
    raise ValueError("слишком длинный текст для QR")


def _bch(val, gen, n):
    """val с приписанным остатком BCH."""
    r = val << n
    top = gen.bit_length()
    while r.bit_length() >= top:
        r ^= gen << (r.bit_length() - top)
    return (val << n) | r


MASKS = [lambda y, x: (y + x) % 2, lambda y, x: y % 2, lambda y, x: x % 3, lambda y, x: (y + x) % 3,
         lambda y, x: (y // 2 + x // 3) % 2, lambda y, x: y * x % 2 + y * x % 3,
         lambda y, x: (y * x % 2 + y * x % 3) % 2, lambda y, x: ((y + x) % 2 + y * x % 3) % 2]


def _penalty(m) -> int:
    n, p = len(m), 0
    for rows in (m, [list(c) for c in zip(*m)]):
        for r in rows:
            run = 1
            for i in range(1, n + 1):
                if i < n and r[i] == r[i - 1]:
                    run += 1
                else:
                    p += run - 2 if run >= 5 else 0
                    run = 1
            s = "".join(map(str, r))
            for pat in ("10111010000", "00001011101"):
                i = s.find(pat)
                while i >= 0:
                    p += 40
                    i = s.find(pat, i + 1)
    for y in range(n - 1):
        for x in range(n - 1):
            p += 3 if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1] else 0
    dark = sum(map(sum, m)) * 100 / (n * n)
    return p + int(abs(dark - 50) // 5) * 10


def matrix(text: str) -> list:
    v, data = _bits(text)
    ec, b1, d1, b2, d2 = BLOCKS[v]
    blocks, k = [], 0
    for size in [d1] * b1 + [d2] * b2:
        blocks.append(data[k:k + size])
        k += size
    codes = [_rs(b, ec) for b in blocks]
    seq = [b[i] for i in range(max(map(len, blocks))) for b in blocks if i < len(b)]
    seq += [c[i] for i in range(ec) for c in codes]
    stream = [(b >> i) & 1 for b in seq for i in range(7, -1, -1)]

    n = 17 + 4 * v
    m = [[0] * n for _ in range(n)]
    fixed = [[False] * n for _ in range(n)]

    def put(y, x, val):
        if 0 <= y < n and 0 <= x < n:
            m[y][x], fixed[y][x] = int(val), True
    for cy, cx in ((3, 3), (3, n - 4), (n - 4, 3)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                put(cy + dy, cx + dx, max(abs(dy), abs(dx)) in (0, 1, 3))
    for a in ALIGN[v]:
        for b in ALIGN[v]:
            if (a, b) in ((6, 6), (6, n - 7), (n - 7, 6)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(a + dy, b + dx, max(abs(dy), abs(dx)) != 1)
    for i in range(8, n - 8):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    if v >= 7:
        ver = _bch(v, 0x1F25, 12)
        for i in range(18):
            put(i // 3, n - 11 + i % 3, (ver >> i) & 1)
            put(n - 11 + i % 3, i // 3, (ver >> i) & 1)

    def fmt(mask):
        f = _bch(0b00 << 3 | mask, 0x537, 10) ^ 0x5412         # 00 — уровень M
        for i in range(15):
            b = (f >> i) & 1
            put(i if i < 6 else i + 1 if i < 8 else n - 15 + i, 8, b)
            put(8, n - 1 - i if i < 8 else 7 if i == 8 else 14 - i, b)
        put(n - 8, 8, 1)
    fmt(0)
    path, x, up = [], n - 1, True
    while x > 0:
        x -= x == 6
        for y in (range(n - 1, -1, -1) if up else range(n)):
            path += [(y, c) for c in (x, x - 1) if not fixed[y][c]]
        up = not up
        x -= 2
    best = None
    for k, mask in enumerate(MASKS):
        for i, (y, x) in enumerate(path):
            bit = stream[i] if i < len(stream) else 0
            m[y][x] = bit ^ (mask(y, x) == 0)
        fmt(k)
        p = _penalty(m)
        if best is None or p < best[0]:
            best = (p, [r[:] for r in m])
    return best[1]


def pixmap(text: str, size: int = 240):
    """QPixmap с белыми полями в 4 модуля; модуль — целое число точек, чтобы код был резким."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor, QPainter, QPixmap
    m = matrix(text)
    k = max(2, size // (len(m) + 8))
    side = (len(m) + 8) * k
    pm = QPixmap(side, side)
    pm.fill(Qt.GlobalColor.white)
    p = QPainter(pm)
    for y, row in enumerate(m):
        for x, v in enumerate(row):
            if v:
                p.fillRect((x + 4) * k, (y + 4) * k, k, k, QColor("#000000"))
    p.end()
    return pm
