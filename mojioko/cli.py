"""mojioko コマンド

  mojioko run [音声ファイル...]        recordings/ (または指定ファイル) を処理して output/ に Markdown を出す
  mojioko record start|stop|status|node  バックグラウンド録音・自動分割・終了管理・複数PC連動
  mojioko speakers [日付]              その日の話者一覧と発言例を表示 (名前付けの手がかり)
  mojioko name 日付 話者1=田中 ...     話者に名前を付けて声を登録。以後は自動で名前が付く
  mojioko enroll 田中 声.m4a           本人だけが話している録音から声を登録
  mojioko forget 田中                  登録した声を削除
  mojioko render [日付]                キャッシュから Markdown を作り直す (設定変更後など)
"""

from __future__ import annotations

import argparse
import contextlib
import gc
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Iterator

from . import audio, record
from .config import ROOT, Config
from .render import build_day
from .speakers import UNKNOWN, Profiles

_SAFE_NAME_RE = re.compile(r"[^\w\-]+")
_ACTION_KEYWORDS = (
    "決定",
    "決まり",
    "方針",
    "採用",
    "進める",
    "お願い",
    "対応",
    "実装",
    "修正",
    "確認",
    "調査",
    "タスク",
    "TODO",
    "todo",
    "宿題",
    "担当",
    "期限",
    "明日",
    "来週",
    "今日中",
    "プルリク",
    "PR",
    "リリース",
    "テスト",
    "レビュー",
)


@contextlib.contextmanager
def _lock(cfg: Config) -> Iterator[None]:
    """work/mojioko.lock による二重起動防止コンテキストマネージャ。"""
    lock_path = cfg.cache_dir.parent / "mojioko.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.exists():
        try:
            data = json.loads(lock_path.read_text(encoding="utf-8"))
            pid = int(data.get("pid", 0))
        except Exception:
            try:
                pid = int(lock_path.read_text(encoding="utf-8").strip())
            except Exception:
                pid = 0
        if pid and pid != os.getpid() and record._is_pid_running(pid):
            raise SystemExit(f"別の mojioko プロセスが実行中です (PID: {pid}, lock: {lock_path})")
        lock_path.unlink(missing_ok=True)

    payload = {
        "pid": os.getpid(),
        "started_at": datetime.now().isoformat(timespec="seconds"),
    }
    lock_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    try:
        yield
    finally:
        try:
            if lock_path.exists():
                data = json.loads(lock_path.read_text(encoding="utf-8"))
                if data.get("pid") == os.getpid():
                    lock_path.unlink(missing_ok=True)
        except Exception:
            lock_path.unlink(missing_ok=True)


def _cache_path(cfg: Config, f: Path) -> Path:
    st = f.stat()
    mic = audio.mic_name(f, cfg.recordings_dir)
    if mic:
        safe_mic = _SAFE_NAME_RE.sub("_", mic).strip("_")
        if safe_mic:
            return cfg.cache_dir / f"{safe_mic}__{f.stem}-{st.st_size}-{int(st.st_mtime)}.json"
    return cfg.cache_dir / f"{f.stem}-{st.st_size}-{int(st.st_mtime)}.json"


def _load_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def _save_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def _all_cached(cfg: Config) -> dict[str, list[dict]]:
    days: dict[str, list[dict]] = {}
    if not cfg.cache_dir.exists():
        return days
    for p in sorted(cfg.cache_dir.glob("*.json")):
        it = _load_json(p)
        if "segments" not in it:
            continue
        days.setdefault(it["start"][:10], []).append(it)
    return days


def _day_state_path(cfg: Config, day: str) -> Path:
    return cfg.cache_dir.parent / "days" / f"{day}.json"


def _generate_summary(cfg: Config, day: str, out: Path, md: str) -> Path:
    """文字起こし Markdown から要約ファイル output/{day}_summary.md を生成する。"""
    summary_path = cfg.output_dir / f"{day}_summary.md"
    prompt_file = ROOT / "prompts" / "analyze.md"
    prompt_text = prompt_file.read_text(encoding="utf-8") if prompt_file.exists() else ""

    if cfg.summarize_cmd and cfg.summarize_cmd.strip():
        try:
            full_input = f"{prompt_text}\n\n---\n\n{md}" if prompt_text else md
            res = subprocess.run(
                cfg.summarize_cmd,
                input=full_input,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=True,
                capture_output=True,
                timeout=300,
            )
            if res.returncode == 0 and res.stdout.strip():
                summary_path.write_text(res.stdout.strip() + "\n", encoding="utf-8")
                print(f"→ {summary_path}")
                return summary_path
        except Exception as exc:
            print(f"[要約] 外部コマンド実行に失敗したためローカル要約にフォールバックします: {exc}")

    lines = md.splitlines()
    utt_re = re.compile(r"^\*\*(\d{2}:\d{2}:\d{2})(?:\s+\[([^\]]+)\])?(?:\s+([^*]+))?\*\*:\s*(.+)$")
    utterances: list[tuple[str, str, str, str]] = []
    table_lines: list[str] = []
    in_table = False

    for line in lines:
        if line.startswith("| 話者 |"):
            in_table = True
        if in_table:
            if line.startswith("|"):
                table_lines.append(line)
            else:
                in_table = False
        m = utt_re.match(line)
        if m:
            ts, mic_label, spk_label, text = m.groups()
            utterances.append((ts, mic_label or "", (spk_label or "").strip(), text.strip()))

    highlights: list[str] = []
    for ts, mic_label, spk_label, text in utterances:
        if any(kw in text for kw in _ACTION_KEYWORDS):
            loc = f" [{mic_label}]" if mic_label else ""
            who = f" {spk_label}" if spk_label else ""
            highlights.append(f"- **{ts}{loc}{who}**: {text}")

    if not highlights and utterances:
        top_utts = sorted(utterances, key=lambda x: -len(x[3]))[:10]
        top_utts.sort(key=lambda x: x[0])
        for ts, mic_label, spk_label, text in top_utts:
            loc = f" [{mic_label}]" if mic_label else ""
            who = f" {spk_label}" if spk_label else ""
            highlights.append(f"- **{ts}{loc}{who}**: {text}")

    out_lines: list[str] = [
        f"# {day} 要約・議事メモ",
        "",
        f"- 元ファイル: `{out.name}`",
        f"- 総発言ブロック数: {len(utterances)} 件",
        "",
    ]

    if table_lines:
        out_lines.append("## 話者別発言統計")
        out_lines.append("")
        out_lines.extend(table_lines)
        out_lines.append("")

    out_lines.append("## 決定事項・TODO・重要発言の抜粋")
    out_lines.append("")
    if highlights:
        out_lines.extend(highlights[:30])
    else:
        out_lines.append("- （該当する発言はありませんでした）")
    out_lines.append("")

    out_lines.append("## AI 詳細分析プロンプト案内")
    out_lines.append("")
    out_lines.append(
        f"より詳細な議事録・決定事項・TODO抽出を行うには、`prompts/analyze.md` と `{out.name}` を AI に渡してください。"
    )
    out_lines.append("")

    summary_path.write_text("\n".join(out_lines).rstrip() + "\n", encoding="utf-8")
    print(f"→ {summary_path}")
    return summary_path


def _render(cfg: Config, days: list[str], fresh: bool = False, summarize: bool = False) -> None:
    """fresh=True で「話者N」の番号を振り直す"""
    cached = _all_cached(cfg)
    profiles = Profiles(cfg.speakers_file)
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    for day in sorted(set(days)):
        if day not in cached:
            print(f"{day}: データがありません")
            continue
        sp = _day_state_path(cfg, day)
        prev = _load_json(sp) if sp.exists() and not fresh else None
        md, summary = build_day(day, cached[day], cfg, profiles, prev)
        out = cfg.output_dir / f"{day}.md"
        out.write_text(md, encoding="utf-8")
        _save_json(_day_state_path(cfg, day), summary)
        print(f"→ {out}")
        if summarize and cfg.auto_summarize:
            _generate_summary(cfg, day, out, md)


def _resolve_day(cfg: Config, day: str | None) -> str:
    if day:
        return day
    cached = _all_cached(cfg)
    if not cached:
        raise SystemExit("まだ処理済みの録音がありません。先に `mojioko run` を実行してください。")
    return max(cached)


# ---------------------------------------------------------------- commands


def cmd_run(cfg: Config, args) -> None:
    with _lock(cfg):
        if args.files:
            files = [Path(f) for f in args.files]
            files = [f for f in files if f.exists() and not audio.is_recording_in_progress(f)]
        else:
            cfg.recordings_dir.mkdir(parents=True, exist_ok=True)
            files = audio.discover_recordings(cfg.recordings_dir)
        if not files:
            raise SystemExit(f"音声ファイルがありません。{cfg.recordings_dir} に録音を置いてください。")
        if getattr(args, "start", None) and len(files) != 1:
            raise SystemExit("--start はファイルを 1 つだけ指定したときに使えます。")

        force = bool(getattr(args, "force", False))
        no_diarize = bool(getattr(args, "no_diarize", False))
        arg_start = getattr(args, "start", None)

        entries: list[tuple[Path, Path, dict]] = []
        for f in files:
            cp = _cache_path(cfg, f)
            it = _load_json(cp) if cp.exists() and not force else {}
            if not it:
                dur = audio.duration(f)
                st, how = audio.start_time(f, dur)
                it = {
                    "file": f.name,
                    "source": audio.source_id(f, cfg.recordings_dir),
                    "mic": audio.mic_name(f, cfg.recordings_dir),
                    "start": st.isoformat(timespec="seconds"),
                    "start_source": how,
                    "duration": round(dur, 2),
                }
            else:
                it["file"] = f.name
                it["source"] = audio.source_id(f, cfg.recordings_dir)
                it["mic"] = audio.mic_name(f, cfg.recordings_dir)
            if arg_start:
                it["start"] = datetime.fromisoformat(arg_start).isoformat(timespec="seconds")
                it["start_source"] = "--start"
            _save_json(cp, it)
            entries.append((f, cp, it))
            st = datetime.fromisoformat(it["start"])
            label = it.get("source") or f.name
            print(f"{label}: 開始 {st:%Y-%m-%d %H:%M:%S}（{it['start_source']}）長さ {it['duration'] / 60:.0f} 分")

        # 1) 文字起こし (モデルは 1 回だけ読み込む)
        todo = [e for e in entries if "segments" not in e[2]]
        if todo:
            from .transcribe import Transcriber

            tr = Transcriber(cfg)
            for f, cp, it in todo:
                label = it.get("source") or f.name
                print(f"[文字起こし] {label}")
                samples = audio.load(f)
                it["segments"] = tr.run(samples)
                it["whisper_model"] = cfg.whisper_model
                it["envelope"] = [round(float(x), 5) for x in audio.envelope(samples)]
                it["ref_db"] = audio.annotate_segment_energy(samples, it["segments"])
                _save_json(cp, it)
            if hasattr(tr, "close"):
                tr.close()
            del tr
            gc.collect()

        # キャッシュ済みだが envelope や ref_db が未計算のエントリがあれば補完
        for f, cp, it in entries:
            if "segments" in it and ("envelope" not in it or "ref_db" not in it):
                samples = audio.load(f)
                it["envelope"] = [round(float(x), 5) for x in audio.envelope(samples)]
                it["ref_db"] = audio.annotate_segment_energy(samples, it["segments"])
                _save_json(cp, it)

        # 2) 話者分離
        if not no_diarize:
            todo = [e for e in entries if e[2].get("diarization") is None]
            if todo:
                from .diarize import Diarizer

                di = Diarizer(cfg)
                for f, cp, it in todo:
                    label = it.get("source") or f.name
                    print(f"[話者分離] {label}")
                    it["diarization"] = di.run(audio.load(f))
                    _save_json(cp, it)
                if hasattr(di, "close"):
                    di.close()
                del di
                gc.collect()

        # 3) Markdown & 自動要約
        _render(cfg, [it["start"][:10] for _, _, it in entries], fresh=force, summarize=True)


def cmd_record(cfg: Config, args) -> None:
    subcmd = args.record_cmd
    if subcmd == "start":
        st = record.start_recording(
            cfg,
            mic=args.mic or "",
            chunk_minutes=args.chunk_minutes,
            remind_time=args.remind,
            auto_stop_time=args.auto_stop,
            broadcast=bool(args.broadcast),
            mock_audio=bool(args.mock_audio),
        )
        if st.get("already_running"):
            return
        if st.get("status") == "error":
            raise SystemExit(st.get("error") or "録音の開始に失敗しました。")
        mic_info = f" (mic: {st['mic']})" if st.get("mic") else ""
        print(f"録音を開始しました{mic_info} [PID: {st.get('pid')}]")
        if st.get("current_part"):
            print(f"保存先: {st['current_part']}")
    elif subcmd == "stop":
        no_run = bool(getattr(args, "no_run", False))
        # stop_recording 内部でのサブプロセス起動は抑止し、必要ならこのプロセスで直接 cmd_run を実行する
        st = record.stop_recording(
            cfg,
            run_after=False,
            broadcast=bool(args.broadcast),
        )
        completed = st.get("completed_files") or []
        print(f"録音を停止しました（確定ファイル: {len(completed)} 件）")
        for fp in completed:
            print(f"  - {fp}")
        if cfg.auto_run_on_stop and not no_run:
            existing = [Path(p) for p in completed if Path(p).exists()]
            if not existing:
                existing = audio.discover_recordings(cfg.recordings_dir)
            if existing:
                run_args = argparse.Namespace(files=[], no_diarize=False, start=None, force=False)
                cmd_run(cfg, run_args)
    elif subcmd == "status":
        st = record.get_status(cfg)
        if st.get("running"):
            mic_info = f" (mic: {st['mic']})" if st.get("mic") else ""
            print(f"状態: 録音中{mic_info} [PID: {st.get('pid')}]")
            print(f"開始時刻: {st.get('started_at')} (経過: {st.get('elapsed_sec', 0):.1f} 秒)")
            if st.get("current_part"):
                print(f"現在のファイル: {st['current_part']}")
        else:
            print(f"状態: 停止中 ({st.get('status', 'stopped')})")
            if st.get("error"):
                print(f"エラー: {st['error']}")
        completed = st.get("completed_files") or []
        if completed:
            print(f"確定済みファイル ({len(completed)} 件):")
            for fp in completed:
                print(f"  - {fp}")
    elif subcmd == "node":
        record.run_node(
            cfg,
            mic=args.mic,
            mock_audio=bool(args.mock_audio),
        )


def cmd_render(cfg: Config, args) -> None:
    _render(cfg, args.days or list(_all_cached(cfg)), fresh=args.renumber, summarize=cfg.auto_summarize)


def cmd_speakers(cfg: Config, args) -> None:
    day = _resolve_day(cfg, args.day)
    p = _day_state_path(cfg, day)
    if not p.exists():
        _render(cfg, [day])
    state = _load_json(p)
    if not state:
        print(f"{day}: 話者情報がありません (--no-diarize で処理した可能性があります)")
        return
    print(f"{day} の話者")
    for label, info in sorted(state.items(), key=lambda kv: -kv[1].get("talk_seconds", 0)):
        mark = "登録済み" if info.get("named") else ("" if label == UNKNOWN else "未登録")
        sec = info.get("talk_seconds", 0)
        print(f"\n■ {label}  発言 {sec // 60}分{sec % 60:02d}秒  {mark}")
        for s in info.get("samples", []):
            print(f"    {s}")
    print(f"\n名前を付けるには: mojioko name {day} 話者1=田中 話者2=佐藤 ...")


def cmd_name(cfg: Config, args) -> None:
    day = args.day
    p = _day_state_path(cfg, day)
    if not p.exists():
        raise SystemExit(f"{day} の処理結果がありません。")
    state = _load_json(p)
    profiles = Profiles(cfg.speakers_file)
    for pair in args.pairs:
        if "=" not in pair:
            raise SystemExit(f"'{pair}' は 話者1=田中 の形式で指定してください。")
        label, name = (x.strip() for x in pair.split("=", 1))
        info = state.get(label)
        if not info or not info.get("centroid"):
            raise SystemExit(f"{day} に '{label}' (声の情報つき) はいません。`mojioko speakers {day}` で確認してください。")
        profiles.add(name, info["centroid"])
        state.pop(label)  # 番号を固定する種から外す (名前の方で一致させる)
        print(f"{label} → {name} として声を登録しました")
    profiles.save()
    _save_json(p, state)
    _render(cfg, [day])
    cmd_speakers(cfg, argparse.Namespace(day=day))


def cmd_enroll(cfg: Config, args) -> None:
    from .diarize import Diarizer

    di = Diarizer(cfg)
    turns, embs = di.run_chunk(audio.load(Path(args.file)))
    if hasattr(di, "close"):
        di.close()
    del di
    gc.collect()
    if not embs:
        raise SystemExit("声を検出できませんでした。10 秒以上話している録音を使ってください。")
    dur: dict[str, float] = {}
    for s, e, spk in turns:
        dur[spk] = dur.get(spk, 0) + e - s
    main = max((k for k in dur if k in embs), key=lambda k: dur[k])
    if dur[main] < 5:
        print(f"注意: 発話が {dur[main]:.0f} 秒しかありません。10〜30 秒あると安定します。")
    profiles = Profiles(cfg.speakers_file)
    profiles.add(args.name, embs[main])
    profiles.save()
    print(f"{args.name} の声を登録しました（発話 {dur[main]:.0f} 秒）")


def cmd_forget(cfg: Config, args) -> None:
    profiles = Profiles(cfg.speakers_file)
    if not profiles.remove(args.name):
        raise SystemExit(f"{args.name} は登録されていません。登録済み: {', '.join(profiles.data) or 'なし'}")
    profiles.save()
    print(f"{args.name} の声を削除しました")


def main(argv: list[str] | None = None) -> None:
    try:
        sys.stdout.reconfigure(errors="replace")
    except AttributeError:
        pass
    ap = argparse.ArgumentParser(prog="mojioko", description="ミーティング録音 → 話者付き Markdown")
    ap.add_argument("--config", type=Path, help="設定ファイル (既定: mojioko.toml)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run", help="録音を処理して Markdown を出力")
    p.add_argument("files", nargs="*", help="音声ファイル (省略時は recordings/ の全ファイル)")
    p.add_argument("--no-diarize", action="store_true", help="話者分離をしない")
    p.add_argument("--start", help='録音開始時刻を指定 (例: "2026-12-02 09:00")')
    p.add_argument("--force", action="store_true", help="キャッシュを使わずやり直す")
    p.set_defaults(func=cmd_run)

    p_rec = sub.add_parser("record", help="バックグラウンド録音・自動分割・終了管理")
    rec_sub = p_rec.add_subparsers(dest="record_cmd", required=True)

    p_rec_start = rec_sub.add_parser("start", help="バックグラウンド録音を開始")
    p_rec_start.add_argument("--mic", default="", help="マイク名・場所名 (例: テーブルA)")
    p_rec_start.add_argument("--chunk-minutes", type=float, default=None, help="自動ファイル分割間隔 (分)")
    p_rec_start.add_argument("--remind", default=None, help="録音継続リマインド時刻 (HH:MM)")
    p_rec_start.add_argument("--auto-stop", default=None, help="自動録音終了時刻 (HH:MM)")
    p_rec_start.add_argument("--broadcast", action="store_true", help="共有フォルダ経由で他PCにも録音開始を指示")
    p_rec_start.add_argument("--mock-audio", action="store_true", help="テスト用ダミー音声を使用")
    p_rec_start.set_defaults(func=cmd_record)

    p_rec_stop = rec_sub.add_parser("stop", help="録音を停止")
    p_rec_stop.add_argument("--no-run", action="store_true", help="停止後の自動文字起こし (mojioko run) を行わない")
    p_rec_stop.add_argument("--broadcast", action="store_true", help="共有フォルダ経由で他PCにも録音停止を指示")
    p_rec_stop.set_defaults(func=cmd_record)

    p_rec_status = rec_sub.add_parser("status", help="現在の録音状態を表示")
    p_rec_status.set_defaults(func=cmd_record)

    p_rec_node = rec_sub.add_parser("node", help="複数PC連動ノード待機モードで起動")
    p_rec_node.add_argument("--mic", required=True, help="このPCのマイク名・場所名 (例: テーブルB)")
    p_rec_node.add_argument("--mock-audio", action="store_true", help="テスト用ダミー音声を使用")
    p_rec_node.set_defaults(func=cmd_record)

    p = sub.add_parser("render", help="キャッシュから Markdown を作り直す")
    p.add_argument("days", nargs="*", help="日付 (例: 2026-12-02)。省略時は全日")
    p.add_argument("--renumber", action="store_true", help="「話者N」の番号を振り直す (しきい値を変えた後など)")
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("speakers", help="話者一覧と発言例")
    p.add_argument("day", nargs="?", help="日付 (省略時は最新)")
    p.set_defaults(func=cmd_speakers)

    p = sub.add_parser("name", help="話者に名前を付けて声を登録")
    p.add_argument("day")
    p.add_argument("pairs", nargs="+", metavar="話者N=名前")
    p.set_defaults(func=cmd_name)

    p = sub.add_parser("enroll", help="本人の声だけの録音から声を登録")
    p.add_argument("name")
    p.add_argument("file")
    p.set_defaults(func=cmd_enroll)

    p = sub.add_parser("forget", help="登録した声を削除")
    p.add_argument("name")
    p.set_defaults(func=cmd_forget)

    args = ap.parse_args(argv)
    args.func(Config.load(args.config), args)


if __name__ == "__main__":
    main()
