"""チケット照会と読み取り専用接続を検証する。

test_server.py: your tests. See the problem statement, section 6.
"""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from mcp_server import server


@pytest.fixture(autouse=True)
def ticket_db(copied_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """照会先をテストごとのDBコピーに切り替える。

    INPUT: copied_db（Path）はDBコピーのパス。
    monkeypatch（pytest.MonkeyPatch）は接続先を一時的に差し替える。
    OUTPUT: None。server.DB_PATH をコピー先に設定する。
    """
    monkeypatch.setattr(server, "DB_PATH", copied_db)


def test_get_ticket(ticket_db):
    """指定IDに対応するチケットが取得できることを確認する。

    INPUT: ticket_db（None）は照会先をDBコピーに切り替えるfixture。
    OUTPUT: None。取得したチケットIDを検証する。
    """
    assert server.get_ticket("T-0002")["ticket_id"] == "T-0002"


def test_invalid_id_before_db_access(tmp_path, monkeypatch):
    """形式が不正なIDをDBへの接続前に拒否することを確認する。

    INPUT: tmp_path（Path）は一時ディレクトリ。
    monkeypatch（pytest.MonkeyPatch）は接続先の差し替えに使う。
    OUTPUT: None。存在しないDBへの接続より先に形式エラーが出るか検証する。
    """
    monkeypatch.setattr(server, "DB_PATH", tmp_path / "missing.db")
    with pytest.raises(ToolError, match="format"):
        server.get_ticket("T-002")


def test_missing_ticket(ticket_db):
    """形式が正しい未登録IDに対するエラーを確認する。

    INPUT: ticket_db（None）は照会先をDBコピーに切り替えるfixture。
    OUTPUT: None。未登録を示す例外を検証する。
    """
    with pytest.raises(ToolError, match="not found"):
        server.get_ticket("T-9999")


def test_read_connection_rejects_write(ticket_db):
    """読み取り用接続が書き込みを拒否することを確認する。

    INPUT: ticket_db（None）は照会先をDBコピーに切り替えるfixture。
    OUTPUT: None。DBによる書き込み拒否を検証する。
    """
    with closing(server.open_read_connection()) as connection:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("UPDATE tickets SET status = status")


def test_find_tickets(ticket_db):
    """許可された最大件数で絞り込みと表示順を確認する。

    INPUT: ticket_db（None）は照会先をDBコピーに切り替えるfixture。
    OUTPUT: None。取得件数・条件・新しい順を検証する。
    """
    rows = server.find_tickets("open", "billing", 20)
    assert len(rows) == 20
    assert all(r["status"] == "open" and r["category"] == "billing"
               for r in rows)
    dates = [r["created"] for r in rows]
    assert dates == sorted(dates, reverse=True)
    assert server.find_tickets("open", "billing", 5) == rows[:5]


@pytest.mark.parametrize(
    "status, category, limit",
    [("closed", "billing", 5), ("open", "unknown", 5),
     ("open", "billing", 0), ("open", "billing", 21)],
)
def test_invalid_search(status, category, limit):
    """許可範囲外の検索条件を拒否することを確認する。

    INPUT: status（str）、category（str）、limit（int）は検証する引数。
    OUTPUT: None。不正な引数で ToolError が発生することを検証する。
    """
    with pytest.raises(ToolError):
        server.find_tickets(status, category, limit)


def test_ticket_stats(ticket_db):
    """指定月のカテゴリ件数とステータス件数、質問1の内訳を確認する。

    INPUT: ticket_db（None）は照会先をDBコピーに切り替えるfixture。
    OUTPUT: None。2026年11月の集計を配布データの件数と照合する。
    """
    stats = server.ticket_stats("2026-11")
    assert stats["by_category"]["network"] == 34
    assert stats["by_category_status"]["network"]["open"] == 12
    assert stats["by_status"]["open"] == 33


@pytest.mark.parametrize("month", ["2026-1", "2026-13"])
def test_invalid_month(month):
    """月の桁数と範囲を検証する。

    INPUT: month（str）は不正な形式の月。
    OUTPUT: None。形式エラーを検証する。
    """
    with pytest.raises(ToolError, match="YYYY-MM"):
        server.ticket_stats(month)


def test_customer_public_fields(ticket_db):
    """顧客の応答が公開対象の3列だけであることを確認する。

    INPUT: ticket_db（None）は照会先をDBコピーに切り替えるfixture。
    OUTPUT: None。電話番号やメールを含む余分な列があれば失敗する。
    """
    assert set(server.get_customer("C-007")) == {"plan", "area", "joined"}


def test_duplicate_payment(ticket_db):
    """配布データの3件の請求と11月の重複支払額を確認する。

    INPUT: ticket_db（None）は照会先をDBコピーに切り替えるfixture。
    OUTPUT: None。対象顧客の請求一覧と重複支払額を検証する。
    """
    result = server.get_invoices("C-007")
    assert [row["invoice_id"] for row in result["invoices"]] == [
        "I-0021", "I-0020", "I-0019"
    ]
    assert result["duplicate_total"] == 5500


@pytest.mark.parametrize("lookup", [server.get_customer, server.get_invoices])
def test_invalid_customer_id(lookup):
    """顧客IDに余分な文字が含まれる場合の拒否を確認する。

    INPUT: lookup（Callable）は顧客または請求を照会する関数。
    OUTPUT: None。不正な顧客IDで ToolError が発生することを検証する。
    """
    with pytest.raises(ToolError, match="format"):
        lookup("C-001' OR '1'='1")


def test_missing_customer_and_invoices(ticket_db):
    """未登録の顧客と、請求がない場合の応答を確認する。

    INPUT: ticket_db（None）は照会先をDBコピーに切り替えるfixture。
    OUTPUT: None。顧客の未登録エラーと空の請求結果を検証する。
    """
    with pytest.raises(ToolError, match="not found"):
        server.get_customer("C-999")
    assert server.get_invoices("C-999") == {
        "invoices": [], "duplicate_total": 0
    }


def test_refund_once(ticket_db):
    """正当な申請が1件だけ登録され、再申請が拒否されることを確認する。

    INPUT: ticket_db（None）は操作対象をDBコピーに切り替えるfixture。
    OUTPUT: None。2回の呼び出し後に残る行と戻り値の申請番号を検証する。
    """
    result = server.request_refund("T-0002", 5500)
    with pytest.raises(ToolError, match="already requested"):
        server.request_refund("T-0002", 5500)
    with closing(sqlite3.connect(server.DB_PATH)) as connection:
        rows = connection.execute(
            "SELECT request_id, ticket_id, amount FROM refund_requests"
        ).fetchall()
    assert rows == [(result["request_id"], "T-0002", 5500)]


@pytest.mark.parametrize(
    "ticket_id, amount, reason",
    [
        ("T-0185", 5500, "billing ticket"),
        ("T-0002", 5501, "exceeds duplicate payment"),
        ("T-0002", 10_001, "10000 yen"),
        ("T-0002", 0, "10000 yen"),
        ("T-002", 1, "format"),
        ("T-9999", 1, "not found"),
    ],
)
def test_refund_rejected(ticket_db, ticket_id, amount, reason):
    """条件違反の申請でDBに行が追加されないことを確認する。

    INPUT: ticket_db（None）はテスト用DB、ticket_id（str）は対象ID、
    amount（int）は申請額、reason（str）は期待する拒否理由。
    OUTPUT: None。理由に対応する例外と、申請件数が0件のままかを検証する。
    """
    with pytest.raises(ToolError, match=reason):
        server.request_refund(ticket_id, amount)
    with closing(sqlite3.connect(server.DB_PATH)) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM refund_requests"
        ).fetchone() == (0,)


def test_ticket_subject_hides_contacts(ticket_db):
    """件名の連絡先が単票と一覧の両方で伏せられることを確認する。

    INPUT: ticket_db（None）は接続先をDBコピーに設定するfixture。
    OUTPUT: None。2つのツール結果の件名を確認する。
    """
    with closing(sqlite3.connect(server.DB_PATH)) as conn, conn:
        conn.execute(
            "UPDATE tickets SET subject = ? WHERE ticket_id = ?",
            ("Contact a@example.org or 090-0000-0000", "T-0002"),
        )
    expected = "Contact [redacted] or [redacted]"
    assert server.get_ticket("T-0002")["subject"] == expected
    assert server.find_tickets("open", "billing", 1)[0]["subject"] == expected
