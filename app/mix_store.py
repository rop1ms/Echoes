# mix_store.py
"""
Настройки «Микса»: где он включён и какие переходы изменены вручную. Файл ~/Echoes/mix/transitions.json.

Переход принадлежит паре «список + трек A + трек B», а не номеру строки: после перестановки новые пары получают «Авто»,
а старая ручная настройка вернётся, если треки снова окажутся рядом.
"""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path

_IDS: dict = {}


def path_id(path: str) -> str:
    v = _IDS.get(path)
    if v is None:
        v = _IDS[path] = hashlib.sha1(str(path).encode("utf-8", "ignore")).hexdigest()[:12]
    return v


def entry_id(t: dict) -> str:
    """Запись списка. Обычно — отпечаток пути; у повторно добавленного трека — собственный mid."""
    return str(t.get("mid") or "") or path_id(str(t.get("path", "")))


def mark_twins(tracks: list) -> bool:
    """Один трек стоит в списке дважды — вторым и следующим записям дать свой mid. True — что-то изменилось."""
    seen, ids, changed = set(), set(), False
    for i, t in enumerate(tracks):
        p, m = str(t.get("path", "")), t.get("mid")
        if id(t) in ids:                                       # тот же объект дважды
            t = tracks[i] = dict(t)
            m = None
        if (p in seen and not m) or (m and m in seen):
            t["mid"] = uuid.uuid4().hex[:12]
            changed = True
        ids.add(id(t))
        seen.update((p, t.get("mid") or p))
    return changed


class MixStore:
    def __init__(self, root: Path):
        self.file = Path(root) / "transitions.json"
        try:
            d = json.loads(self.file.read_text(encoding="utf-8"))
            self.scopes = d["scopes"] if isinstance(d.get("scopes"), dict) else {}
        except (OSError, ValueError, KeyError, AttributeError):
            self.scopes = {}

    def save(self):
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": 1, "scopes": self.scopes}, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.file)
        except OSError as e:
            print("[mix] store:", e)

    def on(self, scope) -> bool:
        return bool(scope) and bool(self.scopes.get(scope, {}).get("on"))

    def set_on(self, scope, on):
        self.scopes.setdefault(scope, {"pairs": {}})["on"] = bool(on)
        self.save()

    def get(self, scope, a: str, b: str) -> dict | None:
        return self.scopes.get(scope, {}).get("pairs", {}).get(f"{a}>{b}")

    def mode(self, scope, a, b) -> str:
        return (self.get(scope, a, b) or {}).get("mode", "auto")

    def put(self, scope, a, b, spec: dict | None):
        """None — «Авто» без настроек."""
        pairs = self.scopes.setdefault(scope, {"on": True}).setdefault("pairs", {})
        if spec is None:
            pairs.pop(f"{a}>{b}", None)
        else:
            pairs[f"{a}>{b}"] = dict(spec, version=1)
        self.save()
