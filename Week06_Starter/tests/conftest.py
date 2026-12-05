"""Week6のテストごとに独立したデータベースを用意する。"""

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mcp_server import server


@pytest.fixture
def copied_db(tmp_path: Path) -> Path:
    """配布データを使い、返金申請が空のDBコピーを用意する。

    INPUT: tmp_path（Path）はテスト専用の一時ディレクトリ。
    OUTPUT: コピーしたSQLiteファイルのパス（Path）。
    """
    path = tmp_path / "smartdesk.db"
    shutil.copyfile(server.DB_PATH, path)

    # 元のDBでデモを実施した後も、コピー内の申請だけを初期化する。
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("DELETE FROM refund_requests")

    # 直接テストとstdioテストの両方に同じ配置のコピーを提供する。
    return path
