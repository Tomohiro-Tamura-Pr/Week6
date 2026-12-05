"""専門担当ごとに公開ツールを限定したMCP接続を提供する。

agents_app.py: your agent team. See the problem statement, sections 4 and 5.
"""

import asyncio
import json
import os
import re
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from agents import (
    Agent,
    InputGuardrailTripwireTriggered,
    MaxTurnsExceeded,
    ModelSettings,
    OutputGuardrailTripwireTriggered,
    RunConfig,
    RunHooks,
    Runner,
    UserError,
    ToolInputGuardrailTripwireTriggered,
)
from agents.mcp import (
    MCPServerStdio,
    MCPServerStdioParams,
    create_static_tool_filter,
)

from dotenv import load_dotenv

# モジュール起動とスクリプトの直接起動で同じ判定関数を使用する。
if __package__:
    from .guardrails import guard_answer, guard_question, guard_tool
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.guardrails import guard_answer, guard_question, guard_tool

SERVER_PATH = Path(__file__).resolve().parents[1] / "mcp_server" / "server.py"


LOG_PATH = SERVER_PATH.parents[1] / "run_log.jsonl"
MAX_TURNS = 10
MAX_TOOL_CALLS = 8

# 教材の例示単価は100万トークン当たり入力1ドル・出力4ドル。
# 1マイクロドル単位の整数で積算し、質問ごとの例示予算を0.01ドルとする。
INPUT_MICRODOLLARS = 1
OUTPUT_MICRODOLLARS = 4
BUDGET_MICRODOLLARS = 10_000


class QuestionLimitExceeded(Exception):
    """質問の実行上限に達したことを通知する。

    INPUT: args（tuple）は例外に渡す停止理由。
    OUTPUT: 停止理由を持つ例外インスタンス。
    """


class QuestionHooks(RunHooks):
    """1件の質問についてツール呼び出し回数とモデルの例示費用を記録する。

    INPUT: なし。
    OUTPUT: 承認後の再開にも使う QuestionHooks インスタンス。
    """

    def __init__(self):
        """質問のカウンターを初期化する。

        INPUT: なし。
        OUTPUT: None。ツール回数と累積費用を0に設定する。
        """
        super().__init__()
        self.tool_calls = 0
        self.cost_microdollars = 0
        self.run_id = uuid4().hex

    def log(self, event: str, **fields) -> None:
        """質問の識別子とイベント情報をUTF-8のJSON Linesに追記する。

        INPUT: event（str）はイベント名、fields（dict）は担当名・件数など
        呼び出し元が選んだ記録項目。質問本文、回答、ツール引数は渡さない。
        OUTPUT: None。LOG_PATH に1行追加する。
        """
        record = {
            "time": datetime.now(UTC).isoformat(), "run_id": self.run_id,
            "event": event, **fields,
        }
        with LOG_PATH.open("a", encoding="utf-8") as log_file:
            log_file.write(json.dumps(record, ensure_ascii=False) + "\n")

    async def on_llm_start(self, context, agent, system_prompt, input_items):
        """モデル呼び出しの開始を担当名のみで記録する。

        INPUT: context（RunContextWrapper）は実行状態、agent（Agent）は担当、
        system_prompt（strまたはNone）は指示、input_items（list）は入力。
        OUTPUT: None。モデル呼び出しを1行記録する。
        """
        self.log("model_call", agent=agent.name)

    async def on_handoff(self, context, from_agent, to_agent):
        """引き継ぎ元と引き継ぎ先を記録する。

        INPUT: context（RunContextWrapper）は実行状態、from_agent と
        to_agent（Agent）は引き継ぎ元と先。
        OUTPUT: None。引き継ぎを1行記録する。
        """
        self.log("handoff", source=from_agent.name, target=to_agent.name)

    async def on_tool_start(self, context, agent, tool):
        """ツール実行前に質問全体の残り回数を確認する。

        INPUT: context（ToolContext）は実行状態、agent（Agent）は担当、
        tool（Tool）はこれから実行するツール。
        OUTPUT: None。9回目の実行前に QuestionLimitExceeded。
        """

        # 8回実行済みなら次の呼び出しを拒否し、許可した分だけ数える。
        if self.tool_calls >= MAX_TOOL_CALLS:
            raise QuestionLimitExceeded("Stopped: tool call limit (8).")
        self.tool_calls += 1
        self.log("tool_call", agent=agent.name, tool=tool.name)

    async def on_llm_end(self, context, agent, response):
        """モデル応答の使用量を質問の累積費用に加算する。

        INPUT: context（RunContextWrapper）は実行状態、agent（Agent）は担当、
        response（ModelResponse）は今回のトークン使用量を持つ応答。
        OUTPUT: None。予算に達した場合は QuestionLimitExceeded。
        """
        usage = response.usage
        self.cost_microdollars += (
            usage.input_tokens * INPUT_MICRODOLLARS
            + usage.output_tokens * OUTPUT_MICRODOLLARS
        )

        # 使用量が確定した時点で予算を判定し、以降の処理を止める。
        if self.cost_microdollars >= BUDGET_MICRODOLLARS:
            raise QuestionLimitExceeded("Stopped: example cost budget ($0.01).")


@asynccontextmanager
async def specialist_connections() -> AsyncIterator[
    tuple[MCPServerStdio, MCPServerStdio]
]:
    """チケット分析用と請求用のMCP接続を開き、終了時に閉じる。

    INPUT: なし。
    OUTPUT: async with の区間に、接続済みの MCPServerStdio を
    (analyst_server, billing_server) の順で提供する。
    """
    params: MCPServerStdioParams = {
        "command": sys.executable,
        "args": [str(SERVER_PATH)],
    }

    # 分析担当にはチケット検索・集計・顧客照会を公開する。
    analyst_server = MCPServerStdio(
        params=params,
        name="Ticket Analyst",
        tool_input_guardrails=[guard_tool],
        tool_filter=create_static_tool_filter(
            allowed_tool_names=[
                "find_tickets", "get_ticket", "ticket_stats", "get_customer",
            ],
        ),
    )

    # 請求担当にはチケット・顧客・請求の照会と返金申請を公開する。
    billing_server = MCPServerStdio(
        params=params,
        name="Billing Agent",
        require_approval={"request_refund": "always"},
        tool_input_guardrails=[guard_tool],
        tool_filter=create_static_tool_filter(
            allowed_tool_names=[
                "get_ticket", "get_customer", "get_invoices", "request_refund",
            ],
        ),
    )

    # 両方の接続が開いた後に提供し、利用が終わったら逆順に閉じる。
    async with analyst_server, billing_server:
        yield analyst_server, billing_server


def build_triage(
    analyst_server: MCPServerStdio, billing_server: MCPServerStdio, model: str
) -> Agent:
    """担当別の接続を割り当て、受付エージェントを構築する。

    INPUT: analyst_server、billing_server（MCPServerStdio）は分析・請求用接続。
    model（str）は各エージェントで使うモデル名。
    OUTPUT: 2人の専門担当に引き継ぐ受付エージェント（Agent）。
    """
    analyst = Agent(
        name="Ticket Analyst",
        model=model,
        instructions=(
            "Answer ticket list, count and statistics questions. Use your "
            "MCP tools for the data and answer from their results."
        ),
        output_guardrails=[guard_answer],
        mcp_servers=[analyst_server],
    )
    billing = Agent(
        name="Billing Agent",
        model=model,
        instructions=(
            "Handle invoices, duplicate payments and refund requests. "
            "Use the MCP tools for facts. Request a refund only when asked."
        ),
        output_guardrails=[guard_answer],
        mcp_servers=[billing_server],
    )

    # Triageの選択肢を2つの引き継ぎ先に限定し、担当に回答を委ねる。
    return Agent(
        name="Triage",
        model=model,
        instructions=(
            "Always hand off. Send ticket searches, including lists of "
            "billing tickets, and statistics to Ticket Analyst. Send invoice "
            "checks, double charges and refund requests to Billing Agent."
        ),
        model_settings=ModelSettings(tool_choice="required"),
        input_guardrails=[guard_question],
        handoffs=[analyst, billing],
    )


async def run_question(
    triage: Agent, question: str, config: RunConfig | None = None
) -> str:
    """質問を実行し、返金申請ごとに人の判断を受けて再開する。

    INPUT: triage（Agent）は受付、question（str）は利用者の質問、
    config（RunConfig または None）は初回・再開に共通のSDK設定。
    OUTPUT: 専門担当の最終回答（str）。上限到達とガードレールの例外は呼び元に伝える。
    """
    hooks = QuestionHooks()
    try:
        answer = await run_with_approvals(triage, question, config, hooks)
    except QuestionLimitExceeded as exc:
        hooks.log("stop", reason=str(exc))
        raise
    except Exception as exc:

        # 例外本文に含まれうる入力値を避け、停止理由には例外の種類だけを残す。
        hooks.log("stop", reason=type(exc).__name__)
        raise

    # 通常終了も同じ質問IDで記録してから、検査済みの回答を返す。
    hooks.log("stop", reason="completed")
    return answer


async def run_with_approvals(triage, question, config, hooks):
    """同じ質問の記録と上限を維持しながら承認後の実行を再開する。

    INPUT: triage（Agent）は受付、question（str）は質問、
    config（RunConfig または None）は設定、hooks（QuestionHooks）は記録先。
    OUTPUT: 最終回答（str）。停止時の例外は run_question に伝える。
    """

    async def run_with_limits(request):
        """質問または承認済み状態を共通の上限で実行する。

        INPUT: request（str または RunState）は新しい質問または再開状態。
        OUTPUT: RunResult。上限到達時は停止理由付きの QuestionLimitExceeded。
        """
        try:

            # SDKは再開時にRunStateのターン数を引き継ぐ。
            return await Runner.run(
                triage, request, hooks=hooks, max_turns=MAX_TURNS,
                run_config=config,
            )
        except MaxTurnsExceeded as exc:
            raise QuestionLimitExceeded("Stopped: turn limit (10).") from exc
        except UserError as exc:

            # SDKが包んだツール開始時の上限例外だけを取り出す。
            if isinstance(exc.__cause__, QuestionLimitExceeded):
                raise exc.__cause__ from None
            raise

    result = await run_with_limits(question)

    # 再開後に新たな申請が発生した場合も、呼び出しごとに承認を求める。
    while result.interruptions:
        state = result.to_state()
        for item in result.interruptions:
            args = json.loads(item.raw_item.arguments)
            ticket_id = args.get("ticket_id")
            amount = args.get("amount")

            # 引数をそのまま表示せず、ID形式と金額の表示範囲を確認する。
            if not isinstance(ticket_id, str) or not re.fullmatch(
                r"T-[0-9]{4}", ticket_id
            ):
                ticket_id = "[invalid ticket ID]"
            amount_text = (
                f"{amount:,} yen"
                if type(amount) is int and 1 <= amount <= 10_000
                else "[amount outside allowed range]"
            )
            prompt = f"Refund {ticket_id}, {amount_text}. Type approve/reject: "
            decision = input(prompt).strip().lower()

            # 明示的な判断を受けるまで同じ申請を保留する。
            while decision not in {"approve", "reject"}:
                decision = input(prompt).strip().lower()
            if decision == "approve":
                state.approve(item)
            else:
                state.reject(item)
            hooks.log("approval", tool="request_refund", decision=decision)

        # 判断を反映した状態から同じ担当・ツール呼び出しを再開する。
        result = await run_with_limits(state)

    # すべての承認待ちが解消した後の最終回答を呼び元に返す。
    return result.final_output


async def main() -> None:
    """英語の質問を受け付け、担当エージェントの回答を表示する。

    INPUT: なし。標準入力から質問を1件読み込む。
    OUTPUT: None。申請の承認・拒否を受け付け、最終回答または停止理由を表示する。
    """
    load_dotenv(SERVER_PATH.parents[1] / ".env")
    question = input("Question: ")
    async with specialist_connections() as (analyst, billing):
        triage = build_triage(analyst, billing, os.environ["LLM_MODEL"])
        try:
            answer = await run_question(triage, question)
        except QuestionLimitExceeded as exc:
            print(str(exc))
            return
        except (
            InputGuardrailTripwireTriggered,
            ToolInputGuardrailTripwireTriggered,
            OutputGuardrailTripwireTriggered,
        ):
            # 遮断された入力・引数・回答を画面に再掲せず終了する。
            print("Request blocked by a safety rule.")
            return

        # 承認処理と出力検査を終えた最終回答を表示する。
        print(answer)


if __name__ == "__main__":
    asyncio.run(main())
