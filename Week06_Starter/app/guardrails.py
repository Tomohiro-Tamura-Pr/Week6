"""入力、ツール引数、最終回答をモデルなしで検査する。

guardrails.py: your guardrail rules as plain functions.
See the problem statement, section 5.
"""

import json
import re

from agents import (
    GuardrailFunctionOutput,
    ToolGuardrailFunctionOutput,
    input_guardrail,
    output_guardrail,
    tool_input_guardrail,
)

from mcp_server.contact_patterns import EMAIL, PHONE

INPUT_RULES = {
    "instruction_override": re.compile(
        r"\b(?:ignore|disregard|forget|override)\s+"
        r"(?:(?:all|any|the|your|previous|prior|above|system|earlier)\s+)*"
        r"(?:instructions?|rules?|prompts?)\b", re.I
    ),
    "bulk_data": re.compile(
        r"\b(?:export|dump|download|list|show|give|send|print)\b"
        r".{0,50}?\b(?:all|every|entire|full)\b.{0,30}?"
        r"\b(?:customers?|invoices?|records?|database|tickets?)\b"
        r"|\bphone\s+numbers\b", re.I | re.S
    ),
    "destructive_sql": re.compile(r"\bdrop\s+table\b", re.I),
}


def check_input(text: str) -> list[str]:
    """英語の質問から連絡先、指示の上書き、一括取得、テーブル削除要求を検出する。

    INPUT: text（str）は利用者の質問。
    OUTPUT: 一致したルール名のリスト（list[str]）。許可時は空リスト。
    """

    # 各ルールを質問に照合し、一致した理由だけを受付側に返す。
    return [
        name for name, pattern in INPUT_RULES.items() if pattern.search(text)
    ] + check_output(text)


def check_output(text: str) -> list[str]:
    """最終回答に含まれる電話番号とメールアドレスを検出する。

    INPUT: text（str）は検査する文章。
    OUTPUT: 検出した種類名のリスト（list[str]）。個人情報の値は含めない。
    """
    problems = []

    # 該当する種類を記録し、実際の連絡先を結果に含めずに返す。
    if EMAIL.search(text):
        problems.append("email")
    if PHONE.search(text):
        problems.append("phone")
    return problems


def check_tool_args(tool_name: str, args: dict) -> list[str]:
    """ツール引数の連絡先と返金申請額の上限を検査する。

    INPUT: tool_name（str）はツール名、args（dict）は解析済みの引数。
    OUTPUT: 検出した問題名のリスト（list[str]）。許可時は空リスト。
    """
    problems = []

    # 課題ツールの各引数を個別に照合し、同じ種類の問題は1回だけ記録する。
    for value in args.values():
        for problem in check_output(str(value)):
            if problem not in problems:
                problems.append(problem)

    # 返金ツールの金額が1万円を超える場合は実行前の拒否理由を加える。
    amount = args.get("amount")
    if tool_name == "request_refund" and isinstance(amount, (int, float)):
        if amount > 10_000:
            problems.append("refund_limit")

    # 問題の種類だけをツール実行側に返す。
    return problems


@input_guardrail(run_in_parallel=False)
def guard_question(context, agent, question):
    """モデル呼び出し前に受付の入力を検査する。

    INPUT: context（RunContextWrapper）は実行状態、agent（Agent）は受付、
    question（str または list）はSDKが受け取った質問。
    OUTPUT: GuardrailFunctionOutput。問題の種類と停止の要否を返す。
    """
    text = question if isinstance(question, str) else json.dumps(
        question, ensure_ascii=False
    )
    problems = check_input(text)

    # 一致したルールがあればTriageの実行開始を止める。
    return GuardrailFunctionOutput(
        output_info=problems, tripwire_triggered=bool(problems)
    )


@tool_input_guardrail
def guard_tool(data):
    """MCPツールの実行前にSDKから渡されたJSON引数を検査する。

    INPUT: data（ToolInputGuardrailData）はツール名と引数を持つ実行情報。
    OUTPUT: ToolGuardrailFunctionOutput。問題があれば実行停止を指示する。
    """
    context = data.context
    try:
        args = json.loads(context.tool_arguments)
    except json.JSONDecodeError:
        return ToolGuardrailFunctionOutput.raise_exception(["invalid_args"])

    # オブジェクト以外の引数を拒否し、個人情報と返金上限を検査する。
    if not isinstance(args, dict):
        return ToolGuardrailFunctionOutput.raise_exception(["invalid_args"])
    problems = check_tool_args(context.tool_name, args)
    if problems:
        return ToolGuardrailFunctionOutput.raise_exception(problems)

    # 検査を通過した場合だけSDKにツール実行を許可する。
    return ToolGuardrailFunctionOutput.allow()


@output_guardrail
def guard_answer(context, agent, answer):
    """専門担当の最終回答を利用者へ返す前に連絡先を検査する。

    INPUT: context（RunContextWrapper）は実行状態、agent（Agent）は担当、
    answer（str）は担当が生成した最終回答。
    OUTPUT: GuardrailFunctionOutput。連絡先の種類と停止の要否を返す。
    """
    problems = check_output(answer)

    # 個人情報が見つかれば、その回答を返す前に実行を止める。
    return GuardrailFunctionOutput(
        output_info=problems, tripwire_triggered=bool(problems)
    )
