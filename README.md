# 朝刊・夕刊パーソナルブリーフィング

GitHub Actions が 1 日 2 回起動し、Gmail で自分宛てにブリーフィングを届けます。
どのモジュールが失敗しても「取得失敗」表示で**必ず送信まで完走**します。

| 版 | 配信時刻 (JST) | 内容 |
|---|---|---|
| 朝刊 | 06:50 | 今日の天気（1時間ごと・傘・前日比）、今日の予定、課題、マーケット、ニュース、朝礼の1分小ネタ |
| 夕刊 | 18:30 | 明日の天気（1時間ごと・傘・今日比）、明日の予定、課題、本日のマーケット、今日のニュース |

## ディレクトリ構成

```
g-report/
├── main.py                       # オーケストレーター（例外隔離・描画・送信）
├── config.yaml                   # 地点・銘柄・RSS などの設定（秘密情報なし）
├── requirements.txt
├── data/
│   └── tasks.json                # 課題の手動登録ファイル
├── modules/
│   ├── utils.py                  # JST・日付表記・HTTP 共通処理
│   ├── weather.py                # ② 天気（Open-Meteo）+ ① 傘/気温アドバイス
│   ├── calendar.py               # ③ iCloud CalDAV
│   ├── tasks.py                  # ④ 課題（プロバイダ方式・ScombZ/Teams スタブ）
│   ├── news.py                   # ⑤ RSS ニュース
│   ├── stocks.py                 # ⑥ yfinance
│   ├── trivia.py                 # ⑦ Gemini → OpenAI → Wikipedia → 静的
│   └── mailer.py                 # Gmail SMTP (465/SSL)
├── templates/
│   └── briefing.html.j2          # ダーク/ライト対応カード型 HTML メール
└── .github/workflows/
    └── daily_briefing.yml        # 朝刊 21:50 UTC / 夕刊 09:30 UTC + 手動実行
```

## 耐障害性の仕組み

- `main.py` の `run_module()` が各モジュールを例外隔離して実行（import 失敗も含む）。
- さらにモジュール内部でも「地点単位・カレンダー単位・フィード単位・銘柄単位」で失敗を隔離するため、一部だけ欠けても残りは表示されます。
- テンプレート描画自体が失敗した場合もプレーンテキスト版で送信します。
- 失敗があった日は件名に `⚠️N件取得失敗` が付き、フッターに失敗モジュール名が出ます。
- メール送信だけが失敗した場合は exit code 1 になり、Actions が赤くなって GitHub から通知が届きます。

## セットアップ

### 1. リポジトリ作成

**Private リポジトリを推奨**します（設定ファイルに自宅周辺の座標が含まれるため）。
Private でも Actions の無料枠（月 2,000 分）で 1 回約 1〜2 分 × 30 日なので十分です。

```bash
git init && git add . && git commit -m "init" && git branch -M main
git remote add origin git@github.com:<you>/g-report.git && git push -u origin main
```

### 2. GitHub Repository Secrets

`Settings → Secrets and variables → Actions → New repository secret`

| Secret 名 | 必須 | 内容 |
|---|---|---|
| `GMAIL_USER` | ✅ | 送信元 Gmail アドレス（例: `you@gmail.com`） |
| `GMAIL_APP_PASSWORD` | ✅ | Gmail のアプリパスワード（16 桁、空白はあってもOK） |
| `MAIL_TO` | 任意 | 宛先。未設定なら `GMAIL_USER` 宛て。カンマ区切りで複数可。`you@gmail.com` |
| `ICLOUD_USER` | 任意 | Apple ID のメールアドレス |
| `ICLOUD_APP_PASSWORD` | 任意 | Apple の App 用パスワード |
| `SCOMBZ_USER` | 任意 | ScombZ の学籍番号（課題の自動取得） |
| `SCOMBZ_PASSWORD` | 任意 | ScombZ のパスワード |
| `GEMINI_API_KEY` | 任意 | Google AI Studio の API キー（小ネタ生成） |
| `OPENAI_API_KEY` | 任意 | Gemini 未設定/失敗時の代替 |

任意項目が未設定でもエラーにはならず、カレンダーは「未設定」案内、小ネタは Wikipedia/静的文に切り替わります。

#### アプリパスワードの取得
- **Gmail**: Google アカウントで 2 段階認証を有効化 → <https://myaccount.google.com/apppasswords> で作成
- **iCloud**: <https://account.apple.com> → サインインとセキュリティ → App 用パスワード
- **Gemini**: <https://aistudio.google.com/apikey>（無料枠あり）

### 3. 動作確認

`Actions → Daily Morning Briefing → Run workflow`
- `edition` で朝刊（morning）/ 夕刊（evening）を選択
- `dry_run` にチェック → 送信せず HTML を Artifact（`briefing-preview`）として保存
- チェックなし → 実際にメール送信

ローカルで確認する場合:

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # 値を記入
python main.py --edition morning --dry-run   # out/morning.html をブラウザで開く
python main.py --edition evening --dry-run   # out/evening.html
python main.py                               # 時刻で自動判定（12時前=朝刊）して送信
```

## カスタマイズ（すべて `config.yaml`）

### 自宅・キャンパスの座標
```yaml
weather:
  locations:
    - name: 自宅            # 1件目が前日比アドバイスの基準
      area: さいたま市見沼区
      latitude: 35.9293
      longitude: 139.6566
    - name: 豊洲キャンパス
      latitude: 35.6603
      longitude: 139.7956
```
座標は Google マップで地点を長押し → 表示される「緯度, 経度」をコピー。
重複判定（同一天気コード・最高気温差 ≤1℃・降水確率差 ≤10%）や傘判定のしきい値も同ファイルで変更できます。

### 株価・為替の銘柄
```yaml
stocks:
  color_style: jp      # jp: 上昇=赤/下落=緑, us: 上昇=緑/下落=赤
  symbols:
    - { symbol: 7203.T, name: トヨタ, decimals: 1, unit: 円 }
    - { symbol: NVDA,   name: NVIDIA, decimals: 2, unit: $ }
```
ティッカーは Yahoo Finance 表記（東証は `xxxx.T`、指数は `^N225`、為替は `USDJPY=X`）。

> 補足: 指定の `GOOGLE` は Yahoo Finance では `GOOGL`（Alphabet クラスA）に置き換えています。
> `ANT`（Anthropic）は**非上場で株価が存在しない**ため、コメントアウトしています。

### ニュース
`news.categories.*.feeds` に RSS URL を追加/削除。ロイター日本語版・日経は公開 RSS を提供していないため、
NHK と Google ニュース（日経・ロイター等の記事も含まれます）を採用しています。

### 課題
- **ScombZ から自動取得**します（`modules/scombz.py`）。公式アプリ ScombApp と同じ Mobile API でログインし、「課題・テスト一覧」ページを読み取ります。読み取りのみで、提出などの操作は一切行いません。
  - Secrets に `SCOMBZ_USER`（学籍番号）と `SCOMBZ_PASSWORD` を登録すると有効になります。
  - パスワード・トークン・セッションはログやメールに出力しません。
  - ScombZ の画面構成が変わると取得できなくなることがあります（その場合はメールに「取得失敗」と表示）。
- ScombZ 以外の課題は `data/tasks.json` に手で追加できます（締切切れは自動で非表示）。
- 24 時間以内／本日締切は赤、明日締切は黄色で表示します。
- Teams（Microsoft Graph）は `MicrosoftGraphTaskProvider` にスタブがあります。大学テナントの管理者同意が必要なため未実装です。

### 小ネタ（LLM）
- モデルは `config.yaml` の `trivia.gemini_model`（環境変数 `GEMINI_MODEL` で上書き可）。
- ※ 指定の `gemini-1.5-flash` は Google 側で提供終了済みのため、既定値は `gemini-flash-latest`（常に最新 Flash を指すエイリアス）にしています。指定モデルが 404 になった場合は、利用可能な最新の `gemini-X.Y-flash` に自動で切り替わります。

## 注意事項
- GitHub の cron は混雑時に **数分〜30 分程度遅延**することがあります。時刻ちょうどに必要なら cron を 15 分ほど早めてください。
- 配信時刻の変更は `.github/workflows/daily_briefing.yml` の cron（UTC）を編集します。夕刊の時刻を変える場合は、同ファイル内の `EDITION` 判定式にある `'30 9 * * *'` も同じ値に揃えてください。
- Public リポジトリは 60 日間コミットがないと scheduled workflow が自動停止されます（Actions 画面から再有効化可）。
- yfinance は Yahoo 側の制限で一時的に取得できない日があります（その銘柄のみ「取得失敗」表示）。
