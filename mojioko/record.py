"""バックグラウンド録音・自動ファイル分割・時刻監視（15時通知 / 17時自動終了）・複数PC連動モジュール。"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import queue
import signal
import struct
import subprocess
import sys
import time
import wave
from datetime import datetime, time as dt_time
from pathlib import Path
from typing import Any

from .config import Config

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2  # 16-bit PCM


def _work_dir(cfg: Config) -> Path:
    return cfg.cache_dir.parent


def _state_file(cfg: Config) -> Path:
    return _work_dir(cfg) / "recorder_state.json"


def _stop_flag_file(cfg: Config) -> Path:
    return _work_dir(cfg) / "recorder_stop.flag"


def _control_command_file(cfg: Config) -> Path:
    return cfg.recordings_dir / "_control" / "command.json"


def _read_state(cfg: Config) -> dict[str, Any]:
    path = _state_file(cfg)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_state(cfg: Config, state: dict[str, Any]) -> None:
    path = _state_file(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _is_pid_running(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if sys.platform == "win32":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(int(pid), 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False


def _terminate_pid(pid: int | None) -> None:
    if not pid or not _is_pid_running(pid):
        return
    try:
        if sys.platform == "win32":
            PROCESS_TERMINATE = 0x0001
            handle = ctypes.windll.kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
            if handle:
                try:
                    ctypes.windll.kernel32.TerminateProcess(handle, 1)
                finally:
                    ctypes.windll.kernel32.CloseHandle(handle)
        else:
            os.kill(int(pid), signal.SIGTERM)
    except Exception:
        pass


def _parse_hhmm(time_str: str | None) -> dt_time | None:
    if not time_str or not time_str.strip():
        return None
    parts = time_str.strip().split(":")
    if len(parts) < 2:
        return None
    try:
        return dt_time(int(parts[0]), int(parts[1]), int(parts[2]) if len(parts) > 2 else 0)
    except ValueError:
        return None


def check_schedule(
    now: datetime,
    started_at: datetime,
    remind_time: str,
    auto_stop_time: str,
    reminded: bool,
) -> tuple[bool, bool]:
    """現在時刻と開始時刻から (should_remind, should_stop) を判定する純粋関数。"""
    should_remind = False
    should_stop = False

    r_time = _parse_hhmm(remind_time)
    if r_time is not None and not reminded:
        remind_dt = datetime.combine(started_at.date(), r_time)
        if started_at < remind_dt <= now:
            should_remind = True

    s_time = _parse_hhmm(auto_stop_time)
    if s_time is not None:
        stop_dt = datetime.combine(started_at.date(), s_time)
        if (started_at < stop_dt <= now) or (now.date() > started_at.date()):
            should_stop = True

    return should_remind, should_stop


def send_notification(title: str, message: str, cfg: Config | None = None) -> None:
    """OSデスクトップ通知を送信し、標準出力および状態ファイル（cfg指定時）に記録する。"""
    print(f"[通知] {title}: {message}", flush=True)

    if cfg is not None:
        state = _read_state(cfg)
        if state:
            state["last_notification"] = f"{title}: {message}"
            try:
                _write_state(cfg, state)
            except Exception:
                pass

    try:
        if sys.platform == "darwin":
            safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
            safe_msg = message.replace("\\", "\\\\").replace('"', '\\"')
            script = f'display notification "{safe_msg}" with title "{safe_title}"'
            subprocess.run(["osascript", "-e", script], check=False, timeout=5)
        elif sys.platform == "win32":
            # PowerShell BalloonTip / コンソール非ブロッキング通知（エラーにならない安全な実行）
            ps_script = (
                "[void][System.Reflection.Assembly]::LoadWithPartialName('System.Windows.Forms');"
                "$n = New-Object System.Windows.Forms.NotifyIcon;"
                "$n.Icon = [System.Drawing.SystemIcons]::Information;"
                "$n.Visible = $true;"
                f"$n.ShowBalloonTip(5000, {json.dumps(title)}, {json.dumps(message)}, "
                "[System.Windows.Forms.ToolTipIcon]::Info);"
            )
            subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except Exception:
        pass


def write_control_command(cfg: Config, action: str, **extra: Any) -> Path:
    """複数PC連動用のコマンドファイル recordings/_control/command.json を書き出す。"""
    cmd_path = _control_command_file(cfg)
    cmd_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "action": action,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        **extra,
    }
    tmp = cmd_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(cmd_path)
    return cmd_path


def read_control_command(cfg: Config) -> dict[str, Any]:
    """複数PC連動用のコマンドファイルを読む。"""
    cmd_path = _control_command_file(cfg)
    if not cmd_path.exists():
        return {}
    try:
        return json.loads(cmd_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _finalize_part_file(part_path: Path) -> Path | None:
    """残存または書き込み完了した .wav.part ファイルを .wav にアトミックリネームする。"""
    if not part_path.exists():
        return None
    final_path = part_path.with_name(part_path.name[:-5]) if part_path.name.endswith(".part") else part_path
    try:
        if part_path.stat().st_size < 44:
            part_path.unlink(missing_ok=True)
            return None
        # waveで開けるか簡易検証
        with wave.open(str(part_path), "rb") as wf:
            if wf.getnframes() == 0:
                pass
        part_path.replace(final_path)
        return final_path
    except Exception:
        # ヘッダのみでもリネーム可能な場合は救済
        try:
            if part_path.stat().st_size >= 44:
                part_path.replace(final_path)
                return final_path
        except Exception:
            pass
        return None


def get_status(cfg: Config) -> dict[str, Any]:
    """現在の録音状態を取得する。"""
    state = _read_state(cfg)
    pid = state.get("pid")
    status_str = state.get("status", "stopped")
    alive = _is_pid_running(pid) and status_str == "recording"

    started_at_str = state.get("started_at")
    elapsed_sec = 0.0
    if started_at_str:
        try:
            started_dt = datetime.fromisoformat(started_at_str)
            if alive:
                elapsed_sec = max(0.0, (datetime.now() - started_dt).total_seconds())
            elif state.get("stopped_at"):
                stopped_dt = datetime.fromisoformat(state["stopped_at"])
                elapsed_sec = max(0.0, (stopped_dt - started_dt).total_seconds())
        except Exception:
            elapsed_sec = 0.0

    # プロセスが既に死んでいるのに status が recording のままなら状態を補正
    if status_str == "recording" and not alive:
        current_part = state.get("current_part")
        completed = list(state.get("completed_files", []))
        if current_part:
            finalized = _finalize_part_file(Path(current_part))
            if finalized and str(finalized) not in completed:
                completed.append(str(finalized))
        state["status"] = "stopped"
        state["current_part"] = None
        state["completed_files"] = completed
        try:
            _write_state(cfg, state)
        except Exception:
            pass

    return {
        "running": alive,
        "pid": pid if alive else None,
        "mic": state.get("mic", ""),
        "started_at": started_at_str,
        "elapsed_sec": round(elapsed_sec, 1),
        "current_part": state.get("current_part") if alive else None,
        "completed_files": state.get("completed_files", []),
        "remind_time": state.get("remind_time", getattr(cfg, "remind_time", "15:00")),
        "auto_stop_time": state.get("auto_stop_time", getattr(cfg, "auto_stop_time", "17:00")),
        "reminded": state.get("reminded", False),
        "status": "recording" if alive else state.get("status", "stopped"),
        "last_notification": state.get("last_notification"),
        "error": state.get("error"),
    }


def start_recording(
    cfg: Config,
    mic: str = "",
    chunk_minutes: float | None = None,
    remind_time: str | None = None,
    auto_stop_time: str | None = None,
    device: int | str | None = None,
    background: bool = True,
    broadcast: bool = False,
    mock_audio: bool = False,
    auto_run_on_stop: bool | None = None,
) -> dict[str, Any]:
    """録音を開始する。既に録音中ならエラーメッセージを添えて現在の状態を返す。"""
    current = get_status(cfg)
    if current["running"]:
        msg = f"既に録音中です (PID: {current['pid']}, mic: {current['mic'] or '既定'})"
        print(msg)
        return {**current, "error": msg, "already_running": True}

    eff_mic = mic if mic != "" else getattr(cfg, "mic_name", "")
    eff_chunk = chunk_minutes if chunk_minutes is not None else float(getattr(cfg, "record_chunk_minutes", 30.0))
    eff_remind = remind_time if remind_time is not None else str(getattr(cfg, "remind_time", "15:00"))
    eff_stop = auto_stop_time if auto_stop_time is not None else str(getattr(cfg, "auto_stop_time", "17:00"))
    eff_device = device if device is not None else getattr(cfg, "record_device", None)
    eff_auto_run = (
        auto_run_on_stop
        if auto_run_on_stop is not None
        else bool(getattr(cfg, "auto_run_on_stop", False))
    )

    _stop_flag_file(cfg).unlink(missing_ok=True)

    if broadcast:
        write_control_command(cfg, "start", mic=eff_mic)

    if not background:
        _run_worker(
            cfg=cfg,
            mic=eff_mic,
            chunk_minutes=eff_chunk,
            remind_time=eff_remind,
            auto_stop_time=eff_stop,
            device=eff_device,
            mock_audio=mock_audio,
            auto_run_on_stop=eff_auto_run,
        )
        return get_status(cfg)

    # 古い状態ファイルを一旦クリアして新しいワーカーの起動を待つ
    _state_file(cfg).unlink(missing_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "mojioko.record",
        "--worker",
        "--recordings-dir",
        str(cfg.recordings_dir),
        "--cache-dir",
        str(cfg.cache_dir),
        "--output-dir",
        str(cfg.output_dir),
        "--mic",
        str(eff_mic),
        "--chunk-minutes",
        str(eff_chunk),
        "--remind-time",
        str(eff_remind),
        "--auto-stop-time",
        str(eff_stop),
    ]
    if eff_device is not None and str(eff_device) != "":
        cmd.extend(["--device", str(eff_device)])
    if mock_audio or os.environ.get("MOJIOKO_MOCK_AUDIO") == "1":
        cmd.append("--mock-audio")
    if eff_auto_run:
        cmd.append("--auto-run-on-stop")

    popen_kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        DETACHED_PROCESS = 0x00000008
        popen_kwargs["creationflags"] = CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)

    # work/recorder_state.json が作られるのを最大3秒待機
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if _state_file(cfg).exists():
            st = _read_state(cfg)
            if st.get("pid") == proc.pid and st.get("status") in ("recording", "error"):
                break
        if proc.poll() is not None:
            break
        time.sleep(0.05)

    return get_status(cfg)


def stop_recording(
    cfg: Config,
    run_after: bool | None = None,
    broadcast: bool = False,
) -> dict[str, Any]:
    """録音を停止し、現在の .part ファイルを確定ファイルにリネームして結果辞書を返す。"""
    if broadcast:
        write_control_command(cfg, "stop")

    state_before = _read_state(cfg)
    pid = state_before.get("pid")
    was_running = _is_pid_running(pid)

    flag_file = _stop_flag_file(cfg)
    flag_file.parent.mkdir(parents=True, exist_ok=True)
    flag_file.write_text(datetime.now().isoformat(timespec="seconds"), encoding="utf-8")

    if was_running:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if not _is_pid_running(pid):
                break
            st = _read_state(cfg)
            if st.get("status") == "stopped":
                break
            time.sleep(0.05)

        if _is_pid_running(pid):
            _terminate_pid(pid)
            time.sleep(0.1)

    state = _read_state(cfg)
    completed: list[str] = list(state.get("completed_files", []))
    current_part = state.get("current_part")
    if current_part:
        finalized = _finalize_part_file(Path(current_part))
        if finalized and str(finalized) not in completed:
            completed.append(str(finalized))

    state["status"] = "stopped"
    state["current_part"] = None
    state["completed_files"] = completed
    state["stopped_at"] = datetime.now().isoformat(timespec="seconds")
    try:
        _write_state(cfg, state)
    except Exception:
        pass

    flag_file.unlink(missing_ok=True)

    should_run = (
        run_after
        if run_after is not None
        else bool(getattr(cfg, "auto_run_on_stop", False))
    )
    if should_run and completed:
        try:
            subprocess.Popen(
                [sys.executable, "-m", "mojioko.cli", "run"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass

    status = get_status(cfg)
    status["was_running"] = was_running
    return status


class _ChunkWriter:
    """1チャンク分の .wav.part 書き込みとアトミックな確定リネームを管理するクラス。"""

    def __init__(self, target_dir: Path, started_at: datetime) -> None:
        target_dir.mkdir(parents=True, exist_ok=True)
        base_name = started_at.strftime("%Y%m%d_%H%M%S")
        final_path = target_dir / f"{base_name}.wav"
        suffix_idx = 1
        while final_path.exists() or final_path.with_name(final_path.name + ".part").exists():
            final_path = target_dir / f"{base_name}_{suffix_idx:02d}.wav"
            suffix_idx += 1

        self.final_path = final_path
        self.part_path = final_path.with_name(final_path.name + ".part")
        self.started_at = started_at
        self._wf = wave.open(str(self.part_path), "wb")
        self._wf.setnchannels(CHANNELS)
        self._wf.setsampwidth(SAMPLE_WIDTH)
        self._wf.setframerate(SAMPLE_RATE)
        self.frames_written = 0

    def write_pcm(self, data: bytes) -> None:
        if not data:
            return
        self._wf.writeframes(data)
        self.frames_written += len(data) // (CHANNELS * SAMPLE_WIDTH)

    def close_and_finalize(self) -> Path:
        try:
            self._wf.close()
        except Exception:
            pass
        self.part_path.replace(self.final_path)
        return self.final_path


def _generate_mock_pcm(duration_sec: float = 0.1, freq: float = 440.0, phase_offset: int = 0) -> bytes:
    """テスト用の16kHz 16bit mono PCMデータ（微弱なサイン波）を生成する。"""
    n_samples = max(1, int(SAMPLE_RATE * duration_sec))
    amplitude = 1000
    samples = [
        int(amplitude * math.sin(2.0 * math.pi * freq * ((phase_offset + i) / SAMPLE_RATE)))
        for i in range(n_samples)
    ]
    return struct.pack(f"<{n_samples}h", *samples)


def _run_worker(
    cfg: Config,
    mic: str = "",
    chunk_minutes: float = 30.0,
    remind_time: str = "15:00",
    auto_stop_time: str = "17:00",
    device: int | str | None = None,
    mock_audio: bool = False,
    auto_run_on_stop: bool = False,
) -> None:
    """バックグラウンド録音ワーカー本体。"""
    target_dir = cfg.recordings_dir / mic if mic else cfg.recordings_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    started_at = datetime.now()
    worker_start_mono = time.monotonic()
    chunk_sec = max(0.5, float(chunk_minutes) * 60.0)
    reminded = False
    completed_files: list[str] = []
    stop_requested = False
    auto_stopped = False

    def _handle_sigterm(signum: int, frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGTERM, _handle_sigterm)
    signal.signal(signal.SIGINT, _handle_sigterm)

    audio_queue: queue.Queue[bytes] = queue.Queue()
    stream: Any = None
    use_mock = mock_audio or (os.environ.get("MOJIOKO_MOCK_AUDIO") == "1")

    if not use_mock:
        try:
            import sounddevice as sd

            dev_arg: int | str | None = None
            if device is not None and str(device) != "":
                try:
                    dev_arg = int(device)
                except ValueError:
                    dev_arg = str(device)

            def _callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
                audio_queue.put(bytes(indata))

            stream = sd.RawInputStream(
                samplerate=SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                device=dev_arg,
                callback=_callback,
            )
            stream.start()
        except Exception as exc:
            err_state = {
                "pid": os.getpid(),
                "mic": mic,
                "started_at": started_at.isoformat(timespec="seconds"),
                "current_part": None,
                "completed_files": [],
                "remind_time": remind_time,
                "auto_stop_time": auto_stop_time,
                "reminded": False,
                "status": "error",
                "error": f"マイク入力デバイスを開けませんでした: {exc}",
            }
            _write_state(cfg, err_state)
            return

    writer = _ChunkWriter(target_dir, started_at)
    chunk_start_mono = time.monotonic()

    state: dict[str, Any] = {
        "pid": os.getpid(),
        "mic": mic,
        "started_at": started_at.isoformat(timespec="seconds"),
        "current_part": str(writer.part_path),
        "completed_files": completed_files,
        "remind_time": remind_time,
        "auto_stop_time": auto_stop_time,
        "reminded": reminded,
        "status": "recording",
        "last_notification": None,
    }
    _write_state(cfg, state)

    last_schedule_check = 0.0
    mock_phase = 0

    try:
        while not stop_requested:
            now_mono = time.monotonic()

            # 音声データの取り出し・書き込み
            if use_mock:
                pcm = _generate_mock_pcm(duration_sec=0.1, phase_offset=mock_phase)
                mock_phase += len(pcm) // SAMPLE_WIDTH
                writer.write_pcm(pcm)
                time.sleep(0.05)
            else:
                try:
                    pcm = audio_queue.get(timeout=0.1)
                    writer.write_pcm(pcm)
                    while not audio_queue.empty():
                        writer.write_pcm(audio_queue.get_nowait())
                except queue.Empty:
                    pass

            # 停止フラグの監視（即時応答のため毎ループ確認）
            if _stop_flag_file(cfg).exists():
                stop_requested = True
                break

            # チャンク分割判定（30分経過など）
            if (time.monotonic() - chunk_start_mono) >= chunk_sec:
                # 最低1フレーム以上書き込まれていることを保証
                if writer.frames_written == 0:
                    silence = b"\x00" * (int(SAMPLE_RATE * 0.05) * SAMPLE_WIDTH * CHANNELS)
                    writer.write_pcm(_generate_mock_pcm(duration_sec=0.05) if use_mock else silence)
                final_path = writer.close_and_finalize()
                completed_files.append(str(final_path))
                writer = _ChunkWriter(target_dir, datetime.now())
                chunk_start_mono = time.monotonic()
                state["current_part"] = str(writer.part_path)
                state["completed_files"] = completed_files
                _write_state(cfg, state)

            # 1秒ごとのスケジュール & 連動コマンドチェック
            if (now_mono - last_schedule_check) >= 1.0:
                last_schedule_check = now_mono

                # 複数PC連動 _control/command.json が stop になっていないか確認
                ctrl = read_control_command(cfg)
                if ctrl.get("action") == "stop":
                    ctrl_ts = ctrl.get("timestamp")
                    if ctrl_ts:
                        try:
                            if datetime.fromisoformat(ctrl_ts) >= started_at.replace(microsecond=0):
                                stop_requested = True
                                break
                        except Exception:
                            pass

                now_dt = datetime.now()
                should_remind, should_stop = check_schedule(
                    now=now_dt,
                    started_at=started_at,
                    remind_time=remind_time,
                    auto_stop_time=auto_stop_time,
                    reminded=reminded,
                )

                if should_remind:
                    reminded = True
                    state["reminded"] = True
                    _write_state(cfg, state)
                    send_notification(
                        "MojiokoLogs 録音リマインド",
                        f"現在も録音中です（開始: {started_at.strftime('%H:%M')}）。終了する場合は録音を停止してください。",
                        cfg=cfg,
                    )
                    state["last_notification"] = _read_state(cfg).get("last_notification")

                if should_stop:
                    send_notification(
                        "MojiokoLogs 自動録音終了",
                        f"終了時刻 ({auto_stop_time}) に達したため、録音を自動停止して保存します。",
                        cfg=cfg,
                    )
                    state["last_notification"] = _read_state(cfg).get("last_notification")
                    auto_stopped = True
                    stop_requested = True
                    break
    finally:
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
            while not audio_queue.empty():
                try:
                    writer.write_pcm(audio_queue.get_nowait())
                except queue.Empty:
                    break

        if writer.frames_written == 0:
            silence = b"\x00" * (int(SAMPLE_RATE * 0.05) * SAMPLE_WIDTH * CHANNELS)
            writer.write_pcm(_generate_mock_pcm(duration_sec=0.05) if use_mock else silence)
        final_path = writer.close_and_finalize()
        if str(final_path) not in completed_files:
            completed_files.append(str(final_path))

        state["current_part"] = None
        state["completed_files"] = completed_files
        state["status"] = "stopped"
        state["stopped_at"] = datetime.now().isoformat(timespec="seconds")
        state["elapsed_sec"] = round(time.monotonic() - worker_start_mono, 1)
        _write_state(cfg, state)
        _stop_flag_file(cfg).unlink(missing_ok=True)

        if auto_stopped and (auto_run_on_stop or getattr(cfg, "auto_run_on_stop", False)):
            try:
                subprocess.Popen(
                    [sys.executable, "-m", "mojioko.cli", "run"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                pass


def run_node(
    cfg: Config,
    mic: str,
    poll_interval: float = 5.0,
    max_loops: int | None = None,
    mock_audio: bool = False,
    max_cmd_age_sec: float = 300.0,
) -> None:
    """複数PC連動ノード待機。recordings/_control/command.json を監視して録音開始・停止を連動する。"""
    print(f"[Node] 連動待機を開始しました (mic: {mic}, 監視先: {_control_command_file(cfg)})", flush=True)
    last_handled_ts: str | None = None
    loops = 0

    # 起動時点で古すぎるコマンドが残っていれば無視できるようにチェック
    init_cmd = read_control_command(cfg)
    init_ts = init_cmd.get("timestamp")
    if init_ts:
        try:
            age = (datetime.now() - datetime.fromisoformat(init_ts)).total_seconds()
            if age > max_cmd_age_sec or init_cmd.get("action") == "stop":
                last_handled_ts = init_ts
        except Exception:
            last_handled_ts = init_ts

    try:
        while True:
            cmd = read_control_command(cfg)
            action = cmd.get("action")
            ts = cmd.get("timestamp")

            if action and ts and ts != last_handled_ts:
                last_handled_ts = ts
                fresh = True
                try:
                    age = (datetime.now() - datetime.fromisoformat(ts)).total_seconds()
                    if age > max_cmd_age_sec:
                        fresh = False
                except Exception:
                    pass
                status = get_status(cfg)
                if action == "start" and fresh and not status["running"]:
                    print(f"[Node] 中央PCからの開始指示を受信 ({ts}) -> 録音を開始します (mic: {mic})", flush=True)
                    start_recording(
                        cfg,
                        mic=mic,
                        broadcast=False,
                        mock_audio=mock_audio,
                        auto_run_on_stop=False,
                    )
                elif action == "stop" and status["running"]:
                    print(f"[Node] 中央PCからの停止指示を受信 ({ts}) -> 録音を停止します", flush=True)
                    stop_recording(cfg, run_after=False, broadcast=False)

            loops += 1
            if max_loops is not None and loops >= max_loops:
                break
            time.sleep(poll_interval)
    except KeyboardInterrupt:
        status = get_status(cfg)
        if status["running"]:
            stop_recording(cfg, run_after=False, broadcast=False)
        print("\n[Node] 連動待機を終了しました。", flush=True)


def _main() -> None:
    parser = argparse.ArgumentParser(description="MojiokoLogs バックグラウンド録音ワーカー")
    parser.add_argument("--worker", action="store_true", help="バックグラウンド録音ワーカーとして起動")
    parser.add_argument("--recordings-dir", type=Path, default=None)
    parser.add_argument("--cache-dir", type=Path, default=None)
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--mic", type=str, default="")
    parser.add_argument("--chunk-minutes", type=float, default=30.0)
    parser.add_argument("--remind-time", type=str, default="15:00")
    parser.add_argument("--auto-stop-time", type=str, default="17:00")
    parser.add_argument("--device", type=str, default=None)
    parser.add_argument("--mock-audio", action="store_true", help="テスト用ダミー音声で録音")
    parser.add_argument("--auto-run-on-stop", action="store_true", help="自動停止時に文字起こしを実行")
    args = parser.parse_args()

    cfg = Config.load()
    if args.recordings_dir is not None:
        cfg.recordings_dir = args.recordings_dir
    if args.cache_dir is not None:
        cfg.cache_dir = args.cache_dir
    if args.output_dir is not None:
        cfg.output_dir = args.output_dir

    if args.worker:
        _run_worker(
            cfg=cfg,
            mic=args.mic,
            chunk_minutes=args.chunk_minutes,
            remind_time=args.remind_time,
            auto_stop_time=args.auto_stop_time,
            device=args.device,
            mock_audio=args.mock_audio,
            auto_run_on_stop=args.auto_run_on_stop,
        )


if __name__ == "__main__":
    _main()
