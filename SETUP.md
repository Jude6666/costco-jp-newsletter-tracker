# コストコ価格トラッカー — セットアップガイド

## 必要なもの
- Python 3.11+
- Gmailアカウント（コストコのメールを受信しているもの）
- Anthropic APIキー（Claude Vision OCR用）
- Google Cloud Consoleアカウント（Gmail API用）

---

## ステップ 1 — 依存パッケージのインストール

```bash
pip install -r requirements.txt
```

---

## ステップ 2 — 環境変数の設定

```bash
cp .env.example .env
```

`.env` を開いて以下を記入：

| 変数名 | 説明 |
|--------|------|
| `ANTHROPIC_API_KEY` | https://console.anthropic.com/ で取得 |
| `GMAIL_CREDENTIALS_FILE` | `gmail_credentials.json`（次のステップで取得） |

---

## ステップ 3 — Gmail API の設定

1. [Google Cloud Console](https://console.cloud.google.com/) を開く
2. 新しいプロジェクトを作成（例: `costco-tracker`）
3. **APIs & Services → Enable APIs** → `Gmail API` を検索して有効化
4. **APIs & Services → Credentials → + Create Credentials**
   → **OAuth client ID** → **Desktop application** を選択
5. ダウンロードした JSON を `gmail_credentials.json` にリネームしてこのフォルダに置く
6. Gmail API に必要な OAuth 同意画面の設定で「テストユーザー」に自分のメールアドレスを追加

---

## ステップ 4 — Gmail 認証

```bash
python setup_gmail.py
```

ブラウザが開くのでGoogleアカウントにログインし、アクセスを許可。

---

## ステップ 5 — 起動

```bash
python run.py
```

ブラウザで http://localhost:8000 にアクセス。

---

## ローカルでの動作確認

```bash
# メール取込を手動で実行
python email_processor.py

# Webアプリだけ起動（スケジューラなし）
python run.py --no-scheduler

# ポート変更
python run.py --port 8080

# メールチェック間隔を30分に変更
python run.py --interval 30
```

---

## インターネット公開（Railway）

### Railway でのデプロイ手順

1. [railway.app](https://railway.app) でアカウント作成（無料枠あり）
2. **New Project → Deploy from GitHub repo** を選択
3. このフォルダを GitHub にプッシュ
4. Railway の Variables タブで環境変数を設定：
   - `ANTHROPIC_API_KEY`
   - `GMAIL_CREDENTIALS_FILE`（※後述）
5. **Deploy** をクリック

### Gmail 認証ファイルのデプロイ方法

Gmail の認証トークン（`gmail_token.pickle`）はローカルで生成した後、
Railway の Environment Variables にBase64エンコードして保存します：

```bash
# Windows PowerShell でBase64エンコード
[Convert]::ToBase64String([IO.File]::ReadAllBytes("gmail_token.pickle"))
```

環境変数 `GMAIL_TOKEN_BASE64` にセットし、`gmail_client.py` で読み込む方式に拡張できます。
（詳細は DEPLOY_NOTES.md 参照）

---

## ファイル構成

```
costco-email-newsletter/
├── run.py               ← 起動スクリプト
├── main.py              ← FastAPI Webアプリ
├── database.py          ← DBモデル (SQLite/SQLAlchemy)
├── gmail_client.py      ← Gmail API クライアント
├── image_extractor.py   ← メールから画像抽出
├── ocr_processor.py     ← Claude Vision OCR
├── email_processor.py   ← 処理パイプライン + スケジューラ
├── setup_gmail.py       ← Gmail OAuth 初回認証
├── templates/           ← HTMLテンプレート（モバイル対応）
│   ├── base.html
│   ├── index.html       ← メイン画面
│   ├── item_detail.html ← 商品詳細・価格履歴
│   └── emails.html      ← メール処理履歴
├── requirements.txt
├── .env.example
├── .gitignore
└── Procfile             ← Railway/Heroku用
```
