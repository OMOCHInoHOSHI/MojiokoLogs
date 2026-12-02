"""文字起こし + 話者分離の結果を 1 日分の Markdown にまとめる。"""

from __future__ import annotations

import bisect
from collections import defaultdict
from datetime import datetime, timedelta

from .config import Config
from .speakers import UNKNOWN, Linker, Profiles


def _speaker_of(word_s: float, word_e: float, turns: list[list], starts: list[float]) -> str | None:
    """単語と最も重なる話者。重ならなければ 1 秒以内の最寄りの話者。"""
    if not turns:
        return None
    i = bisect.bisect_right(starts, word_e)
    best, best_ov = None, 0.0
    j = i - 1
    while j >= 0 and turns[j][1] > word_s - 30:  # 30 秒以上前の turn は見なくてよい
        s, e, spk = turns[j]
        ov = min(e, word_e) - max(s, word_s)
        if ov > best_ov:
            best, best_ov = spk, ov
        j -= 1
    if best:
        return best
    mid = (word_s + word_e) / 2
    cand = []
    for k in (i - 1, i):
        if 0 <= k < len(turns):
            s, e, spk = turns[k]
            cand.append((min(abs(mid - s), abs(mid - e)), spk))
    cand.sort()
    return cand[0][1] if cand and cand[0][0] <= 1.0 else None


def _runs(seg: dict, turns, starts, has_diar: bool) -> list[dict]:
    """1 セグメントを話者ごとの連続区間に分割"""
    words = seg["words"] or [[seg["start"], seg["end"], seg["text"]]]
    spks = [_speaker_of(s, e, turns, starts) if has_diar else None for s, e, _ in words]
    if has_diar:
        # 話者区間から外れた単語は、直前 (無ければ直後) の単語の話者にする
        for i in range(1, len(spks)):
            spks[i] = spks[i] or spks[i - 1]
        for i in range(len(spks) - 2, -1, -1):
            spks[i] = spks[i] or spks[i + 1]
        spks = [s or UNKNOWN for s in spks]
    runs: list[dict] = []
    for (s, e, text), spk in zip(words, spks):
        if runs and runs[-1]["spk"] == spk:
            runs[-1]["end"] = e
            runs[-1]["text"] += text
        else:
            runs.append({"spk": spk, "start": s, "end": e, "text": text})
    # 一瞬だけ別話者になった断片 (相づちの誤判定など) は前後に吸収
    merged: list[dict] = []
    for r in runs:
        tiny = (r["end"] - r["start"] < 0.6) or len(r["text"].strip()) <= 2
        if merged and tiny:
            merged[-1]["end"] = r["end"]
            merged[-1]["text"] += r["text"]
        elif merged and merged[-1]["spk"] == r["spk"]:
            merged[-1]["end"] = r["end"]
            merged[-1]["text"] += r["text"]
        else:
            merged.append(r)
    if len(merged) > 1 and (merged[0]["end"] - merged[0]["start"] < 0.6 or len(merged[0]["text"].strip()) <= 2):
        merged[1]["start"] = merged[0]["start"]
        merged[1]["text"] = merged[0]["text"] + merged[1]["text"]
        merged.pop(0)
    return merged


def build_day(
    day: str, items: list[dict], cfg: Config, profiles: Profiles, prev_state: dict | None = None
) -> tuple[str, dict]:
    """items: キャッシュ (1 ファイル 1 件)。Markdown 本文と話者サマリを返す。"""
    items = sorted(items, key=lambda x: x["start"])
    seed = {k: v["centroid"] for k, v in (prev_state or {}).items() if not v.get("named") and v.get("centroid")}
    linker = Linker(profiles, cfg.match_threshold, seed)
    has_diar = all(it.get("diarization") is not None for it in items)

    utts: list[dict] = []  # {spk, t0: datetime, t1: datetime, text, file_idx}
    for fi, it in enumerate(items):
        base = datetime.fromisoformat(it["start"])
        turns: list[list] = []
        if has_diar:
            for ch in it["diarization"]:
                dur: dict[str, float] = defaultdict(float)
                for s, e, spk in ch["turns"]:
                    dur[spk] += e - s
                m = linker.link(ch["embeddings"], dict(dur))
                turns += [[s, e, m.get(spk, UNKNOWN)] for s, e, spk in ch["turns"]]
            turns.sort()
        starts = [t[0] for t in turns]
        for seg in it["segments"]:
            for r in _runs(seg, turns, starts, has_diar):
                text = r["text"].strip()
                if not text:
                    continue
                t0 = base + timedelta(seconds=r["start"])
                t1 = base + timedelta(seconds=r["end"])
                last = utts[-1] if utts else None
                if (
                    last
                    and last["file"] == fi
                    and last["spk"] == r["spk"]
                    and (t0 - last["t1"]).total_seconds() <= cfg.merge_gap_sec
                    and (t1 - last["t0"]).total_seconds() <= cfg.max_utterance_sec
                ):
                    last["text"] += text
                    last["t1"] = t1
                else:
                    utts.append({"spk": r["spk"], "t0": t0, "t1": t1, "text": text, "file": fi})

    # ---- 統計 ----
    talk: dict[str, float] = defaultdict(float)
    count: dict[str, int] = defaultdict(int)
    for u in utts:
        talk[u["spk"]] += (u["t1"] - u["t0"]).total_seconds()
        count[u["spk"]] += 1
    speakers = sorted(talk, key=lambda k: -talk[k])

    # ---- Markdown ----
    first = datetime.fromisoformat(items[0]["start"])
    last_end = max(datetime.fromisoformat(it["start"]) + timedelta(seconds=it["duration"]) for it in items)
    L: list[str] = []
    L.append("---")
    L.append(f"title: {day} {cfg.title}")
    L.append(f"date: {day}")
    L.append(f"time: {first:%H:%M}-{last_end:%H:%M}")
    if has_diar:
        L.append("speakers: [" + ", ".join(s for s in speakers if s != UNKNOWN) + "]")
    L.append("sources: [" + ", ".join(it["file"] for it in items) + "]")
    L.append("---")
    L.append("")
    L.append(f"# {day} {cfg.title}")
    L.append("")
    L.append(f"- 録音: {first:%H:%M} 〜 {last_end:%H:%M}（{len(items)} ファイル）")
    L.append("- 自動文字起こしです。聞き間違い・話者の取り違えを含みます。「話者N」は声を登録していない人、「不明」は判定できなかった発言です。")
    L.append("")
    if has_diar:
        L.append("| 話者 | 発言時間 | 発言数 |")
        L.append("|---|---:|---:|")
        for s in speakers:
            L.append(f"| {s} | {int(talk[s] // 60)}分{int(talk[s] % 60):02d}秒 | {count[s]} |")
        L.append("")

    cur_hour = None
    prev = None
    for u in utts:
        if prev is not None:
            gap = (u["t0"] - prev["t1"]).total_seconds() / 60
            if gap >= cfg.break_marker_min:
                kind = "録音なし" if u["file"] != prev["file"] else "発言なし"
                L.append(f"*（{kind} {prev['t1']:%H:%M} 〜 {u['t0']:%H:%M}）*")
                L.append("")
        if u["t0"].hour != cur_hour:
            cur_hour = u["t0"].hour
            L.append(f"## {cur_hour}時台")
            L.append("")
        who = f" {u['spk']}" if u["spk"] else ""
        L.append(f"**{u['t0']:%H:%M:%S}{who}**: {u['text']}")
        L.append("")
        prev = u

    summary = linker.summary()
    for s in speakers:
        longest = sorted((u for u in utts if u["spk"] == s), key=lambda u: -len(u["text"]))[:3]
        info = summary.setdefault(s, {"named": False, "seconds": 0, "centroid": None})
        info["talk_seconds"] = round(talk[s])
        info["samples"] = [f"{u['t0']:%H:%M:%S} {u['text'][:70]}" for u in longest]
    return "\n".join(L).rstrip() + "\n", summary
