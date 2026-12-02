"""日本語文字起こし (単語タイムスタンプ付き)。

Apple Silicon Mac では mlx-whisper、それ以外では faster-whisper を使う。
"""

from __future__ import annotations

import gc
import platform
import sys
import time

import numpy as np

from .audio import SR
from .config import Config


def _fmt(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def _mlx_repo(model_name: str) -> str:
    """mlx-whisper 用の Hugging Face リポジトリ名を返す。"""
    name = model_name.strip()
    if "/" in name:
        return name
    if name == "large-v3-turbo":
        return "mlx-community/whisper-large-v3-turbo"
    if name == "large-v3":
        return "mlx-community/whisper-large-v3-mlx"
    # mlx-community の命名慣例 (例: whisper-medium-mlx)
    return f"mlx-community/whisper-{name}-mlx"


def _mlx_available() -> bool:
    try:
        import mlx_whisper  # noqa: F401
    except Exception:
        return False
    return True


class Transcriber:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._closed = False
        self.pipe = None
        self.repo = ""
        self.backend = self._select_backend()

        if self.backend == "mlx":
            import mlx_whisper

            self._mlx = mlx_whisper
            self.repo = _mlx_repo(cfg.whisper_model)
            print(f"  文字起こしモデル読み込み: {self.repo} (mlx-whisper)", flush=True)
        else:
            import torch  # noqa: F401  torch 同梱の cuBLAS/cuDNN を先に読み込ませる
            from faster_whisper import BatchedInferencePipeline, WhisperModel

            device, compute_type = self._faster_whisper_device(torch)
            print(
                f"  文字起こしモデル読み込み: {cfg.whisper_model} "
                f"(faster-whisper / {device} / {compute_type})",
                flush=True,
            )
            model = WhisperModel(cfg.whisper_model, device=device, compute_type=compute_type)
            self.pipe = BatchedInferencePipeline(model)

    def _select_backend(self) -> str:
        requested = (self.cfg.whisper_backend or "auto").strip().lower()
        if requested not in {"auto", "mlx", "faster-whisper"}:
            raise SystemExit(
                f"mojioko.toml: whisper_backend は 'auto' / 'mlx' / 'faster-whisper' のいずれかです (現在: {requested})"
            )
        if requested == "faster-whisper":
            return "faster-whisper"
        if requested == "mlx":
            if not _mlx_available():
                raise SystemExit(
                    "whisper_backend = 'mlx' ですが mlx-whisper を読み込めません。\n"
                    "  Apple Silicon Mac では `uv sync` でインストールされます。\n"
                    "  `uv add mlx-whisper` を実行するか、whisper_backend = 'auto' にしてください。"
                )
            return "mlx"
        # auto: Apple Silicon Mac で mlx-whisper が使えるときだけ MLX
        if sys.platform == "darwin" and platform.machine() == "arm64" and _mlx_available():
            return "mlx"
        return "faster-whisper"

    def _faster_whisper_device(self, torch) -> tuple[str, str]:
        device = (self.cfg.device or "auto").strip().lower()
        if device == "auto":
            if torch.cuda.is_available():
                return "cuda", "float16"
            print("  CUDA が使えないため CPU (int8) で文字起こしします", flush=True)
            return "cpu", "int8"
        if device == "cuda":
            return "cuda", "float16"
        if device == "cpu":
            return "cpu", "int8"
        # faster-whisper (CTranslate2) は MPS 非対応
        print(f"  faster-whisper は '{device}' に未対応のため CPU (int8) を使います", flush=True)
        return "cpu", "int8"

    def run(self, audio: np.ndarray) -> list[dict]:
        """[{start, end, text, words: [[start, end, text], ...]}, ...] を返す。"""
        if self.backend == "mlx":
            return self._run_mlx(audio)
        return self._run_faster_whisper(audio)

    def _run_mlx(self, audio: np.ndarray) -> list[dict]:
        total = len(audio) / SR
        print("  文字起こし中 (mlx-whisper) ...", flush=True)
        t0 = time.time()
        result = self._mlx.transcribe(
            audio,
            path_or_hf_repo=self.repo,
            language="ja",
            word_timestamps=True,
            condition_on_previous_text=False,
            initial_prompt=" ".join(self.cfg.hotwords) or None,
        )
        out = []
        for seg in result["segments"]:
            words = [
                [round(w["start"], 2), round(w["end"], 2), w["word"]]
                for w in (seg.get("words") or [])
            ]
            out.append(
                {
                    "start": round(seg["start"], 2),
                    "end": round(seg["end"], 2),
                    "text": seg["text"].strip(),
                    "words": words,
                }
            )
        print(
            f"  文字起こし完了 {_fmt(total)}  ({time.time() - t0:.0f} 秒)            ",
            flush=True,
        )
        return out

    def _run_faster_whisper(self, audio: np.ndarray) -> list[dict]:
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
            out.append(
                {
                    "start": round(seg.start, 2),
                    "end": round(seg.end, 2),
                    "text": seg.text.strip(),
                    "words": words,
                }
            )
            if time.time() - last > 5:
                last = time.time()
                speed = seg.end / max(time.time() - t0, 1e-6)
                sys.stdout.write(
                    f"\r  文字起こし {_fmt(seg.end)} / {_fmt(total)}  (x{speed:.0f} 速)   "
                )
                sys.stdout.flush()
        print(
            f"\r  文字起こし完了 {_fmt(total)}  ({time.time() - t0:.0f} 秒)            ",
            flush=True,
        )
        return out

    def close(self) -> None:
        """モデルと GPU / Metal のメモリを解放する。何度呼んでも安全。"""
        if getattr(self, "_closed", False):
            return
        self._closed = True
        self.pipe = None
        if hasattr(self, "_mlx"):
            self._mlx = None

        gc.collect()

        torch = sys.modules.get("torch")
        if torch is not None:
            try:
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass

        mx = sys.modules.get("mlx.core")
        if mx is not None:
            try:
                metal = getattr(mx, "metal", None)
                if metal is not None and hasattr(metal, "clear_cache"):
                    metal.clear_cache()
            except Exception:
                pass

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass
