# MojiokoLogs

チーム開発の長時間対面ミーティング（6時間程度・複数人の別会話・席移動あり）を、**複数PC（または1台）で録音し、時刻つき・場所つき・話者名つきの日本語 Markdown と要約**にする完全無料のローカルツールです。

- Mac（M4 MacBook Air などの Apple Silicon）と Windows（NVIDIA GPU / CPU）の両対応
- 音声はすべて手元の PC で処理。有料サービスへの登録は不要
- 一度名前を付けた声は `speakers.json` に記憶され、翌日からは席が変わっても自動で名前が付く

## 操作説明（毎日の使い方）

### 方法A: OpenCode / Claude / Muse に指示するだけ（全自動・推奨）

**開始** — 「録音開始して」

（コマンドで行う場合: `uv run mojioko record start --mic テーブルA`）

- 30分ごとに自動でファイルを分割保存
- 15:00 に終了忘れのリマインド通知
- 切り忘れても 17:00 に自動で録音を止め、文字起こしまで実行

**終了** — 「録音終了して」

（コマンドで行う場合: `uv run mojioko record stop`）

録音停止から次の処理まで自動で実行します。

1. 複数マイクの時刻同期・音漏れ（重複）除去
2. 文字起こし・話者分離
3. `output/YYYY-MM-DD.md`（時刻・場所・話者名つきの文字起こし）と `output/YYYY-MM-DD_summary.md`（要約）を生成

### 方法B: 録音ファイルを置いて実行する

1. `recordings/` に音声ファイルを置く。複数台で録った場合は `recordings/テーブルA/`、`recordings/テーブルB/` のようにマイクごとのサブフォルダに分ける
2. Mac は `文字起こし.command`、Windows は `文字起こし.bat` をダブルクリック（または `uv run mojioko run`）
3. `output/YYYY-MM-DD.md` と `output/YYYY-MM-DD_summary.md` ができる

### 話者に名前を付ける（初回のみ）

1. `uv run mojioko speakers` で発言例を確認する
2. `uv run mojioko name 2026-12-03 話者1=田中 話者2=佐藤` で登録する
3. 声紋が `speakers.json` に保存され、翌日からは席を移動しても自動で名前が付く

## コマンド一覧

| コマンド | 内容 |
|---|---|
| `uv run mojioko record start [--mic 名前] [--broadcast]` | 録音を開始する |
| `uv run mojioko record stop [--broadcast]` | 録音を停止し、同期・文字起こし・要約まで実行する |
| `uv run mojioko record status` | 録音の状態を確認する |
| `uv run mojioko record node --mic 名前` | このPCを録音専用ノードとして待機させる |
| `uv run mojioko run [ファイル...]` | `recordings/`（または指定ファイル）を処理して Markdown と要約を出力する |
| `uv run mojioko speakers [日付]` | 話者一覧と発言例を表示する |
| `uv run mojioko name 日付 話者1=田中 ...` | 話者に名前を付けて声紋を登録する |
| `uv run mojioko enroll 田中 声.m4a` | 本人だけが話した録音から声紋を登録する |
| `uv run mojioko forget 田中` | 登録した声紋を削除する |
| `uv run mojioko render [日付] [--renumber]` | 保存済みの結果から Markdown と要約を作り直す（再文字起こしなし） |

## 詳細ドキュメント

- [初回セットアップ・複数PC共有設定](docs/setup.md)
- [仕組み・保存先・コンフリクト防止仕様](docs/architecture.md)
- [うまくいかないとき・調整方法](docs/troubleshooting.md)
