"""複数マイク（複数PC）録音の時刻ズレ自動補正と音漏れ（重複発言）除去。"""

from __future__ import annotations

import difflib
import re
from datetime import datetime
from typing import Callable

import numpy as np
from scipy.signal import correlate, correlation_lags

from . import audio

_PUNCT_RE = re.compile(r"[\s、。，．,.!！?？「」『』()（）\[\]【】・…―〜~:;：；\"'`]+")


def _prepare_envelope(sig: np.ndarray, env_sr: int = 20) -> np.ndarray:
    """入力配列を env_sr Hz の非負エンベロープ 1次元 float64 配列に揃える。

    もし 16kHz の生音声波形（負値を含む、または非常に長い波形）が渡された場合は
    audio.envelope で env_sr Hz エンベロープに変換する。
    """
    arr = np.asarray(sig, dtype=np.float64).reshape(-1)
    if arr.size == 0:
        return arr
    if np.any(arr < -1e-6):
        arr = audio.envelope(arr.astype(np.float32), env_sr=env_sr).astype(np.float64)
    return np.maximum(arr, 0.0)


def estimate_offset(
    env_ref: np.ndarray,
    env_target: np.ndarray,
    env_sr: int = 20,
    max_offset_sec: float = 600.0,
    nominal_diff_sec: float = 0.0,
) -> tuple[float, float]:
    """2つの音量エンベロープ間の時間シフト (秒) と正規化相関係数 (0.0〜1.0) を推定する。

    符号の定義:
        env_target の時刻 t の音が env_ref の時刻 (t + shift) の音に対応するとき、
        (shift, corr) を返す。
        すなわち start_ref == start_target のとき、target の各タイムスタンプに +shift 秒を
        加算すると ref の時刻と一致する。
        名目開始時刻差 nominal_diff_sec = (start_target - start_ref).total_seconds() が
        指定された場合は、shift を [nominal_diff_sec - max_offset_sec, nominal_diff_sec + max_offset_sec]
        の範囲で探索する。
    """
    r_env = _prepare_envelope(env_ref, env_sr=env_sr)
    t_env = _prepare_envelope(env_target, env_sr=env_sr)

    n_ref = r_env.size
    n_tgt = t_env.size
    min_ov = max(4, min(env_sr * 2, min(n_ref, n_tgt) // 2))
    if n_ref < min_ov or n_tgt < min_ov:
        return 0.0, 0.0

    # 対数圧縮 + ゼロ平均化により大音量スパイクへの過適合と無音ベースラインのバイアスを抑える
    r_feat = np.log10(r_env + 1e-4)
    t_feat = np.log10(t_env + 1e-4)
    r_zero = r_feat - np.mean(r_feat)
    t_zero = t_feat - np.mean(t_feat)

    if np.std(r_zero) < 1e-7 or np.std(t_zero) < 1e-7:
        return 0.0, 0.0

    raw = correlate(r_zero, t_zero, mode="full", method="fft")
    lags = correlation_lags(n_ref, n_tgt, mode="full")

    center_lag = int(round(nominal_diff_sec * env_sr))
    max_lag_span = max(1, int(round(max_offset_sec * env_sr)))
    min_lag = center_lag - max_lag_span
    max_lag = center_lag + max_lag_span

    # 重なり範囲の計算
    i0 = np.maximum(0, lags)
    i1 = np.minimum(n_ref, n_tgt + lags)
    ov = i1 - i0

    valid = (lags >= min_lag) & (lags <= max_lag) & (ov >= min_ov)
    if not np.any(valid):
        return 0.0, 0.0

    valid_idx = np.flatnonzero(valid)
    v_lags = lags[valid_idx]
    v_i0 = i0[valid_idx]
    v_i1 = i1[valid_idx]
    v_j0 = np.maximum(0, -v_lags)
    v_j1 = np.minimum(n_tgt, n_ref - v_lags)
    v_ov = v_i1 - v_i0

    # 累積和を用いて各ラグにおける重なり区間の局所平均・局所ノルムを高速計算
    r_cs1 = np.concatenate([[0.0], np.cumsum(r_zero)])
    r_cs2 = np.concatenate([[0.0], np.cumsum(r_zero * r_zero)])
    t_cs1 = np.concatenate([[0.0], np.cumsum(t_zero)])
    t_cs2 = np.concatenate([[0.0], np.cumsum(t_zero * t_zero)])

    r_sum = r_cs1[v_i1] - r_cs1[v_i0]
    t_sum = t_cs1[v_j1] - t_cs1[v_j0]
    r_sq = r_cs2[v_i1] - r_cs2[v_i0]
    t_sq = t_cs2[v_j1] - t_cs2[v_j0]

    # 局所平均補正後の分子と分母
    num = raw[valid_idx] - (r_sum * t_sum) / v_ov
    r_var = np.maximum(0.0, r_sq - (r_sum * r_sum) / v_ov)
    t_var = np.maximum(0.0, t_sq - (t_sum * t_sum) / v_ov)
    denom = np.sqrt(r_var * t_var)

    norm_corr = np.divide(num, denom, out=np.zeros_like(num, dtype=np.float64), where=denom > 1e-9)
    # 短い重なり区間が偶然高相関になるのを防ぐため重なり率による緩やかな重みを掛ける
    max_possible_ov = max(min_ov, min(n_ref, n_tgt))
    ov_weight = np.minimum(1.0, np.sqrt(v_ov / min(max_possible_ov, max(min_ov, env_sr * 10))))
    scored_corr = norm_corr * ov_weight

    best_local = int(np.argmax(scored_corr))
    best_corr = float(np.clip(norm_corr[best_local], 0.0, 1.0))
    best_lag = int(v_lags[best_local])
    shift_sec = round(best_lag / env_sr, 2)
    return shift_sec, round(best_corr, 4)


def _item_key(it: dict, idx: int) -> str:
    return str(it.get("source") or it.get("file") or f"item_{idx}")


def _get_item_envelope(it: dict, audio_loader: Callable | None, env_sr: int) -> np.ndarray | None:
    env = it.get("envelope")
    if env is not None:
        arr = np.asarray(env, dtype=np.float32).reshape(-1)
        if arr.size > 0:
            return arr
    if audio_loader is None:
        return None
    loaded = audio_loader(it)
    if loaded is None:
        return None
    arr = np.asarray(loaded, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return None
    dur = float(it.get("duration") or 0.0)
    # 生の 16kHz 音声が返された場合はエンベロープに変換
    if np.any(arr < -1e-6) or (dur > 0 and arr.size > dur * env_sr * 2):
        arr = audio.envelope(arr, env_sr=env_sr)
    it["envelope"] = arr.tolist()
    return arr


def align_recordings(
    items: list[dict],
    audio_loader: Callable | None = None,
    max_offset_sec: float = 600.0,
    min_corr: float = 0.25,
    env_sr: int = 20,
) -> dict[str, float]:
    """複数録音ファイル間の時計ズレ (sync_offset_sec) を波形相互相関で推定・記録する。"""
    if not items:
        return {}

    n = len(items)
    keys = [_item_key(it, i) for i, it in enumerate(items)]
    starts = [datetime.fromisoformat(it["start"]) for it in items]
    envs = [_get_item_envelope(it, audio_loader, env_sr) for it in items]
    durs = [
        float(it.get("duration") or ((len(envs[i]) / env_sr) if envs[i] is not None else 0.0))
        for i, it in enumerate(items)
    ]

    if n == 1:
        items[0]["sync_offset_sec"] = 0.0
        return {keys[0]: 0.0}

    # 最も早く始まった（同時刻なら最長の）ファイルを基準 (offset = 0.0) とする
    ref_idx = min(range(n), key=lambda i: (starts[i], -durs[i]))
    offsets: dict[int, float] = {ref_idx: 0.0}

    remaining = set(range(n)) - {ref_idx}
    while remaining:
        best_pair: tuple[float, int, float] | None = None  # (corr, target_idx, sync_offset_sec)
        for tgt_idx in list(remaining):
            env_tgt = envs[tgt_idx]
            if env_tgt is None or env_tgt.size == 0:
                continue
            for src_idx, src_offset in offsets.items():
                env_src = envs[src_idx]
                if env_src is None or env_src.size == 0:
                    continue
                # 同一マイク名（空でない）で時間帯が完全に離れている連続ファイルはスキップ
                src_start = starts[src_idx]
                tgt_start = starts[tgt_idx]
                nominal_diff = (tgt_start - src_start).total_seconds() - src_offset
                # max_offset_sec の余裕を含めて重なる可能性があるか確認
                ov_start = max(0.0, nominal_diff - max_offset_sec)
                ov_end = min(durs[src_idx], nominal_diff + durs[tgt_idx] + max_offset_sec)
                if ov_end - ov_start <= 1.0:
                    continue

                shift_sec, corr = estimate_offset(
                    env_src,
                    env_tgt,
                    env_sr=env_sr,
                    max_offset_sec=max_offset_sec,
                    nominal_diff_sec=nominal_diff,
                )
                if corr >= min_corr:
                    # shift_sec は src の補正後基準に対する tgt の真の開始時刻差
                    raw_nominal = (tgt_start - src_start).total_seconds()
                    sync_offset = round((src_offset + shift_sec - raw_nominal) * env_sr) / env_sr
                    sync_offset = round(float(sync_offset), 2)
                    if best_pair is None or corr > best_pair[0]:
                        best_pair = (corr, tgt_idx, sync_offset)

        if best_pair is None:
            break
        _, chosen_idx, chosen_offset = best_pair
        offsets[chosen_idx] = chosen_offset
        remaining.remove(chosen_idx)

    result: dict[str, float] = {}
    for i, it in enumerate(items):
        off = round(float(offsets.get(i, 0.0)), 2)
        if off == -0.0:
            off = 0.0
        it["sync_offset_sec"] = off
        result[keys[i]] = off
    return result


def _normalize_text(text: str) -> str:
    return _PUNCT_RE.sub("", text).strip().lower()


def text_similarity(a: str, b: str) -> float:
    """句読点・空白を除いた文字列間の類似度 (0.0〜1.0) を返す。"""
    na = _normalize_text(a)
    nb = _normalize_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0

    short, long = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(short) >= 3 and short in long:
        return round(max(0.8, 0.8 + 0.2 * (len(short) / len(long))), 4)

    seq_ratio = difflib.SequenceMatcher(None, na, nb).ratio()

    set1_a, set1_b = set(na), set(nb)
    jacc1 = len(set1_a & set1_b) / max(1, len(set1_a | set1_b))

    if len(short) >= 2:
        bg_a = {na[i : i + 2] for i in range(len(na) - 1)}
        bg_b = {nb[i : i + 2] for i in range(len(nb) - 1)}
        jacc2 = len(bg_a & bg_b) / max(1, len(bg_a | bg_b))
        score = max(seq_ratio, 0.5 * seq_ratio + 0.3 * jacc1 + 0.2 * jacc2)
    else:
        score = max(seq_ratio, jacc1)

    return round(float(np.clip(score, 0.0, 1.0)), 4)


def _is_valid_speaker(spk: str | None) -> bool:
    return bool(spk) and spk != "不明"


def _different_source(u1: dict, u2: dict) -> bool:
    f1, f2 = u1.get("file"), u2.get("file")
    if f1 is not None and f2 is not None and f1 != f2:
        return True
    m1, m2 = u1.get("mic"), u2.get("mic")
    if m1 and m2 and m1 != m2:
        return True
    return False


def deduplicate_utterances(
    utts: list[dict],
    window_sec: float = 1.5,
    db_margin: float = 3.0,
    text_sim_threshold: float = 0.45,
) -> list[dict]:
    """複数マイク間で重複して文字起こしされた音漏れ発言を除去する。

    別話者かつテキストが類似していない同時発言（別グループでの同時会話）は両方残す。
    """
    if len(utts) <= 1:
        return list(utts)

    indexed = list(enumerate(utts))
    indexed.sort(key=lambda pair: (pair[1]["t0"], pair[1]["t1"], pair[0]))

    n = len(indexed)
    removed = [False] * n

    for i in range(n):
        if removed[i]:
            continue
        _, u1 = indexed[i]
        t0_1, t1_1 = u1["t0"], u1["t1"]
        db1 = float(u1.get("rel_db", 0.0))
        spk1 = u1.get("spk")
        txt1 = str(u1.get("text", ""))
        norm1 = _normalize_text(txt1)

        for j in range(i + 1, n):
            if removed[j]:
                continue
            _, u2 = indexed[j]
            t0_2, t1_2 = u2["t0"], u2["t1"]

            # ソート済みのため t0_2 - t1_1 が window_sec を超えたら以降の j も重ならない
            if (t0_2 - t1_1).total_seconds() > window_sec:
                break

            gap = (max(t0_1, t0_2) - min(t1_1, t1_2)).total_seconds()
            if gap > window_sec:
                continue

            if not _different_source(u1, u2):
                continue

            db2 = float(u2.get("rel_db", 0.0))
            db_diff = abs(db1 - db2)
            spk2 = u2.get("spk")
            txt2 = str(u2.get("text", ""))
            norm2 = _normalize_text(txt2)

            same_known_spk = _is_valid_speaker(spk1) and (spk1 == spk2)
            sim = text_similarity(txt1, txt2)
            short_in_long = bool(norm1 and norm2 and (norm1 in norm2 or norm2 in norm1))

            is_leak = False
            # 条件1: 同一話者であり、かつ正規化音量差が db_margin * 0.5 以上
            if same_known_spk and db_diff >= db_margin * 0.5:
                is_leak = True
            # 条件2: テキストが類似（または短い相槌等で包含）しており、音量差が db_margin 以上
            elif (sim >= text_sim_threshold or short_in_long) and db_diff >= db_margin:
                is_leak = True
            # 条件2の補足: テキスト類似度が高く、かつ片方が低音量または rel_db 同値の場合
            elif sim >= text_sim_threshold and (min(db1, db2) <= -db_margin or db_diff == 0.0 or sim >= 0.75):
                is_leak = True

            if not is_leak:
                continue

            # 重複ペアのうち rel_db が低い方（同値なら文字数が少ない方）を除去
            if (db1, len(norm1)) < (db2, len(norm2)):
                removed[i] = True
                break
            else:
                removed[j] = True

    kept = [pair for k, pair in enumerate(indexed) if not removed[k]]
    kept.sort(key=lambda pair: (pair[1]["t0"], pair[1]["t1"], pair[0]))
    return [u for _, u in kept]
