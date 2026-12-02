"""複数マイク同期・音漏れ重複除去・録音競合防止・録音スケジュールのテスト。"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import numpy as np

from mojioko import audio, record, sync
from mojioko.cli import _cache_path
from mojioko.config import ROOT, Config
from mojioko.render import build_day
from mojioko.speakers import Profiles


def _speech_like_envelope(seconds: int = 180, env_sr: int = 20, seed: int = 7) -> np.ndarray:
    """話し声のような ON/OFF を持つ 20Hz の音量エンベロープを生成する。"""
    rng = np.random.default_rng(seed)
    n = seconds * env_sr
    env = np.full(n, 1e-3, dtype=np.float32)
    t = 2 * env_sr
    while t < n - 4 * env_sr:
        dur = min(int(rng.integers(1, 6) * env_sr), n - t)
        amp = float(rng.uniform(0.05, 1.0))
        env[t : t + dur] = (amp * (0.4 + 0.6 * rng.random(dur))).astype(np.float32)
        t += dur + int(rng.integers(1, 4) * env_sr)
    return env


class SyncTest(unittest.TestCase):
    def test_estimate_offset_and_align(self) -> None:
        env_sr = 20
        delay_sec = 3.40
        delay = int(round(delay_sec * env_sr))
        ref = _speech_like_envelope(seconds=180, env_sr=env_sr)

        # 片方の内容が 3.40 秒遅れている（後発）ケース
        delayed = np.concatenate([np.full(delay, 1e-3, dtype=np.float32), ref[:-delay]])
        shift, corr = sync.estimate_offset(ref, delayed, env_sr=env_sr)
        self.assertAlmostEqual(shift, -delay_sec, delta=0.1)
        self.assertGreaterEqual(corr, 0.5)

        # 逆方向（3.40 秒先行）でも符号を含めて検出できる
        advanced = np.concatenate([ref[delay:], np.full(delay, 1e-3, dtype=np.float32)])
        shift2, corr2 = sync.estimate_offset(ref, advanced, env_sr=env_sr)
        self.assertAlmostEqual(shift2, delay_sec, delta=0.1)
        self.assertGreaterEqual(corr2, 0.5)

        # align_recordings がキャッシュ済みエンベロープから同期ズレを補正する
        start_iso = "2026-12-03T09:00:00"
        items = [
            {
                "file": "A.wav",
                "source": "テーブルA/A.wav",
                "mic": "テーブルA",
                "start": start_iso,
                "duration": 180.0,
                "envelope": ref.tolist(),
            },
            {
                "file": "B.wav",
                "source": "テーブルB/B.wav",
                "mic": "テーブルB",
                "start": start_iso,
                "duration": 180.0,
                "envelope": delayed.tolist(),
            },
        ]
        offsets = sync.align_recordings(items, env_sr=env_sr)
        self.assertAlmostEqual(offsets["テーブルA/A.wav"], 0.0, delta=0.1)
        self.assertAlmostEqual(offsets["テーブルB/B.wav"], -delay_sec, delta=0.1)

        # 補正後の B の内容時刻が A の内容時刻と一致する
        # （A の 60.0 秒時点の音は、遅れて録れている B では 63.4 秒に入っている）
        base = datetime.fromisoformat(start_iso)
        b_content_sec = 60.0 + delay_sec
        corrected_b = base + timedelta(seconds=b_content_sec + float(items[1]["sync_offset_sec"]))
        expected_a = base + timedelta(seconds=60.0)
        self.assertAlmostEqual((corrected_b - expected_a).total_seconds(), 0.0, delta=0.1)


class DedupAndRenderTest(unittest.TestCase):
    def _make_profiles(self, root: Path) -> Profiles:
        speakers = root / "speakers.json"
        speakers.write_text(
            json.dumps(
                {
                    "profiles": {
                        "田中": [[1.0, 0.0, 0.0]],
                        "佐藤": [[0.0, 1.0, 0.0]],
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return Profiles(speakers)

    def _make_items(self) -> list[dict]:
        start = "2026-12-03T09:00:00"
        return [
            {
                "file": "20261203_090000.wav",
                "source": "テーブルA/20261203_090000.wav",
                "mic": "テーブルA",
                "start": start,
                "duration": 900.0,
                "segments": [
                    {"start": 60.0, "end": 63.0, "text": "要件定義の認識合わせをします", "rel_db": -1.0},
                    {"start": 300.0, "end": 303.0, "text": "バックエンドのAPI設計を進めます", "rel_db": -1.0},
                ],
                "diarization": [
                    {
                        "turns": [[0.0, 900.0, "a_tanaka"]],
                        "embeddings": {"a_tanaka": [1.0, 0.0, 0.0]},
                    }
                ],
            },
            {
                "file": "20261203_090000.wav",
                "source": "テーブルB/20261203_090000.wav",
                "mic": "テーブルB",
                "start": start,
                "duration": 900.0,
                "segments": [
                    # ケース1: テーブルA の大音量発言の音漏れ（小音量）
                    {"start": 60.2, "end": 63.1, "text": "要件定義の認識合わせをします", "rel_db": -12.0},
                    # ケース2: 同じ時刻の別会話（別話者・別内容）
                    {"start": 300.1, "end": 303.0, "text": "フロントエンドの画面遷移を確認します", "rel_db": -1.0},
                    # ケース3: 後半に田中がテーブルBへ移動して大音量で発言
                    {"start": 600.0, "end": 603.0, "text": "結合テストの日程を調整します", "rel_db": -1.0},
                ],
                "diarization": [
                    {
                        "turns": [
                            [0.0, 200.0, "b_tanaka"],
                            [200.0, 400.0, "b_sato"],
                            [400.0, 900.0, "b_tanaka"],
                        ],
                        "embeddings": {"b_tanaka": [1.0, 0.0, 0.0], "b_sato": [0.0, 1.0, 0.0]},
                    }
                ],
            },
        ]

    def test_deduplicate_and_build_day(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            profiles = self._make_profiles(root)
            md, _summary = build_day("2026-12-03", self._make_items(), Config(), profiles)

        # ケース1: 音漏れは小音量側（テーブルB）だけが除去され、A の 1 回だけ残る
        self.assertEqual(md.count("要件定義の認識合わせをします"), 1)
        self.assertIn("[テーブルA] 田中**: 要件定義の認識合わせをします", md)
        self.assertNotIn("[テーブルB] 田中**: 要件定義の認識合わせをします", md)

        # ケース2: 同時刻でも別話者・別内容なら両方残る
        self.assertEqual(md.count("バックエンドのAPI設計を進めます"), 1)
        self.assertEqual(md.count("フロントエンドの画面遷移を確認します"), 1)
        self.assertIn("[テーブルA] 田中**: バックエンドのAPI設計を進めます", md)
        self.assertIn("[テーブルB] 佐藤**: フロントエンドの画面遷移を確認します", md)

        # ケース3: 席移動後も同じ「田中」としてテーブルB で出力される
        self.assertEqual(md.count("結合テストの日程を調整します"), 1)
        self.assertIn("[テーブルB] 田中**: 結合テストの日程を調整します", md)
        self.assertNotIn("[テーブルA] 田中**: 結合テストの日程を調整します", md)


class ConflictPreventionTest(unittest.TestCase):
    def test_conflict_prevention(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            recordings = root / "recordings"
            table_a = recordings / "テーブルA"
            table_b = recordings / "テーブルB"
            table_a.mkdir(parents=True)
            table_b.mkdir(parents=True)

            finalized = table_a / "20261203_090000.wav"
            finalized.write_bytes(b"RIFF" + b"\x00" * 64)
            in_progress = table_a / "20261203_093000.wav.part"
            in_progress.write_bytes(b"RIFF" + b"\x00" * 32)
            control = recordings / "_control" / "command.json"
            control.parent.mkdir(parents=True)
            control.write_text("{}", encoding="utf-8")

            found = audio.discover_recordings(recordings)
            self.assertEqual(found, [finalized])
            self.assertNotIn(in_progress, found)
            self.assertNotIn(control, found)

            # 同名・同サイズ・同じ更新秒でも、マイク名が違えばキャッシュは衝突しない
            cfg = Config()
            cfg.recordings_dir = recordings
            cfg.cache_dir = root / "work" / "cache"
            cfg.cache_dir.mkdir(parents=True)
            same_name_a = table_a / "0900.wav"
            same_name_b = table_b / "0900.wav"
            same_name_a.write_bytes(b"a" * 64)
            same_name_b.write_bytes(b"b" * 64)

            cache_a = _cache_path(cfg, same_name_a)
            cache_b = _cache_path(cfg, same_name_b)
            self.assertNotEqual(cache_a, cache_b)
            self.assertNotEqual(cache_a.name, cache_b.name)
            self.assertIn("テーブルA", cache_a.name)
            self.assertIn("テーブルB", cache_b.name)


class RecordScheduleAndWorkerTest(unittest.TestCase):
    def _assert_schedule(self) -> None:
        started = datetime(2026, 12, 3, 9, 0, 0)

        # 15:00 前はリマインドしない
        self.assertEqual(
            record.check_schedule(datetime(2026, 12, 3, 14, 59, 59), started, "15:00", "17:00", False),
            (False, False),
        )
        # 15:00 到達・未通知ならリマインドする
        self.assertEqual(
            record.check_schedule(datetime(2026, 12, 3, 15, 0, 0), started, "15:00", "17:00", False),
            (True, False),
        )
        # 通知済みなら再通知しない
        self.assertEqual(
            record.check_schedule(datetime(2026, 12, 3, 15, 0, 30), started, "15:00", "17:00", True),
            (False, False),
        )
        # 17:00 前は停止しない
        self.assertEqual(
            record.check_schedule(datetime(2026, 12, 3, 16, 59, 59), started, "15:00", "17:00", True),
            (False, False),
        )
        # 17:00 以降は強制終了する
        self.assertEqual(
            record.check_schedule(datetime(2026, 12, 3, 17, 0, 0), started, "15:00", "17:00", True),
            (False, True),
        )
        self.assertEqual(
            record.check_schedule(datetime(2026, 12, 3, 17, 30, 0), started, "15:00", "17:00", True),
            (False, True),
        )
        # 日付をまたいだ場合も停止する
        self.assertEqual(
            record.check_schedule(
                datetime(2026, 12, 4, 9, 0, 0),
                datetime(2026, 12, 3, 16, 0, 0),
                "15:00",
                "17:00",
                True,
            ),
            (False, True),
        )

    def test_record_schedule_and_mock_worker(self) -> None:
        self._assert_schedule()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = Config()
            cfg.recordings_dir = root / "recordings"
            cfg.cache_dir = root / "work" / "cache"
            cfg.output_dir = root / "output"

            # 子プロセスが作業ディレクトリに依存せず mojioko を import できるようにする
            env = dict(os.environ)
            env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
            with mock.patch.dict(os.environ, env, clear=False):
                status = record.start_recording(
                    cfg,
                    mic="テーブルA",
                    mock_audio=True,
                    auto_run_on_stop=False,
                )

            try:
                # ワーカー起動が多少遅れても拾えるように最大 10 秒待つ
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline and not record.get_status(cfg)["running"]:
                    time.sleep(0.1)
                status = record.get_status(cfg)
                self.assertTrue(
                    status["running"],
                    f"録音ワーカーが起動していません: {status.get('error') or status}",
                )
                self.assertIsNotNone(status["current_part"])
                self.assertTrue(str(status["current_part"]).endswith(".wav.part"))

                time.sleep(1.0)
                running_status = record.get_status(cfg)
                self.assertTrue(running_status["running"])

                stop_status = record.stop_recording(cfg, run_after=False)
            finally:
                # 失敗時もワーカーを残さない
                try:
                    if record.get_status(cfg)["running"]:
                        record.stop_recording(cfg, run_after=False)
                except Exception:
                    pass

            self.assertFalse(stop_status["running"])
            target_dir = cfg.recordings_dir / "テーブルA"
            self.assertEqual(list(target_dir.glob("*.part")), [])
            wavs = sorted(target_dir.glob("*.wav"))
            self.assertEqual(len(wavs), 1)
            self.assertTrue(wavs[0].exists())
            self.assertGreater(audio.duration(wavs[0]), 0.5)
            self.assertTrue(any(Path(p) == wavs[0] for p in stop_status["completed_files"]))


if __name__ == "__main__":
    unittest.main()
