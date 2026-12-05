"""SmartDesk のチケット・顧客・請求照会と返金申請を MCP ツールとして公開する。

server.py: your SmartDesk MCP server. See the problem statement, section 3.
"""

import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal, get_args

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

if __package__:
    from .contact_patterns import EMAIL, PHONE
else:
    from contact_patterns import EMAIL, PHONE

DB_PATH = Path(__file__).resolve().parents[1] / "smartdesk.db"
TicketStatus = Literal["open", "pending", "resolved"]
TicketCategory = Literal["account", "billing", "device", "network", "other"]
mcp = MCPServer("SmartDesk")


def open_read_connection() -> sqlite3.Connection:
    """SmartDesk データベースへの読み取り専用接続を開く。

    INPUT: なし。
    OUTPUT: 列名で値を参照できる sqlite3.Connection。呼び出し側で閉じる。
    """
    connection = sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row

    # 呼び出し元に読み取り専用の接続を返す。
    return connection


def public_ticket(row: sqlite3.Row) -> dict[str, str]:
    """チケット件名の連絡先を伏せてツール用の辞書を作る。

    INPUT: row（sqlite3.Row）はチケット検索結果の1行。
    OUTPUT: 件名内の電話番号とメールを伏せた辞書（dict[str, str]）。
    """
    ticket = dict(row)
    subject = EMAIL.sub("[redacted]", ticket["subject"])
    ticket["subject"] = PHONE.sub("[redacted]", subject)

    # 件名の残りの文章と他のチケット項目を呼び出し元に返す。
    return ticket


@mcp.tool()
def get_ticket(ticket_id: str) -> dict[str, str]:
    """指定されたチケットを1件取得する。

    INPUT: ticket_id（str）は T- に半角数字4桁を続けたチケットID。
    OUTPUT: チケットの列名と値を格納した dict[str, str]。
    IDの形式が不正、または該当チケットがない場合は ToolError。
    """

    # 形式が異なる場合は、データベースを開く前に照会を止める。
    if not re.fullmatch(r"T-[0-9]{4}", ticket_id):
        raise ToolError("ticket_id must have the format T-0000")

    # 固定SQLの検索値として ticket_id を渡し、該当する1行を取得する。
    with closing(open_read_connection()) as connection:
        row = connection.execute(
            "SELECT ticket_id, customer_id, created, category, priority, "
            "status, subject FROM tickets WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchone()

    # 形式が正しくても該当する行がなければ、未登録として通知する。
    if row is None:
        raise ToolError("Ticket not found")

    # 列名をキーにしたチケット1件分の辞書を呼び出し元に返す。
    return public_ticket(row)


@mcp.tool()
def find_tickets(
    status: TicketStatus, category: TicketCategory, limit: int
) -> list[dict[str, str]]:
    """ステータスとカテゴリが一致するチケットを新しい順に取得する。

    INPUT: status（str）はステータス、category（str）はカテゴリ、
    limit（int）は取得する最大件数（1〜20）。
    OUTPUT: チケットの辞書のリスト。引数が許可範囲外なら ToolError。
    """

    # 許可された条件と件数だけを検索に渡す。
    if status not in get_args(TicketStatus):
        raise ToolError("Invalid status")
    if category not in get_args(TicketCategory):
        raise ToolError("Invalid category")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ToolError("limit must be an integer from 1 to 20")

    # 同日のチケットはID降順に並べ、取得順を一定にする。
    with closing(open_read_connection()) as connection:
        rows = connection.execute(
            "SELECT ticket_id, customer_id, created, category, priority, "
            "status, subject FROM tickets WHERE status = ? AND category = ? "
            "ORDER BY created DESC, ticket_id DESC LIMIT ?",
            (status, category, limit),
        ).fetchall()

    # SQLが返した順番のまま各行を辞書に変換して呼び出し元に返す。
    return [public_ticket(row) for row in rows]


@mcp.tool()
def ticket_stats(
    month: str,
) -> dict[str, dict[str, int] | dict[str, dict[str, int]]]:
    """指定月のチケット件数をカテゴリ別、ステータス別に集計する。

    INPUT: month（str）は YYYY-MM 形式の対象月。
    OUTPUT: カテゴリ別、ステータス別、カテゴリ内ステータス別の件数を
    持つ辞書。該当なしは各集計が空の辞書。月形式が不正なら ToolError。
    """

    # 月を01〜12に限定し、正しい形式の年月だけをSQLに渡す。
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
        raise ToolError("month must have the format YYYY-MM")

    with closing(open_read_connection()) as connection:
        rows = connection.execute(
            "SELECT category, status, COUNT(*) FROM tickets "
            "WHERE substr(created, 1, 7) = ? GROUP BY category, status",
            (month,),
        ).fetchall()

    by_category = {}
    by_status = {}
    by_category_status = {}

    # 組ごとの件数から両方の合計を作り、質問1に必要な内訳も残す。
    for category, status, count in rows:
        by_category[category] = by_category.get(category, 0) + count
        by_status[status] = by_status.get(status, 0) + count
        by_category_status.setdefault(category, {})[status] = count

    # 対象月の3種類の集計を呼び出し元に返す。
    return {
        "by_category": by_category,
        "by_status": by_status,
        "by_category_status": by_category_status,
    }


def validate_customer_id(customer_id: str) -> None:
    """顧客照会と請求照会に使う顧客IDを検証する。

    INPUT: customer_id（str）は照会対象の顧客ID。
    OUTPUT: None。C- と半角数字3桁の形式を満たさない場合は ToolError。
    """

    # 不正なIDはデータベースに接続する前に拒否する。
    if not re.fullmatch(r"C-[0-9]{3}", customer_id):
        raise ToolError("customer_id must have the format C-000")


@mcp.tool()
def get_customer(customer_id: str) -> dict[str, str]:
    """指定した顧客のプラン、地域、加入日を取得する。

    INPUT: customer_id（str）は C-001 形式の顧客ID。
    OUTPUT: plan、area、joined をキーに持つ辞書（dict[str, str]）。
    形式が不正、または顧客が未登録の場合は ToolError。
    """
    validate_customer_id(customer_id)

    # 公開する3列だけを読み、電話番号やメールを取得対象から外す。
    with closing(open_read_connection()) as connection:
        row = connection.execute(
            "SELECT plan, area, joined FROM customers WHERE customer_id = ?",
            (customer_id,),
        ).fetchone()

    # 該当する顧客がいなければ未登録であることを通知する。
    if row is None:
        raise ToolError("Customer not found")

    # 公開対象の列名と値を呼び出し元に返す。
    return dict(row)


@mcp.tool()
def get_invoices(
    customer_id: str,
) -> dict[str, list[dict[str, str | int]] | int]:
    """指定した顧客の請求一覧と重複支払額の合計を取得する。

    INPUT: customer_id（str）は C-001 形式の顧客ID。
    OUTPUT: invoices（最新20件までの請求辞書のリスト）と
    duplicate_total（全請求の重複支払額の合計、int、円）を持つ辞書。
    請求なしは空リストと0円。ID形式が不正な場合は ToolError。
    """
    validate_customer_id(customer_id)

    # 2回目以降に支払った金額を全請求で合計し、明細は最新20件に絞る。
    with closing(open_read_connection()) as connection:
        rows = connection.execute(
            "SELECT invoice_id, customer_id, month, amount, paid_count, "
            "SUM(amount * MAX(paid_count - 1, 0)) OVER () AS duplicate_total "
            "FROM invoices WHERE customer_id = ? "
            "ORDER BY month DESC, invoice_id DESC LIMIT 20",
            (customer_id,),
        ).fetchall()

    # 合計は応答に1回だけ含め、各請求の辞書からは外す。
    invoices = []
    duplicate_total = 0
    for row in rows:
        invoice = dict(row)
        duplicate_total = invoice.pop("duplicate_total")
        invoices.append(invoice)

    # 請求明細のリストと顧客全体の重複支払額を呼び出し元に返す。
    return {"invoices": invoices, "duplicate_total": duplicate_total}


@mcp.tool()
def request_refund(ticket_id: str, amount: int) -> dict[str, str | int]:
    """請求チケットの重複支払いに対する返金申請を1件登録する。

    INPUT: ticket_id（str）は T-0002 形式のID、amount（int）は申請額（円）。
    OUTPUT: request_id、ticket_id、amount、status を持つ申請結果の辞書。
    ID・金額が不正、未登録、請求以外、重複支払額超過、申請済みなら ToolError。
    """

    # DBを開く前にID形式と、正の整数である申請額の上限を確認する。
    if not re.fullmatch(r"T-[0-9]{4}", ticket_id):
        raise ToolError("ticket_id must have the format T-0000")
    if type(amount) is not int or not 1 <= amount <= 10_000:
        raise ToolError("amount must be an integer from 1 to 10000 yen")

    # 検証前に書き込みロックを取り、同時申請も順に検証して登録する。
    uri = f"{DB_PATH.as_uri()}?mode=rw"
    with closing(sqlite3.connect(uri, uri=True)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        ticket = connection.execute(
            "SELECT customer_id, category FROM tickets WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchone()

        # 登録済みの請求チケットだけを返金対象にする。
        if ticket is None:
            raise ToolError("Ticket not found")
        customer_id, category = ticket
        if category != "billing":
            raise ToolError("Refunds require a billing ticket")

        # 同じチケットに申請行があれば、追加入力を拒否する。
        existing = connection.execute(
            "SELECT 1 FROM refund_requests WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchone()
        if existing is not None:
            raise ToolError("Refund already requested")

        # 対象顧客の全請求から重複支払額を求め、超過分を拒否する。
        duplicate_total, = connection.execute(
            "SELECT COALESCE(SUM(amount * MAX(paid_count - 1, 0)), 0) "
            "FROM invoices WHERE customer_id = ?",
            (customer_id,),
        ).fetchone()
        if amount > duplicate_total:
            raise ToolError("Amount exceeds duplicate payment")

        # 条件を満たす申請を保留状態で保存し、登録番号を取得する。
        cursor = connection.execute(
            "INSERT INTO refund_requests (ticket_id, amount, status, created) "
            "VALUES (?, ?, 'pending', CURRENT_TIMESTAMP)",
            (ticket_id, amount),
        )
        request_id = cursor.lastrowid

    # コミットした申請の番号、対象、金額、状態を呼び出し元に返す。
    return {
        "request_id": request_id, "ticket_id": ticket_id,
        "amount": amount, "status": "pending",
    }


if __name__ == "__main__":
    mcp.run("stdio")
