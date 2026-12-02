"""mojioko コマンド

  mojioko run [音声ファイル...]        recordings/ (または指定ファイル) を処理して output/ に Markdown を出す
  mojioko speakers [日付]              その日の話者一覧と発言例を表示 (名前付けの手がかり)
  mojioko name 日付 話者1=田中 ...     話者に名前を付けて声を登録。以後は自動で名前が付く
  mojioko enroll 田中 声.m4a           本人だけが話している録音から声を登録
  mojioko forget 田中                  登録した声を削除
  mojioko render [日付]                キャッシュから Markdown を作り直す (設定変更後など)
"""

from __future__ import annotations

import argparse
import gc
import json
import sys
from datetime import datetime
from pathlib import Path

from . import audio
from .config import Config
from .render import build_day
from .speakers import UNKNOWN, Profiles


def _cache_path(cfg: Config, f: Path) -> Path:
    st = f.stat()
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


def _render(cfg: Config, days: list[str], fresh: bool = False) -> None:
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


def _resolve_day(cfg: Config, day: str | None) -> str:
    if day:
        return day
    cached = _all_cached(cfg)
    if not cached:
        raise SystemExit("まだ処理済みの録音がありません。先に `mojioko run` を実行してください。")
    return max(cached)


# ---------------------------------------------------------------- commands


def cmd_run(cfg: Config, args) -> None:
    if args.files:
        files = [Path(f) for f in args.files]
    else:
        cfg.recordings_dir.mkdir(parents=True, exist_ok=True)
        files = sorted(p for p in cfg.recordings_dir.iterdir() if p.suffix.lower() in audio.AUDIO_EXTS)
    files = [f for f in files if f.exists()]
    if not files:
        raise SystemExit(f"音声ファイルがありません。{cfg.recordings_dir} に録音を置いてください。")
    if args.start and len(files) != 1:
        raise SystemExit("--start はファイルを 1 つだけ指定したときに使えます。")

    entries: list[tuple[Path, Path, dict]] = []
    for f in files:
        cp = _cache_path(cfg, f)
        it = _load_json(cp) if cp.exists() and not args.force else {}
        if not it:
            dur = audio.duration(f)
            st, how = audio.start_time(f, dur)
            it = {"file": f.name, "start": st.isoformat(timespec="seconds"), "start_source": how, "duration": round(dur, 2)}
        if args.start:
            it["start"] = datetime.fromisoformat(args.start).isoformat(timespec="seconds")
            it["start_source"] = "--start"
        _save_json(cp, it)
        entries.append((f, cp, it))
        st = datetime.fromisoformat(it["start"])
        print(f"{f.name}: 開始 {st:%Y-%m-%d %H:%M:%S}（{it['start_source']}）長さ {it['duration'] / 60:.0f} 分")

    # 1) 文字起こし (モデルは 1 回だけ読み込む)
    todo = [e for e in entries if "segments" not in e[2]]
    if todo:
        from .transcribe import Transcriber

        tr = Transcriber(cfg)
        for f, cp, it in todo:
            print(f"[文字起こし] {f.name}")
            it["segments"] = tr.run(audio.load(f))
            it["whisper_model"] = cfg.whisper_model
            _save_json(cp, it)
        del tr
        gc.collect()

    # 2) 話者分離
    if not args.no_diarize:
        todo = [e for e in entries if e[2].get("diarization") is None]
        if todo:
            from .diarize import Diarizer

            di = Diarizer(cfg)
            for f, cp, it in todo:
                print(f"[話者分離] {f.name}")
                it["diarization"] = di.run(audio.load(f))
                _save_json(cp, it)

    # 3) Markdown
    _render(cfg, [it["start"][:10] for _, _, it in entries], fresh=args.force)


def cmd_render(cfg: Config, args) -> None:
    _render(cfg, args.days or list(_all_cached(cfg)), fresh=args.renumber)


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
