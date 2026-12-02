"""音声の読み込みと録音開始時刻の推定。ffmpeg 不要 (PyAV を使う)。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import av
import numpy as np

SR = 16000
AUDIO_EXTS = {".m4a", ".mp3", ".wav", ".aac", ".ogg", ".opus", ".flac", ".webm", ".mp4", ".3gp", ".amr", ".wma"}
_INPROGRESS_SUFFIXES = (".part", ".tmp", ".recording")


def load(path: Path) -> np.ndarray:
    """16kHz モノラル float32 に変換して読み込む。

    faster_whisper.audio.decode_audio は新しい PyAV で動かないため自前で行う。
    """
    resampler = av.AudioResampler(format="flt", layout="mono", rate=SR)
    chunks: list[np.ndarray] = []
    with av.open(str(path)) as c:
        stream = c.streams.audio[0]
        for frame in c.decode(stream):
            frame.pts = None
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32, copy=False)


def duration(path: Path) -> float:
    with av.open(str(path)) as c:
        if c.duration:
            return c.duration / av.time_base
        s = c.streams.audio[0]
        return float(s.duration * s.time_base) if s.duration else 0.0


# 例: 20261202_090012 / 2026-12-02 09.00.12 / 2026-12-02_09-00 / 20261202-0900
_NAME_PATTERNS = [
    re.compile(r"(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})[ _\-T.]?(\d{2})[-_.:]?(\d{2})(?:[-_.:]?(\d{2}))?"),
]


def _from_filename(path: Path) -> datetime | None:
    for pat in _NAME_PATTERNS:
        m = pat.search(path.stem)
        if not m:
            continue
        y, mo, d, h, mi, s = m.groups()
        try:
            return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s or 0))
        except ValueError:
            continue
    return None


def _from_metadata(path: Path) -> datetime | None:
    try:
        with av.open(str(path)) as c:
            tags = dict(c.metadata)
            for s in c.streams:
                tags.update({k: v for k, v in s.metadata.items() if k not in tags})
    except av.error.FFmpegError:
        return None
    raw = tags.get("creation_time") or tags.get("date")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.year < 2000:  # 未設定値 (1904-01-01 など)
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().replace(tzinfo=None)


def start_time(path: Path, dur: float) -> tuple[datetime, str]:
    """録音開始時刻と、その推定方法を返す。"""
    if dt := _from_filename(path):
        return dt, "ファイル名"
    if dt := _from_metadata(path):
        # 録音アプリによっては「保存した時刻」を入れるので、終了時刻っぽければ補正
        mtime = datetime.fromtimestamp(path.stat().st_mtime)
        if abs((mtime - dt).total_seconds()) < 120 and dur > 300:
            return dt - timedelta(seconds=dur), "メタデータ(終了時刻→補正)"
        return dt, "メタデータ"
    mtime = datetime.fromtimestamp(path.stat().st_mtime)
    return mtime - timedelta(seconds=dur), "更新日時-長さ"


def is_recording_in_progress(path: Path, min_age_sec: float = 2.0) -> bool:
    """録音中・同期途中の未確定ファイルかどうかを判定する。"""
    name_lower = path.name.lower()
    if name_lower.endswith(_INPROGRESS_SUFFIXES):
        return True
    for suf in _INPROGRESS_SUFFIXES:
        if path.with_suffix(path.suffix + suf).exists():
            return True
    return False


def discover_recordings(recordings_dir: Path) -> list[Path]:
    """recordings_dir 以下を再帰探索し、有効な音声ファイル一覧をソートして返す。"""
    if not recordings_dir.exists():
        return []
    found: list[Path] = []
    for p in recordings_dir.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(recordings_dir)
        # _control などの _ や . で始まる隠し/管理フォルダおよびファイルを除外
        if any(part.startswith(("_", ".")) for part in rel.parts):
            continue
        if is_recording_in_progress(p):
            continue
        if p.suffix.lower() not in AUDIO_EXTS:
            continue
        found.append(p)
    return sorted(found, key=lambda x: x.relative_to(recordings_dir).as_posix())


def _rel_to_recordings(path: Path, recordings_dir: Path | None) -> Path | None:
    if recordings_dir is None:
        return None
    try:
        return path.relative_to(recordings_dir)
    except ValueError:
        try:
            return path.resolve().relative_to(recordings_dir.resolve())
        except ValueError:
            return None


def mic_name(path: Path, recordings_dir: Path | None = None) -> str:
    """サブフォルダ名またはファイル名先頭プレフィックスからマイク名（場所・PC名）を抽出する。"""
    rel = _rel_to_recordings(path, recordings_dir)
    if rel is not None and len(rel.parts) >= 2:
        folder = rel.parts[0]
        if not folder.startswith(("_", ".")):
            return folder

    stem = path.stem
    for pat in _NAME_PATTERNS:
        m = pat.search(stem)
        if m and m.start() > 0:
            prefix = stem[: m.start()].rstrip("_- .")
            if prefix:
                return prefix
    return ""


def source_id(path: Path, recordings_dir: Path | None = None) -> str:
    """recordings_dir からの相対パス（POSIX形式、外ならファイル名）を返す。"""
    rel = _rel_to_recordings(path, recordings_dir)
    if rel is not None:
        return rel.as_posix()
    return path.name


def envelope(samples: np.ndarray, env_sr: int = 20) -> np.ndarray:
    """16kHz 音声 samples から env_sr Hz (既定 20Hz = 0.05秒刻み) の RMS 音量エンベロープを返す。"""
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0 or env_sr <= 0:
        return np.zeros(0, dtype=np.float32)
    step = max(1, SR // env_sr)
    n_full = arr.size // step
    if n_full == 0:
        rms = float(np.sqrt(np.mean(arr * arr)))
        return np.array([rms], dtype=np.float32)
    frames = arr[: n_full * step].reshape(n_full, step)
    rms_arr = np.sqrt(np.mean(frames * frames, axis=1, dtype=np.float32))
    rem = arr[n_full * step :]
    if rem.size > 0:
        tail = np.array([np.sqrt(np.mean(rem * rem, dtype=np.float32))], dtype=np.float32)
        rms_arr = np.concatenate([rms_arr, tail])
    return rms_arr.astype(np.float32, copy=False)


def reference_db(samples: np.ndarray, env_sr: int = 20) -> float:
    """有音区間 (RMS > 1e-4) の 90 パーセンタイル RMS を基準音量 (dB) として返す。"""
    env = envelope(samples, env_sr=env_sr)
    if env.size == 0:
        return -60.0
    active = env[env > 1e-4]
    if active.size == 0:
        return -60.0
    p90 = float(np.percentile(active, 90))
    return float(20.0 * np.log10(max(p90, 1e-7)))


def _slice_db(samples: np.ndarray, start_sec: float, end_sec: float) -> float:
    if samples.size == 0:
        return -60.0
    i0 = max(0, int(round(start_sec * SR)))
    i1 = min(samples.size, int(round(end_sec * SR)))
    if i1 <= i0:
        i1 = min(samples.size, i0 + 1)
    seg_samples = samples[i0:i1]
    if seg_samples.size == 0:
        return -60.0
    rms = float(np.sqrt(np.mean(seg_samples.astype(np.float32, copy=False) ** 2)))
    if rms <= 1e-7:
        return -60.0
    return float(20.0 * np.log10(max(rms, 1e-7)))


def annotate_segment_energy(samples: np.ndarray, segments: list[dict], ref_db: float | None = None) -> float:
    """各セグメントに基準音量からの相対 dB (seg['rel_db']) を付与し、基準音量 ref_db を返す。"""
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if ref_db is None:
        ref_db = reference_db(arr)
    ref_val = float(ref_db)

    for seg in segments:
        s = float(seg.get("start", 0.0))
        e = float(seg.get("end", s))
        db = _slice_db(arr, s, e)
        seg["rel_db"] = round(db - ref_val, 2)

        words = seg.get("words")
        if words:
            word_rel_dbs: list[float] = []
            for w in words:
                if isinstance(w, dict):
                    ws = float(w.get("start", s))
                    we = float(w.get("end", ws))
                    w_rel = round(_slice_db(arr, ws, we) - ref_val, 2)
                    w["rel_db"] = w_rel
                    word_rel_dbs.append(w_rel)
                elif isinstance(w, (list, tuple)) and len(w) >= 2:
                    ws = float(w[0])
                    we = float(w[1])
                    w_rel = round(_slice_db(arr, ws, we) - ref_val, 2)
                    word_rel_dbs.append(w_rel)
            seg["word_rel_dbs"] = word_rel_dbs

    return round(ref_val, 2)
