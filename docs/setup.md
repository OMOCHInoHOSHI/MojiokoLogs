# 初回セットアップ

初回だけ必要な準備と、複数PC（Mac / Windows 混在）で録音するときの設定をまとめます。

## 必要なもの

| 項目 | 内容 |
|---|---|
| 中央PC | 文字起こし・要約を行うPC。Mac（M4 MacBook Air など Apple Silicon）または Windows（NVIDIA GPU 推奨 / CPU でも可） |
| 録音PC | マイクごとに1台。Mac / Windows 混在でよい。1台だけでも動く |
| uv | Python の実行環境。[uv の公式サイト](https://docs.astral.sh/uv/) からインストール |
| 空き容量 | 1マイク・6時間で約0.7GB。3マイクなら1日約2GB、1か月（20日）で40〜50GB程度（録音とキャッシュを含む目安） |
| Hugging Face アカウント | 話者分離モデルの利用に必要（無料） |

文字起こしをする中央PCだけが Hugging Face の設定をします。録音専用PCは `uv sync` だけで動きます。

## 1. 依存パッケージを入れる

このフォルダで次を実行します。

```bash
uv sync
```

- 初回は PyTorch など大きいパッケージをダウンロードするため、時間がかかります
- 2回目以降は不要です
- 録音にも使うPCは、すべて同じ手順で `uv sync` を済ませておきます
- Windows は NVIDIA ドライバを新しめにしておきます。`nvidia-smi` で GPU が表示されれば OK です
- ffmpeg を別途インストールする必要はありません（PyAV が音声をデコードします）

## 2. 話者分離モデルの利用規約に同意する（中央PCのみ）

1. [Hugging Face](https://huggingface.co) でアカウントを作る
2. [pyannote/speaker-diarization-community-1](https://huggingface.co/pyannote/speaker-diarization-community-1) を開き、利用条件に同意する
3. [Settings > Access Tokens](https://huggingface.co/settings/tokens) で **Read** 権限のトークンを作る
4. このフォルダでログインする

```bash
uv run hf auth login
```

表示されたらトークンを貼り付けます。トークンはそのPCの中だけに保存され、他の人に渡す必要はありません。

初回の文字起こし時にモデルが自動でダウンロードされます（ネット接続が必要）。2回目以降はオフラインでも動きます。

## 3. `hotwords` を設定する

`mojioko.toml` を開き、チーム固有の言葉を入れます。

```toml
hotwords = [
  "ファイアベース",
  "プルリクエスト",
  "田中",
  "佐藤",
]
```

- プロジェクト名・メンバー名・技術用語・造語など、聞き間違えやすい言葉を入れます
- 入れすぎると逆効果なので、20語程度までが目安です
- 一般語（「会議」「今日」など）は入れません
- 変更した後は `uv run mojioko run --force` で作り直します

## 4. マイクと録音の準備

### 共通

- 机の中央に全方向マイクを置きます。6人以上いる場合は、端の人の声が小さくならない位置にします
- 録音中はスリープしない設定にし、電源につなぎます
- 各PCの時計を自動時刻合わせにしておきます（録音後の同期精度に影響します）
- `--mic` に付ける名前（`テーブルA` など）が、出力の「場所」として残ります

### Mac

- システム設定 > プライバシーとセキュリティ > マイク で、ターミナル（または使用するアプリ）を許可します
- システム設定 > バッテリー（または省エネ）で、スリープを「しない」にします

### Windows

- 設定 > プライバシーとセキュリティ > マイク で、アプリのマイクアクセスを許可します
- 電源設定でスリープを無効にします
- `nvidia-smi` で GPU が認識されているか確認します（CPU でも動作します）

## 5. 複数PCで録音する

### 全体構成

```
[テーブルA Mac]  ─┐
[テーブルB Win]  ─┼─→ [中央PC M4 MacBook Air] → output/
[テーブルC Win]  ─┘     録音・集約・文字起こし・要約
```

- 各PCにマイクを1本つなぎ、そのPCで録ります
- 文字起こし・要約は中央PCだけで行います
- 録音専用PCは録音ファイルを置くだけで、`output/` や `speakers.json` には書き込みません

### 方法1: 共有フォルダで集める（シンプル・おすすめ）

Google ドライブ / OneDrive / Dropbox などで `recordings/` と `output/` を共有します。

1. 各PCは `recordings/テーブルA/`、`recordings/テーブルB/` のように、自分のマイク用フォルダだけに保存する
2. 録音が終わったら共有フォルダへコピーする（クラウド同期でもよい）
3. 中央PCで `uv run mojioko run` を実行する
4. `output/` は中央PCだけが書き込み、他のPCは読むだけにする

注意点:

- 録音中は共有フォルダに直接書かず、いったんローカルに録ってからコピーします。録音中の `.part` ファイルが同期されると、壊れたり競合したりするためです
- 共有フォルダは「ミラーリング（オフラインでも使える）」設定にします。クラウド上にしか実体がないファイルは処理できません
- 同じ名前のファイルが衝突しないよう、必ずPC・マイクごとにフォルダを分けます

### 方法2: 複数PCを連動して録音する（同時開始・停止）

中央PCで `--broadcast` を付けて開始します。

```bash
uv run mojioko record start --mic テーブルA --broadcast
```

録音専用PCでは、先にノードとして待機させます。

```bash
uv run mojioko record node --mic テーブルB
```

- 連動は `recordings/_control/command.json` を介して行うため、**全PCの `recordings/` を同じ共有フォルダに設定**しておきます
- `record node` を実行したPCは待機状態になり、`--broadcast` 付きの開始・停止に追従します
- 停止も中央PCから `uv run mojioko record stop --broadcast` で行います
- 録音は各PCの `recordings/<マイク名>/` に直接保存されます
- クラウド同期の遅延により、開始・停止が数秒遅れることがあります
- 録音中の `.part` ファイルは処理対象外です。停止時に確定ファイルへリネームされます

### 時刻同期のコツ

- PCの時計が数十秒ずれていても、録音後の相互相関で 0.05 秒単位に合わせます
- 極端にずれていると同期できないため、OSの自動時刻合わせは有効にしておきます
- すべてのPCの録音時間が少し重なっていれば同期できます。開始・終了はある程度そろえてください

## 6. 動作確認

1. 10秒ほど録音してみます

   ```bash
   uv run mojioko record start --mic テスト
   # 話しかける
   uv run mojioko record stop
   ```

2. `uv run mojioko speakers` で話者一覧を確認します
3. `output/` に `YYYY-MM-DD.md` と `YYYY-MM-DD_summary.md` が出ていれば成功です

うまくいかないときは [troubleshooting.md](troubleshooting.md) を見てください。
