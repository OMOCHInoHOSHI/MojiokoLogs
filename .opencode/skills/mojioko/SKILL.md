---
name: mojioko
description: MojiokoLogs で対面ミーティングの録音・文字起こし・要約を行う。「録音開始して」「録音終了して」「録音状態を確認して」「今日の文字起こし・要約をして」「今日の議事録を作って」など、MojiokoLogs の録音・文字起こし・議事録作成を求められたときに使う。
---

# mojioko（MojiokoLogs）

長時間の対面ミーティングを録音し、話者付きの日本語 Markdown と1日の要約を作る。
コマンドはすべてプロジェクトルート（Windows は `E:\cording\MojiokoLogs`、Mac は clone したフォルダ）で実行する。

## 早見表

| ユーザーの依頼 | 実行する内容 |
|---|---|
| 録音開始して | `uv run mojioko record start` |
| 録音状態を確認して | `uv run mojioko record status` |
| 録音終了して | `uv run mojioko record stop` → 自動文字起こしを待つ |
| 今日の文字起こしをして | `uv run mojioko run` |
| 今日の要約・議事録を作って | 文字起こし後に「要約の生成」を行う |

## 1. 録音を開始する

```sh
uv run mojioko record start
```

- マイクごとに保存先を分けたいときは `uv run mojioko record start --mic マイク名`
- 開始すると録音はバックグラウンドで続き、コマンド自体はすぐ戻る
- 録音ファイルは `record_chunk_minutes`（既定 30 分）ごとに自動分割される
- 録音中の 15:00 に OS 通知でリマインドし、17:00 に自動で強制終了する
  （`mojioko.toml` の `remind_time` / `auto_stop_time`。空文字 `""` にすると無効）
- 自動停止時は `auto_run_on_stop = true`（既定）なら、そのまま文字起こしまで自動実行される

OpenCode の `automation` ツールが使える場合は、保険として当日 15:00 のリマインドと 17:00 の自動停止確認を automation に登録してもよい。
ただし `mojioko record` のバックグラウンドプロセス自体も 15:00 の OS 通知と 17:00 の自動強制終了を行うため、必須ではない。

開始後は `uv run mojioko record status` で、録音中か・経過時間・マイク名・書き込み中のファイルを確認できる。

## 2. 録音状態を確認する

```sh
uv run mojioko record status
```

- `running: true` なら録音中。`started_at` からの経過時間、`mic`、`current_part` が表示される
- `running: false` なら停止済み（または録音プロセスが異常終了して状態が補正された）
- エラーがある場合は `error` にマイクを開けなかった理由などが出る。その場合はユーザーに知らせ、`--mic` や OS のマイク権限を確認する

## 3. 録音を終了して全自動処理する

```sh
uv run mojioko record stop
```

停止すると現在の録音ファイルが確定し、`auto_run_on_stop = true`（既定）なら自動的に `uv run mojioko run` が走る。
`mojioko run` は次の処理を順に行う。

1. 複数マイク間の時刻同期（`sync_max_offset_sec` / `sync_min_corr`）
2. 音漏れ・重複発言の除去（`dedup_window_sec` / `dedup_db_margin` / `dedup_text_sim`）
3. 文字起こし（Mac Apple Silicon は mlx-whisper、それ以外は faster-whisper）
4. 話者分離（pyannote）
5. `output/YYYY-MM-DD.md` の生成

自動実行はバックグラウンドで進むことがあるため、`output/` に当日の `.md` が現れるまで待つ。
すぐに結果が欲しいときは `uv run mojioko run` を明示的に実行して完了を待ってよい（処理済みファイルはスキップされる）。
処理が終わったら `uv run mojioko speakers` で話者一覧と発言例を確認し、必要ならユーザーに誰かを確認して `uv run mojioko name 日付 話者1=名前 ...` で名前を登録する。

## 4. 文字起こしだけを行いたいとき

```sh
uv run mojioko run
```

`recordings/` 内の未処理ファイルだけを処理する。特定のファイルを指定するなら `uv run mojioko run ファイル名`。
話者分離を省略したいときは `uv run mojioko run --no-diarize`。

## 5. 要約・議事録を生成する

`output/YYYY-MM-DD.md` ができたら、AI 自身が内容を読み、`prompts/analyze.md` の「1日のまとめ」の形式に従って要約を作る。

1. 当日の `output/YYYY-MM-DD.md` を読む（日付は録音開始日。当日分がなければ最新のファイルを使う）
2. 次の 4 項目でまとめる
   1. 決まったこと（いつ・誰の発言で決まったか、時刻つき）
   2. TODO（担当者・期限が出ていれば併記）
   3. 未解決の課題・保留になった話
   4. 明日以降に確認が必要なこと
3. 誤認識・話者の取り違えがある前提で読み、推測で補った箇所は「（推測）」と明記する。事実を捏造しない
4. `output/YYYY-MM-DD_summary.md` に書き出す（文字起こしと同じ日付）
5. 生成したファイルのパスと要点をユーザーに報告する

`mojioko.toml` の `auto_summarize = true` の場合は CLI 側でも要約の下書きやプロンプト案内が作られることがある。
その場合も内容を確認し、上記の形式に沿っていなければ AI が読み直して `output/YYYY-MM-DD_summary.md` を更新する。
