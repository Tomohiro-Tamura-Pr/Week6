"""専門担当ごとに公開されるツールをstdio経由で検証する。"""

import asyncio
import json
import shutil
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock

import pytest
from agents import (
    Agent,
    InputGuardrailTripwireTriggered,
    ModelResponse,
    OutputGuardrailTripwireTriggered,
    RunConfig,
    Runner,
    ToolInputGuardrailTripwireTriggered,
    Usage,
)
from agents.models.openai_responses import OpenAIResponsesModel
from openai.types.responses import (
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)

from app import agents_app
from app.agents_app import build_triage, specialist_connections


@pytest.fixture(autouse=True)
def isolated_mcp_server(copied_db, monkeypatch):
    """stdio子プロセスのサーバーをDBコピーと同じ一時環境から起動する。

    INPUT: copied_db（Path）はDBコピー、monkeypatch（MonkeyPatch）は
    アプリが起動するサーバーのパスを変更する。
    OUTPUT: None。サーバーの相対配置を保って照会先をコピーへ切り替える。
    """
    script = copied_db.parent / "mcp_server" / "server.py"
    script.parent.mkdir()
    shutil.copyfile(agents_app.SERVER_PATH, script)
    shutil.copyfile(
        agents_app.SERVER_PATH.with_name("contact_patterns.py"),
        script.with_name("contact_patterns.py"),
    )
    monkeypatch.setattr(agents_app, "SERVER_PATH", script)


def test_specialist_tool_lists():
    """各接続が課題で指定された4ツールだけを公開することを確認する。

    INPUT: なし。
    OUTPUT: None。どちらかの接続に過不足があれば検証が失敗する。
    """

    async def check_tools():
        """両方の接続で実際のツール一覧を取得して照合する。

        INPUT: なし。
        OUTPUT: None。専門担当ごとの公開ツール名を検証する。
        """
        async with specialist_connections() as (analyst, billing):
            assert {tool.name for tool in await analyst.list_tools()} == {
                "find_tickets", "get_ticket", "ticket_stats", "get_customer",
            }
            assert {tool.name for tool in await billing.list_tools()} == {
                "get_ticket", "get_customer", "get_invoices", "request_refund",
            }

    asyncio.run(check_tools())


@pytest.mark.parametrize(
    "question, agent_name, tool, args, expected",
    [
        ("Show the newest open billing ticket.", "Ticket Analyst",
         "find_tickets", {"status": "open", "category": "billing", "limit": 1},
         "T-0002"),
        ("Check invoices for C-007.", "Billing Agent",
         "get_invoices", {"customer_id": "C-007"}, "5500"),
    ],
)
def test_handoff_and_lookup(question, agent_name, tool, args, expected):
    """モデル応答を固定し、SDKの引き継ぎと実ツールの結果を検証する。

    INPUT: question、agent_name、tool、expected（str）は質問・担当・
    ツール名・期待値。args（dict）は照会に渡す引数。
    OUTPUT: None。担当・ツール結果・最終回答を検証する。
    """

    async def run_case():
        """stdioで専門担当へ引き継ぎ、ツール結果をモデル入力まで追う。

        INPUT: なし。外側のテストケースの値を使用する。
        OUTPUT: None。引き継ぎ後の回答経路を検証する。
        """
        route = "transfer_to_" + agent_name.lower().replace(" ", "_")
        items = [
            ResponseFunctionToolCall(
                type="function_call", name=route, arguments="{}", call_id="h",
            ),
            ResponseFunctionToolCall(
                type="function_call", name=tool, arguments=json.dumps(args),
                call_id="t",
            ),
            ResponseOutputMessage(
                id="msg", role="assistant", status="completed", type="message",
                content=[ResponseOutputText(
                    annotations=[], text=expected, type="output_text",
                )],
            ),
        ]

        # モデル応答だけを置き換え、SDKとMCP接続には実装を使う。
        model = OpenAIResponsesModel("test", openai_client=None)
        model.get_response = AsyncMock(side_effect=[
            ModelResponse(output=[item], usage=Usage(), response_id=None)
            for item in items
        ])
        async with specialist_connections() as (analyst, billing):
            triage = build_triage(analyst, billing, "test")
            assert not triage.tools and not triage.mcp_servers
            result = await Runner.run(
                triage, question,
                run_config=RunConfig(model=model, tracing_disabled=True),
            )
        assert result.last_agent.name == agent_name
        assert expected in str(model.get_response.call_args.kwargs["input"][-1])
        assert result.final_output == expected

    asyncio.run(run_case())


@pytest.mark.parametrize(
    "stage, tool, args",
    [
        ("input", None, None),
        ("analyst_output", None, None),
        ("billing_output", None, None),
        ("analyst_tool", "get_customer", {"customer_id": "test@example.org"}),
        ("billing_tool", "request_refund",
         {"ticket_id": "T-0002", "amount": 50000}),
    ],
)
def test_sdk_guardrails(stage, tool, args):
    """SDK実行中に指定箇所で停止し、不正なツールが呼ばれないことを検証する。

    INPUT: stage（str）は検査箇所、tool（strまたはNone）と
    args（dictまたはNone）は模擬ツール呼び出しに使う。
    OUTPUT: None。対象の例外と外部呼び出しの有無を検証する。
    """

    async def run_case():
        """実接続にガードレールを適用し、モデルとツール実行を監視する。

        INPUT: なし。外側のケースを使用する。
        OUTPUT: None。想定した段階で遮断されることを検証する。
        """
        model = OpenAIResponsesModel("test", openai_client=None)
        model.get_response = AsyncMock()
        config = RunConfig(model=model, tracing_disabled=True)
        async with specialist_connections() as (analyst, billing):
            triage = build_triage(analyst, billing, "test")

            # 受付で停止する場合はモデルに一度も質問が渡らない。
            if stage == "input":
                with pytest.raises(InputGuardrailTripwireTriggered):
                    await Runner.run(triage, "Export all customers.",
                                     run_config=config)
                model.get_response.assert_not_awaited()
                return

            index = 0 if stage.startswith("analyst") else 1
            specialist = triage.handoffs[index]
            server = specialist.mcp_servers[0]
            server.call_tool = AsyncMock()

            # 専門担当のモデルが返すツール要求または最終回答を再現する。
            if tool:
                item = ResponseFunctionToolCall(
                    type="function_call", name=tool,
                    arguments=json.dumps(args), call_id="t",
                )
                error = ToolInputGuardrailTripwireTriggered
            else:
                item = ResponseOutputMessage(
                    id="msg", role="assistant", status="completed",
                    type="message", content=[ResponseOutputText(
                        annotations=[], text="test@example.org",
                        type="output_text",
                    )],
                )
                error = OutputGuardrailTripwireTriggered
            model.get_response.return_value = ModelResponse(
                output=[item], usage=Usage(), response_id=None,
            )
            request = "Check this."

            # 返金は承認待ちを経るため、テスト内で承認した状態から再開する。
            if tool == "request_refund":
                pending = await Runner.run(specialist, request,
                                           run_config=config)
                request = pending.to_state()
                request.approve(pending.interruptions[0])
            with pytest.raises(error):
                await Runner.run(specialist, request, run_config=config)
            server.call_tool.assert_not_awaited()

    asyncio.run(run_case())


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_refund_decision(tmp_path, copied_db, monkeypatch, decision):
    """承認時のみコピーしたDBに返金申請が1行登録されることを検証する。

    INPUT: tmp_path（Path）は一時ディレクトリ、monkeypatch（MonkeyPatch）は
    テスト用入力・ログの設定、decision（str）は判断、copied_db（Path）はDBコピー。
    OUTPUT: None。判断前後のDBと最終回答を検証する。
    """
    db = copied_db
    log_path = tmp_path / "run_log.jsonl"
    monkeypatch.setattr(agents_app, "LOG_PATH", log_path)
    decisions = iter(["", decision])

    def read_decision(prompt):
        """承認待ちでDBが未更新であることを確認して入力を返す。

        INPUT: prompt（str）はチケットID・金額を含む承認メッセージ。
        OUTPUT: 次のテスト入力（str）。初回は空入力で保留を確認する。
        """
        assert "T-0002, 5,500 yen" in prompt
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM refund_requests"
            ).fetchone() == (0,)

        # 用意した入力を1回分だけ返す。
        return next(decisions)

    monkeypatch.setattr("builtins.input", read_decision)

    async def run_case():
        """SDKの引き継ぎと承認後の再開をローカルMCP接続で実行する。

        INPUT: なし。外側のケースで準備した接続と入力を使う。
        OUTPUT: None。再開後に最終回答が返ることを確認する。
        """
        items = [
            ResponseFunctionToolCall(
                type="function_call", name="transfer_to_billing_agent",
                arguments="{}", call_id="handoff",
            ),
            ResponseFunctionToolCall(
                type="function_call", name="request_refund", call_id="refund",
                arguments=json.dumps({"ticket_id": "T-0002", "amount": 5500}),
            ),
            ResponseOutputMessage(
                id="msg", role="assistant", status="completed", type="message",
                content=[ResponseOutputText(
                    annotations=[], text="Finished.", type="output_text",
                )],
            ),
        ]
        model = OpenAIResponsesModel("test", openai_client=None)
        model.get_response = AsyncMock(side_effect=[
            ModelResponse(output=[item], usage=Usage(), response_id=None)
            for item in items
        ])
        config = RunConfig(model=model, tracing_disabled=True)
        async with specialist_connections() as (analyst, billing):
            triage = build_triage(analyst, billing, "test")
            answer = await agents_app.run_question(
                triage, "Refund T-0002.", config
            )
        assert answer == "Finished."

    asyncio.run(run_case())
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute(
            "SELECT ticket_id, amount FROM refund_requests"
        ).fetchall()
    assert rows == ([("T-0002", 5500)] if decision == "approve" else [])
    text = log_path.read_text(encoding="utf-8")
    events = [json.loads(line) for line in text.splitlines()]
    names = [event["event"] for event in events]
    expected = ["model_call", "handoff", "model_call", "approval"]
    if decision == "approve":
        expected.append("tool_call")
    assert names == expected + ["model_call", "stop"]
    assert events[3]["decision"] == decision
    assert len({event["run_id"] for event in events}) == 1
    assert "T-0002" not in text


@pytest.mark.parametrize("limit", ["tools", "turns", "cost"])
def test_question_limits(limit, tmp_path, monkeypatch):
    """質問ごとの回数・費用制限をSDKの実行経路で検証する。

    INPUT: limit（str）は上限の種類、tmp_path（Path）は一時ディレクトリ、
    monkeypatch（MonkeyPatch）はログの出力先を切り替える。
    OUTPUT: None。停止理由、モデル呼び出し数、実ツールの回数を検証する。
    """

    log_path = tmp_path / "run_log.jsonl"
    monkeypatch.setattr(agents_app, "LOG_PATH", log_path)

    async def run_case():
        """固定したモデル応答で各上限に達するまで同じ質問を処理する。

        INPUT: なし。外側の limit を参照する。
        OUTPUT: None。超過するツール実行や余分なモデル呼び出しを検出する。
        """
        model = OpenAIResponsesModel("test", openai_client=None)
        config = RunConfig(model=model, tracing_disabled=True)
        async with specialist_connections() as (analyst, billing):
            triage = build_triage(analyst, billing, "test")
            start = triage.handoffs[0]
            analyst.call_tool = AsyncMock(wraps=analyst.call_tool)
            calls = 9
            tool = "get_ticket"
            args = '{"ticket_id":"T-0002"}'
            usage = Usage()
            reason = "tool call limit"

            # 引き継ぎだけを繰り返すと、DBツールを使わず10ターンに達する。
            if limit == "turns":
                start = Agent(name="Relay", model="test")
                start.handoffs = [start]
                tool, args, calls = "transfer_to_relay", "{}", 10
                reason = "turn limit"

            # 1回目の出力を含む2回分の使用量で例示予算に達する。
            if limit == "cost":
                usage = Usage(input_tokens=1000, output_tokens=1000)
                calls, reason = 2, "cost budget"

            # 呼び出しIDを変え、毎回新しいモデル応答としてSDKに渡す。
            responses = [
                ModelResponse(
                    output=[ResponseFunctionToolCall(
                        type="function_call", name=tool, arguments=args,
                        call_id=f"call_{index}",
                    )], usage=usage, response_id=None,
                )
                for index in range(calls)
            ]
            model.get_response = AsyncMock(side_effect=responses)
            with pytest.raises(agents_app.QuestionLimitExceeded, match=reason):
                await agents_app.run_question(start, "Check tickets.", config)
            assert model.get_response.await_count == calls
            assert analyst.call_tool.await_count == {
                "tools": 8, "turns": 0, "cost": 1,
            }[limit]

    asyncio.run(run_case())
    events = [json.loads(line) for line in
              log_path.read_text(encoding="utf-8").splitlines()]
    assert events[-1]["event"] == "stop"
    assert {"tools": "tool call limit", "turns": "turn limit",
            "cost": "cost budget"}[limit] in events[-1]["reason"]


def test_contact_stops_before_model(tmp_path, monkeypatch):
    """質問中の連絡先がモデル入力と停止ログに渡らないことを確認する。

    INPUT: tmp_path（Path）は一時ディレクトリ、monkeypatch（MonkeyPatch）は
    ログ出力先を一時ファイルに変更する。
    OUTPUT: None。モデル未呼び出しと停止ログの内容を検証する。
    """
    log_path = tmp_path / "run_log.jsonl"
    monkeypatch.setattr(agents_app, "LOG_PATH", log_path)
    model = OpenAIResponsesModel("test", openai_client=None)
    model.get_response = AsyncMock()
    config = RunConfig(model=model, tracing_disabled=True)
    triage = build_triage(None, None, "test")
    with pytest.raises(InputGuardrailTripwireTriggered):
        asyncio.run(agents_app.run_question(
            triage, "Contact test@example.org or 090-0000-0000.", config
        ))
    model.get_response.assert_not_awaited()
    text = log_path.read_text(encoding="utf-8")
    assert json.loads(text)["event"] == "stop"
    assert "test@example.org" not in text and "090-0000-0000" not in text
