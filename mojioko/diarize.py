"""pyannote で話者分離。長時間音声はチャンクに区切り、チャンクごとの話者埋め込みを返す。

チャンクをまたいだ「同一人物かどうか」の判定は speakers.py で行う。
(数時間を一度に話者分離するとクラスタリングのメモリが足りなくなるため)
"""

from __future__ import annotations

import time

import numpy as np

from .audio import SR
from .config import Config


class Diarizer:
    def __init__(self, cfg: Config):
        import torch
        from pyannote.audio import Pipeline

        self.cfg = cfg
        print(f"  話者分離モデル読み込み: {cfg.diarization_model}", flush=True)
        try:
            pipe = Pipeline.from_pretrained(cfg.diarization_model)
        except Exception as e:  # 認証・利用規約未同意など
            raise SystemExit(
                "話者分離モデルを読み込めませんでした。\n"
                "  1. https://huggingface.co/pyannote/speaker-diarization-community-1 で利用条件に同意\n"
                "  2. `uv run hf auth login` でトークンを登録\n"
                f"  (詳細: {type(e).__name__}: {e})\n"
                "話者分離なしで実行する場合は --no-diarize を付けてください。"
            )
        if pipe is None:
            raise SystemExit("話者分離モデルを読み込めませんでした (利用条件への同意・トークンを確認してください)")
        pipe.to(torch.device("cuda"))
        self.pipe = pipe

    def run_chunk(self, audio: np.ndarray) -> tuple[list[list], dict[str, list[float]]]:
        import torch

        wav = torch.from_numpy(np.ascontiguousarray(audio)).float().unsqueeze(0)
        out = self.pipe({"waveform": wav, "sample_rate": SR}, min_speakers=1, max_speakers=self.cfg.max_speakers)
        diar = out.speaker_diarization
        excl = out.exclusive_speaker_diarization
        turns = [[round(s.start, 2), round(s.end, 2), spk] for s, _, spk in excl.itertracks(yield_label=True)]
        embs: dict[str, list[float]] = {}
        if out.speaker_embeddings is not None:
            for label, vec in zip(diar.labels(), out.speaker_embeddings):
                if np.all(np.isfinite(vec)):
                    embs[label] = [float(x) for x in vec]
        return turns, embs

    def run(self, audio: np.ndarray) -> list[dict]:
        """[{offset, turns: [[start, end, local_label]], embeddings: {local_label: vec}}, ...]

        turns の時刻はファイル先頭からの秒。
        """
        chunk = int(self.cfg.chunk_minutes * 60 * SR)
        n = max(1, -(-len(audio) // chunk))
        # 最後のチャンクが短すぎると話者埋め込みが不安定なので前のチャンクに吸収
        bounds = [(i * chunk, min((i + 1) * chunk, len(audio))) for i in range(n)]
        if len(bounds) > 1 and bounds[-1][1] - bounds[-1][0] < 3 * 60 * SR:
            bounds[-2] = (bounds[-2][0], bounds[-1][1])
            bounds.pop()
        result = []
        t0 = time.time()
        for i, (a, b) in enumerate(bounds):
            print(f"\r  話者分離 {i + 1}/{len(bounds)} チャンク   ", end="", flush=True)
            turns, embs = self.run_chunk(audio[a:b])
            off = a / SR
            for t in turns:
                t[0] = round(t[0] + off, 2)
                t[1] = round(t[1] + off, 2)
            result.append({"offset": off, "turns": turns, "embeddings": embs})
        print(f"\r  話者分離完了 {len(bounds)} チャンク ({time.time() - t0:.0f} 秒)      ", flush=True)
        return result
