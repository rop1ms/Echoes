# mix_extra.py
"""«Микс»: умный порядок плейлиста и экспорт готового микса в WAV / FLAC."""
from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget, QProgressDialog, QPushButton,
                             QVBoxLayout)

import mix_core


# ── умный порядок ─────────────────────────────────────────────────────────

class OrderDialog(QDialog):
    """Сначала показать новый порядок, менять плейлист — только по кнопке."""

    def __init__(self, win, tracks, ans, order):
        super().__init__(win)
        import mix_ui
        yt = mix_ui._yt()
        self.setObjectName("YaMixEditor")
        self.setStyleSheet("QDialog#YaMixEditor{background:#181818;}")
        self.setWindowTitle("Умный порядок")
        self.resize(560, min(640, win.height() - 40))
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 20, 24, 18)
        v.setSpacing(12)

        def cost(o):
            return sum(mix_core.pair_cost(ans[i], ans[j]) for i, j in zip(o, o[1:]))

        def fits(o):
            return sum(1 for i, j in zip(o, o[1:]) if mix_core.pair_cost(ans[i], ans[j]) < 1.0)
        old = list(range(len(tracks)))
        t = QLabel("Новый порядок")
        t.setStyleSheet("font-size:20px;font-weight:800;")
        v.addWidget(t)
        s = QLabel(f"Соседи подходят друг другу: было {fits(old)} из {len(old) - 1}, станет {fits(order)}. "
                   "Первый трек остаётся первым. Порядок можно будет вернуть.")
        s.setObjectName("YaSub")
        s.setWordWrap(True)
        v.addWidget(s)
        lst = QListWidget()
        lst.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for n, i in enumerate(order):
            a = ans[i]
            move = "" if i == n else f"   (был {i + 1})"
            tag = f"{a['bpm']:.0f} BPM  {a['camelot']}" if a.get("bpm") else "—"
            lst.addItem(f"{n + 1}.  {yt.sanitize_title(tracks[i].get('title', ''))}   ·   {tag}{move}")
        v.addWidget(lst, 1)
        h = QHBoxLayout()
        h.addStretch(1)
        no, ok = QPushButton("Отмена"), QPushButton("Применить")
        ok.setObjectName("YaYellow")
        for b, fn in ((no, self.reject), (ok, self.accept)):
            b.setMinimumHeight(40)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(fn)
            h.addWidget(b)
        ok.setEnabled(order != old and cost(order) < cost(old) - 1e-9)
        v.addLayout(h)


def smart_order(shell, name):
    win = shell.win
    pl = win.playlists.get(name)
    if not pl:
        return
    tracks = list(pl["tracks"])
    ans = [win.mix.info(t) for t in tracks]
    order = mix_core.smart_order(ans)
    if OrderDialog(win, tracks, ans, order).exec() != QDialog.DialogCode.Accepted:
        return
    apply_order(shell, name, [tracks[i] for i in order])
    shell._mix_undo = (name, tracks)
    win._toast("Порядок изменён. Вернуть — «⋯» → «Вернуть прежний порядок»")


def apply_order(shell, name, tracks):
    """Поставить треки в новом порядке; играющий трек продолжает играть и остаётся текущим."""
    win = shell.win
    pl = win.playlists[name]
    now = win._current_track() if win.queue_context == name else None
    pl["tracks"] = list(tracks)
    if now is not None:
        win.current_index = next((i for i, t in enumerate(pl["tracks"]) if t is now), win.current_index)
        if win.shuffle:
            win._build_shuffle_queue()
    (win.__dict__.get("_view_order") or {}).pop(name, None)
    (win.settings.get("sort_pl") or {}).pop(name, None)        # показать именно этот порядок, а не сортировку
    win._save_playlists()
    shell.open_playlist(name, keep_history=True)


def undo_available(shell, name) -> bool:
    u = getattr(shell, "_mix_undo", None)
    pl = shell.win.playlists.get(name) or {}
    return bool(u and u[0] == name and {id(t) for t in u[1]} == {id(t) for t in pl.get("tracks", [])})


def undo(shell, name):
    if undo_available(shell, name):
        old, shell._mix_undo = shell._mix_undo[1], None
        apply_order(shell, name, old)


# ── экспорт ───────────────────────────────────────────────────────────────

def plans(mix, scope, tracks) -> list:
    """Переходы всего списка подряд: темп и точка входа каждого трека зависят от предыдущего перехода."""
    out, warp, start = [], mix_core.Warp(), 0.0
    for a, b in zip(tracks, tracks[1:]):
        try:
            p = mix_core.plan(mix.info(a), mix.info(b), mix.spec(scope, a, b), warp, start)
        except (ValueError, KeyError, IndexError, ZeroDivisionError, TypeError):
            p = None
        out.append(p)
        warp, start = (p["warp"], max(0.0, p["in_end"])) if p else (mix_core.Warp(), 0.0)
    return out


def render(tracks, plan, gains, write, progress=lambda s: None, stop=lambda: False) -> float:
    """Свести список тем же движком, что играет в плеере. write(float32 [n, 2]). Возвращает длину, с."""
    from mix_engine import SR, Mixer
    m = Mixer()
    try:
        cur, k, done = m.jump(tracks[0], mix_core.Warp(), gains[0], 0.001), 0, 0
        nxt = m.next(tracks[1], plan[0], gains[1]) if len(tracks) > 1 else 0
        while not stop():
            x = m.render(0.5)
            if len(x):
                write(x)
                done += len(x)
                progress(done / SR)
            st = m.status()
            if nxt and st["cur"] == nxt and not st["on"]:
                cur, k = nxt, k + 1
                nxt = m.next(tracks[k + 1], plan[k], gains[k + 1]) if k + 1 < len(tracks) else 0
            elif len(x) < SR // 2 and not st["alive"]:
                break
        return done / SR
    finally:
        m.close()


class _Job(QObject):
    step = pyqtSignal(int)
    end = pyqtSignal(str)

    def __init__(self, win, tracks, plan, gains, file, total):
        super().__init__(win)
        self.args, self.file, self.off = (tracks, plan, gains), file, False
        self.total = total

    def run(self):
        from mix_engine import SR, ffmpeg
        tracks, plan, gains = self.args
        total = max(1.0, self.total)
        tmp = self.file + ".part"
        flac = self.file.lower().endswith(".flac")
        codec = ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24", "-f", "flac"] if flac else \
            ["-c:a", "pcm_s24le", "-f", "wav"]
        err = ""
        try:
            p = subprocess.Popen([ffmpeg(), "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-", *codec, tmp],
                                 stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=0x08000000 if os.name == "nt" else 0)
            try:
                render(tracks, plan, gains, lambda x: p.stdin.write(x.tobytes()),
                       lambda s: self.step.emit(min(99, int(s / total * 100))), lambda: self.off)
            finally:
                p.stdin.close()
                code = p.wait()
            if code:
                err = "файл не записался"
            elif not self.off:
                os.replace(tmp, self.file)
        except Exception as e:                                 # noqa: BLE001
            err = str(e)
        if (err or self.off) and os.path.exists(tmp):
            os.remove(tmp)
        self.end.emit(err or ("stop" if self.off else ""))


def export(win, scope, tracks, name):
    tracks = [t for t in tracks if Path(str(t.get("path", ""))).is_file()]
    if len(tracks) < 2:
        win._toast("Для микса нужно хотя бы два трека")
        return
    safe = "".join(c for c in str(name) if c not in '\\/:*?"<>|').strip() or "Микс"
    file, kind = QFileDialog.getSaveFileName(win, "Сохранить микс", str(Path.home() / "Music" / f"{safe} — микс.flac"),
                                             "FLAC (*.flac);;WAV (*.wav)")
    if not file:
        return
    if not file.lower().endswith((".flac", ".wav")):
        file += ".wav" if "wav" in kind.lower() else ".flac"
    paths = [str(t["path"]) for t in tracks]
    ps = plans(win.mix, scope, tracks)
    total = sum(float(win.mix.info(t)["dur"] or 0) for t in tracks) - sum(    # срезанный конец A и пропущенное начало B
        win.mix.info(a)["dur"] - p["out_end"] + p["in_end"] for a, p in zip(tracks, ps) if p)
    job = _Job(win, paths, ps, [win.engine._gain_for(p) for p in paths], file, total)
    dlg = QProgressDialog("Свожу и записываю микс…", "Отмена", 0, 100, win)
    dlg.setWindowTitle("Экспорт микса")
    dlg.setWindowModality(Qt.WindowModality.NonModal)
    dlg.setAutoClose(False)
    dlg.setAutoReset(False)
    dlg.setMinimumDuration(0)
    dlg.canceled.connect(lambda: setattr(job, "off", True))
    job.step.connect(dlg.setValue)

    def end(err):
        dlg.close()
        win._toast("Экспорт отменён" if err == "stop" else f"Микс не сохранён: {err}" if err else f"Микс сохранён: {Path(file).name}")
        job.deleteLater()
    job.end.connect(end)
    win._mix_job = job
    threading.Thread(target=job.run, daemon=True, name="echoes-mix-export").start()
    dlg.show()
