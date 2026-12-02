"""音声の読み込みと録音開始時刻の推定。ffmpeg 不要 (PyAV を使う)。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import av
import numpy as np

SR = 16000
AUDIO_EXTS = {".m4a", ".mp3", ".wav", ".aac", ".ogg", ".opus", ".flac", ".webm", ".mp4", ".3gp", ".amr", ".wma"}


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
