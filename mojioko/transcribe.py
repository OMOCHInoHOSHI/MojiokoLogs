"""faster-whisper で日本語文字起こし (単語タイムスタンプ付き)。"""

from __future__ import annotations

import sys
import time

import numpy as np

from .audio import SR
from .config import Config


def _fmt(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


class Transcriber:
    def __init__(self, cfg: Config):
        import torch  # noqa: F401  torch 同梱の cuBLAS/cuDNN を先に読み込ませる
        from faster_whisper import BatchedInferencePipeline, WhisperModel

        self.cfg = cfg
        print(f"  文字起こしモデル読み込み: {cfg.whisper_model}", flush=True)
        model = WhisperModel(cfg.whisper_model, device="cuda", compute_type="float16")
        self.pipe = BatchedInferencePipeline(model)

    def run(self, audio: np.ndarray) -> list[dict]:
        """[{start, end, text, words: [[start, end, text], ...]}, ...] を返す。"""
        total = len(audio) / SR
        segments, _ = self.pipe.transcribe(
            audio,
            language="ja",
            batch_size=self.cfg.batch_size,
            beam_size=self.cfg.beam_size,
            word_timestamps=True,
            vad_filter=True,
            condition_on_previous_text=False,
            hotwords=" ".join(self.cfg.hotwords) or None,
        )
        out = []
        t0 = time.time()
        last = 0.0
        for seg in segments:
            words = [[round(w.start, 2), round(w.end, 2), w.word] for w in (seg.words or [])]
            out.append({"start": round(seg.start, 2), "end": round(seg.end, 2), "text": seg.text.strip(), "words": words})
            if time.time() - last > 5:
                last = time.time()
                speed = seg.end / max(time.time() - t0, 1e-6)
                sys.stdout.write(f"\r  文字起こし {_fmt(seg.end)} / {_fmt(total)}  (x{speed:.0f} 速)   ")
                sys.stdout.flush()
        print(f"\r  文字起こし完了 {_fmt(total)}  ({time.time() - t0:.0f} 秒)            ", flush=True)
        return out
