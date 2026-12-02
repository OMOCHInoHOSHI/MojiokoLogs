"""設定ファイル (mojioko.toml) の読み込み。無ければ既定値で動く。"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    # 入出力
    recordings_dir: Path = ROOT / "recordings"
    output_dir: Path = ROOT / "output"
    cache_dir: Path = ROOT / "work" / "cache"
    speakers_file: Path = ROOT / "speakers.json"

    # 文字起こし
    # large-v3-turbo は高速・高精度。最高精度を優先するなら "large-v3"
    whisper_model: str = "large-v3-turbo"
    whisper_backend: str = "auto"  # "auto" / "mlx" / "faster-whisper"
    device: str = "auto"  # "auto" / "cuda" / "mps" / "cpu"
    batch_size: int = 8
    beam_size: int = 5
    # チーム固有の単語（プロジェクト名・人名・技術用語）。認識精度が上がる
    hotwords: list[str] = field(default_factory=list)

    # 複数マイクの同期・音漏れ除去
    sync_max_offset_sec: float = 600.0  # 自動時刻同期で探索する最大ズレ秒数 (10分)
    sync_min_corr: float = 0.25  # これ以上の相互相関があるときだけ時刻補正を適用
    dedup_window_sec: float = 1.5  # 重複発言とみなす時間窓
    dedup_db_margin: float = 3.0  # 音量差がこれ以上なら音漏れとみなす (dB)
    dedup_text_sim: float = 0.45  # 別話者でもテキスト類似度がこれ以上＋音量差なら音漏れ

    # 自動録音・タイマー
    record_chunk_minutes: float = 30.0  # 録音時の自動ファイル分割間隔
    remind_time: str = "15:00"  # 録音継続中のリマインド通知時刻 HH:MM (空文字で無効)
    auto_stop_time: str = "17:00"  # 強制録音終了時刻 HH:MM (空文字で無効)
    auto_run_on_stop: bool = True  # 録音終了時に自動で `mojioko run` を実行するか
    auto_summarize: bool = True  # 文字起こし完了時に要約生成を行うか
    # 外部AI CLIコマンド。空の場合はローカルルールベース抽出＋プロンプト案内にフォールバック
    summarize_cmd: str = ""

    # 話者分離 (pyannote)
    diarization_model: str = "pyannote/speaker-diarization-community-1"
    chunk_minutes: float = 20.0  # 長時間音声をこの長さに区切って話者分離する
    max_speakers: int = 10  # 1チャンク内の最大話者数
    # 区切りをまたいで同じ人とみなす声の類似度 (0〜1)。
    # 別人がまとめられる → 上げる / 同じ人が分かれる → 下げる
    match_threshold: float = 0.6

    # 出力
    title: str = "チーム開発 文字起こし"
    merge_gap_sec: float = 1.5  # 同じ話者の発言をつなげる間隔
    max_utterance_sec: float = 60.0  # 1つの発言ブロックの最大長
    break_marker_min: float = 5.0  # これ以上の無録音区間を明示する

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        path = path or ROOT / "mojioko.toml"
        cfg = cls()
        if not path.exists():
            return cfg
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        flat: dict = {}
        for k, v in data.items():
            if isinstance(v, dict):
                flat.update(v)
            else:
                flat[k] = v
        known = {f.name: f for f in fields(cls)}
        for k, v in flat.items():
            if k not in known:
                raise SystemExit(f"mojioko.toml: 不明な設定項目 '{k}'")
            if isinstance(getattr(cfg, k), Path):
                v = Path(v)
                if not v.is_absolute():
                    v = ROOT / v
            setattr(cfg, k, v)
        return cfg
