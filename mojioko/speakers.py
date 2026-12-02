"""チャンク・ファイルをまたいで話者を同一人物に結びつけ、登録済みの声には名前を付ける。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

MIN_RELIABLE_SEC = 3.0  # これより発話が短い話者は埋め込みが不安定なので新規話者を作らない
UNKNOWN = "不明"


def _unit(v) -> np.ndarray:
    v = np.asarray(v, dtype=np.float64)
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


class Profiles:
    """speakers.json: {"profiles": {"田中": [[...], [...]], ...}}"""

    def __init__(self, path: Path):
        self.path = path
        self.data: dict[str, list[list[float]]] = {}
        if path.exists():
            self.data = json.loads(path.read_text(encoding="utf-8")).get("profiles", {})

    def add(self, name: str, vec) -> None:
        self.data.setdefault(name, []).append([round(float(x), 6) for x in _unit(vec)])
        # 古いものから捨てて直近 10 件だけ持つ (マイク・部屋が変わっても追従する)
        self.data[name] = self.data[name][-10:]

    def remove(self, name: str) -> bool:
        return self.data.pop(name, None) is not None

    def save(self) -> None:
        self.path.write_text(json.dumps({"profiles": self.data}, ensure_ascii=False, indent=1), encoding="utf-8")


@dataclass
class _Entry:
    label: str
    named: bool
    refs: list[np.ndarray] = field(default_factory=list)
    acc: np.ndarray | None = None
    weight: float = 0.0

    def sim(self, v: np.ndarray) -> float:
        cands = list(self.refs)
        if self.acc is not None and self.weight > 0:
            cands.append(_unit(self.acc))
        return max(float(np.dot(c, v)) for c in cands) if cands else -1.0

    def update(self, v: np.ndarray, dur: float) -> None:
        self.acc = v * dur if self.acc is None else self.acc + v * dur
        self.weight += dur


class Linker:
    def __init__(self, profiles: Profiles, threshold: float, seed: dict[str, list[float]] | None = None):
        """seed: 前回出力した「話者N」の代表ベクトル。作り直しても番号が変わらないようにする"""
        self.threshold = threshold
        self.entries = [_Entry(name, True, [_unit(v) for v in vecs]) for name, vecs in profiles.data.items()]
        self._next = 1
        for label, vec in (seed or {}).items():
            if label in profiles.data or not vec:
                continue
            self.entries.append(_Entry(label, False, [_unit(vec)]))
            if label.startswith("話者") and label[2:].isdigit():
                self._next = max(self._next, int(label[2:]) + 1)

    def _new(self) -> _Entry:
        e = _Entry(f"話者{self._next}", False)
        self._next += 1
        self.entries.append(e)
        return e

    def link(self, embeddings: dict[str, list[float]], durations: dict[str, float]) -> dict[str, str]:
        """1チャンク分のローカル話者ラベル → 全体の話者名"""
        mapping: dict[str, str] = {}
        locals_ = [k for k in durations if k in embeddings]
        for k in durations:
            if k not in embeddings:
                mapping[k] = UNKNOWN
        if not locals_:
            return mapping
        vecs = {k: _unit(embeddings[k]) for k in locals_}
        # 発話の長い話者から確定させる
        locals_.sort(key=lambda k: -durations[k])

        assigned: dict[str, _Entry] = {}
        if self.entries:
            S = np.array([[e.sim(vecs[k]) for e in self.entries] for k in locals_])
            rows, cols = linear_sum_assignment(-S)
            for r, c in zip(rows, cols):
                if S[r, c] >= self.threshold:
                    assigned[locals_[r]] = self.entries[c]
        for i, k in enumerate(locals_):
            if k in assigned:
                continue
            reliable = durations[k] >= MIN_RELIABLE_SEC
            best = max(self.entries, key=lambda e: e.sim(vecs[k]), default=None)
            best_sim = best.sim(vecs[k]) if best else -1.0
            # 同じチャンク内で1人が2人に分割されたケースを救う
            if best is not None and best_sim >= self.threshold + (0.2 if reliable else 0.0):
                assigned[k] = best
            elif reliable:
                assigned[k] = self._new()
            else:
                mapping[k] = UNKNOWN
        for k, e in assigned.items():
            mapping[k] = e.label
            if durations[k] >= MIN_RELIABLE_SEC:
                e.update(vecs[k], durations[k])
        return mapping

    def summary(self) -> dict[str, dict]:
        """話者ごとの代表ベクトル (名前付けで使う)"""
        out = {}
        for e in self.entries:
            if e.weight <= 0:
                continue
            out[e.label] = {"named": e.named, "seconds": round(e.weight, 1), "centroid": [round(float(x), 6) for x in _unit(e.acc)]}
        return out
