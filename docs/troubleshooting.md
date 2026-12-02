# うまくいかないとき

設定を変えたら、まず軽い作り直しを試します。

```bash
uv run mojioko render --renumber   # 話者の番号を振り直す（再文字起こしなし）
uv run mojioko run --force         # 録音からやり直す（時間がかかる）
```

| 変えた設定 | 反映方法 |
|---|---|
| `match_threshold` / `max_speakers` | `uv run mojioko render --renumber` |
| `sync_*` / `dedup_*` | `uv run mojioko run --force` |
| `hotwords` / `whisper_model` | `uv run mojioko run --force` |
| 録音・タイマー系 | 次回の録音から |

## 話者名が正しく付かない

### 別の人が同じ名前になる

声紋の照合が緩すぎます。`mojioko.toml` を上げます。

```toml
match_threshold = 0.65   # 0.65〜0.7
```

```bash
uv run mojioko render --renumber
```

### 同じ人が「話者3」「話者5」に分かれる

照合が厳しすぎます。下げます。

```toml
match_threshold = 0.55   # 0.5〜0.55
```

```bash
uv run mojioko render --renumber
```

それでも分かれる場合は、両方に同じ名前を付けます。

```bash
uv run mojioko name 2026-12-03 話者3=田中 話者5=田中
```

### 席を移動したら別人になる

- `match_threshold` を 0.5〜0.55 に下げる
- 移動先で声を追加登録する（10〜30秒、本人だけが話している録音）

  ```bash
  uv run mojioko enroll 田中 席移動後の声.m4a
  ```

- 登録は最大10件まで保持されるので、複数の席・マイクで登録しておくと安定します

### 「不明」が多い

- 3秒未満の短い発言は声紋が安定せず「不明」になりやすい。現状の仕様です
- マイクを机の中央に近づけ、端の人の声が届く位置にする
- 6人以上なら全方向マイクを使う
- 1テーブルの人数が `max_speakers`（既定 10）を超えるなら上げる

### 名前を付けたのに翌日付かない

- 名前付けは中央PCで行い、`speakers.json` が中央PCにあるか確認する
- `uv run mojioko speakers` で「登録済み」になっているか確認する
- 登録し直すときは `uv run mojioko forget 田中` → `uv run mojioko name ...`

## 複数マイクの同期・重複除去

### 同じ発言が2回出る（音漏れが消えない）

音漏れと判定する条件を緩めます。

```toml
dedup_db_margin = 2.0    # 既定 3.0。小さいほど消しやすい
dedup_text_sim = 0.35    # 既定 0.45。小さいほど文字が似ていれば消す
```

```bash
uv run mojioko run --force
```

### 別テーブルの会話が消える

音漏れ判定が強すぎます。逆方向に調整します。

```toml
dedup_db_margin = 5.0    # 音量差が大きいときだけ消す
dedup_text_sim = 0.6     # 文字がほぼ同じときだけ消す
```

```bash
uv run mojioko run --force
```

- 別グループの同時会話は、話者が違い・テキストも似ておらず・音量差も小さい場合に残る設計です
- それでも消えるなら `dedup_db_margin` を 8〜10 まで上げます

### 時刻がずれる（発言の前後関係がおかしい）

```toml
sync_min_corr = 0.2      # 既定 0.25。下げると同期しやすい
```

- 逆に無関係な音で誤同期する場合は上げます（0.35〜0.5）
- 各PCの時計を自動時刻合わせにしておく
- 録音の重なりが短すぎると同期できません。開始・終了をある程度そろえる
- 全マイクに同じ声や拍手が入っているか確認する
- 探索範囲は `sync_max_offset_sec`（既定 600 秒）。これを超えるズレは補正できない

### 同期・重複除去の設定が反映されない

`render` はキャッシュから描き直すだけです。同期・重複除去は録音からやり直します。

```bash
uv run mojioko run --force
```

### 場所（マイク名）が付かない

- `recordings/テーブルA/` のようにサブフォルダへ置く
- またはファイル名の先頭を `テーブルA_20261203_0900.wav` のようにする
- フォルダ名・プレフィックスがそのまま「場所」になります

## 用語の聞き間違い

`mojioko.toml` の `hotwords` に、プロジェクト名・人名・技術用語を追加します。

```toml
hotwords = [
  "ファイアベース",
  "プルリクエスト",
  "田中",
  "佐藤",
]
```

- 20語程度まで。一般語を入れすぎると逆効果です
- 表記ゆれは、よく出る方に合わせます（「サーバ」と「サーバー」など）
- 変更後は `uv run mojioko run --force`
- 固有名詞の直しは、出力後に検索置換するのが早いこともあります

### モデルを変える

```toml
# 既定。速くて軽い（M4 MacBook Air 向き）
whisper_model = "large-v3-turbo"

# 最高精度。時間とメモリを使う
# whisper_model = "large-v3"
```

## MacBook Air のメモリ・負荷対策

- 既定の `whisper_model = "large-v3-turbo"` が最もバランスがよいです。`large-v3` に変えて重いなら戻します
- 他の重いアプリ（Docker・動画編集・大量のブラウザタブ）を閉じる
- 電源につなぎ、スリープを無効にする
- 6時間録音は20分ごとに区切って話者分離するため、一気にメモリを使いません。足りない場合は `chunk_minutes` を 10〜15 に下げる
- 文字起こしだけ先に確認したいときは `uv run mojioko run --no-diarize`
- Windows の faster-whisper でメモリ不足なら `batch_size` を 4 に下げる
- どうしても足りないときは、NVIDIA GPU 搭載の Windows PC で処理する。`work/` をコピーすれば続きから再開できます

## 録音・起動まわり

### 「二重起動」と言われる

- 別のターミナルで録音や処理が動いていないか確認する
- 動いていなければ `work/mojioko.lock` を削除して再実行する

### マイクが認識されない

- Mac: システム設定 > プライバシーとセキュリティ > マイク でターミナルを許可
- Windows: 設定 > プライバシーとセキュリティ > マイク でアプリのアクセスを許可
- `uv run mojioko record status` で `error` の内容を確認
- USB マイクは抜き差しし、別のポートを試す

### 録音が途中で切れる

- スリープ・省エネ設定を無効にする
- 充電しながら録音する
- 30分ごとの分割ファイルが残っていれば、そこまでは処理できます
- 17:00 に自動停止する仕様です。変えるなら `auto_stop_time` を変更し、無効にするなら `""` にします

### 15:00 のリマインドが来ない

- OSの通知設定でターミナル（または実行アプリ）の通知を許可する
- `remind_time` が `""` になっていないか確認する
- 通知が不要なら `remind_time = ""` で無効にできます

### 複数PCの連動が始まらない

- 全PCの `recordings/` が同じ共有フォルダを指しているか確認する
- 中央PCの `recordings/_control/command.json` が更新されているか確認する
- クラウド同期の遅延で数秒〜数十秒かかることがあります
- 各PCで `uv run mojioko record status` を確認する

### 話者分離モデルが読み込めない

- [pyannote/speaker-diarization-community-1](https://huggingface.co/pyannote/speaker-diarization-community-1) で利用規約に同意したか
- `uv run hf auth login` で **Read** トークンを登録したか
- 初回はモデルのダウンロードにネット接続が必要です
- 応急処置として `uv run mojioko run --no-diarize` で文字起こしだけ実行できます

### 要約が作られない

- `mojioko.toml` の `auto_summarize = true` を確認する
- `summarize_cmd` が空でも、ローカル抽出の下書きが生成されます
- 生成されない場合は `uv run mojioko run` を再実行する
- AI に依頼する運用なら、`output/YYYY-MM-DD.md` を読ませて `prompts/analyze.md` の形式で `output/YYYY-MM-DD_summary.md` を書かせます

### Google ドライブで競合ファイルができる

- 通常モードでは録音中に共有フォルダへ直接書かず、ローカルに録ってからコピーする
- `output/` は中央PCだけが書く
- 「〜のコピー」ファイルができたら削除し、中央PCで `uv run mojioko run` をやり直す

## 設定の早見表

| キー | 役割 | 調整の方向 |
|---|---|---|
| `match_threshold` | 声紋を同一人物とみなすしきい値（既定 0.6） | 別人が混ざる→上げる / 同一人物が分かれる→下げる |
| `max_speakers` | 1チャンクの最大話者数（既定 10） | 人数が多い→上げる |
| `whisper_model` | 文字起こしモデル（既定 `large-v3-turbo`） | 精度優先→`large-v3` / 省メモリ→`large-v3-turbo` |
| `hotwords` | 用語辞書 | 聞き間違い→追加 |
| `sync_min_corr` | 時刻同期を採用する最低相関（既定 0.25） | 同期しない→下げる / 誤同期→上げる |
| `sync_max_offset_sec` | 時刻同期で探す最大ズレ（既定 600 秒） | 大きくずれる→上げる |
| `dedup_db_margin` | 音漏れとみなす音量差（既定 3.0dB） | 消えない→下げる / 消えすぎ→上げる |
| `dedup_text_sim` | 音漏れとみなすテキスト類似度（既定 0.45） | 消えない→下げる / 消えすぎ→上げる |
| `dedup_window_sec` | 重複とみなす時間窓（既定 1.5 秒） | ズレて残る→少し上げる |
| `record_chunk_minutes` | 録音の分割間隔（既定 30 分） | 落ちるのが怖い→短くする |
