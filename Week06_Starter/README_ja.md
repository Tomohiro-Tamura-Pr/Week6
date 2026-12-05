# Week 6 スターター：SmartDesk Data Desk

| パス | 内容 |
| --- | --- |
| `data/` | 架空のCSVデータ。顧客60人、請求書180件、チケット300件 |
| `seed_db.py` | CSVから `smartdesk.db` を構築する。再実行すると初期状態に戻る。 |
| `mcp_server/server.py` | MCPサーバーの実装先（未実装） |
| `app/agents_app.py`、`app/guardrails.py` | エージェントチームとガードレールの実装先（未実装） |
| `tests/` | テストの実装先（未実装） |

## セットアップ

VS Codeでこのフォルダを開き、ターミナルで次の手順を実行します。

| 手順 | Mac | Windows |
| --- | --- | --- |
| 仮想環境を作成 | `python3 -m venv .venv` | `python -m venv .venv` |
| 仮想環境を有効化 | `source .venv/bin/activate` | `.venv\Scripts\activate` |
| 依存パッケージをインストール | `pip install -r requirements.txt` | `pip install -r requirements.txt` |
| データベースを構築 | `python seed_db.py` | `python seed_db.py` |

`.env.example` を `.env` にコピーし、APIキーを設定してください。`.env` は絶対にコミットしないでください。
