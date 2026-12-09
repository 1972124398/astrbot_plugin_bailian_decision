"""Translate between AstrBot decision questions and Bailian System One."""

import math
import re
from collections.abc import Mapping

from astrbot.api.provider import (
    DecisionAnswer,
    DecisionBooleanAnswer,
    DecisionBooleanQuestion,
    DecisionChoiceAnswer,
    DecisionChoiceQuestion,
    DecisionError,
    DecisionQuestion,
    DecisionScoreAnswer,
    DecisionScoreQuestion,
)

API_PATH = "/compatible-mode/v1"
TOKEN_PLAN_BASE = f"https://token-plan.cn-beijing.maas.aliyuncs.com{API_PATH}"
REGIONAL_BASE = re.compile(
    r"https://(?!token-plan\.)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\."
    r"(?:cn-beijing|ap-southeast-1|us-east-1|eu-central-1|ap-northeast-1|cn-hongkong)"
    r"\.maas\.aliyuncs\.com/compatible-mode/v1"
)
MODEL = "decision-model"
ERROR_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,79}")
REQUEST_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def http_error_message(response) -> str:
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    error = body.get("error")
    error = error if isinstance(error, dict) else {}
    parts = [f"HTTP {response.status_code}"]
    for code in (body.get("error_code"), body.get("code"), error.get("code")):
        if (
            isinstance(code, str)
            and ERROR_CODE.fullmatch(code)
            and not code.lower().startswith("sk-")
        ):
            parts.append(code)
            break
    for request_id in (
        body.get("request_id"),
        error.get("request_id"),
        response.headers.get("x-request-id"),
    ):
        if isinstance(request_id, str) and REQUEST_ID.fullmatch(request_id):
            parts.append(f"请求 ID {request_id}")
            break
    return f"百炼决策请求失败（{'，'.join(parts)}）。"


def endpoint(url: str, *, token_plan: bool) -> str:
    base = url.rstrip("/").removesuffix("/systemone")
    valid = base == TOKEN_PLAN_BASE if token_plan else REGIONAL_BASE.fullmatch(base)
    if not valid:
        raise ValueError("请填写与百炼提供商类型对应的官方决策模型地址。")
    return base + "/systemone"


def encode_questions(questions: Mapping[str, DecisionQuestion]) -> dict:
    if not 1 <= len(questions) <= 16:
        raise ValueError("每次百炼决策请求支持 1～16 道题。")
    payload = {}
    for name, question in questions.items():
        instructions = question.instructions.strip()
        if not isinstance(name, str) or not name.strip() or not instructions:
            raise ValueError("决策问题的 ID 和说明不能为空。")
        item = {"instructions": instructions}
        if isinstance(question, DecisionChoiceQuestion):
            criteria = question.criteria
            if not 2 <= len(criteria) <= 255 or any(
                not isinstance(key, str) or not key.strip() for key in criteria
            ):
                raise ValueError("选择题需要 2～255 个有效选项。")
            item.update(type="choice", criteria=dict(criteria))
        elif isinstance(question, DecisionScoreQuestion):
            criteria = question.criteria
            if not 2 <= len(criteria) <= 255 or any(
                not isinstance(level, str) or not level.strip() for level in criteria
            ):
                raise ValueError("评分题需要 2～255 个等级说明。")
            item.update(type="score", criteria=list(criteria))
        elif isinstance(question, DecisionBooleanQuestion):
            item["type"] = "noul"
            criteria = getattr(question, "criteria", None)
            if criteria is not None:
                if not isinstance(criteria, Mapping) or any(
                    key not in {"true", "false"} or not isinstance(value, str)
                    for key, value in criteria.items()
                ):
                    raise ValueError("是非题只接受 true 和 false 两种选项。")
                item["criteria"] = dict(criteria)
        else:
            raise ValueError("未知的决策题型。")
        payload[name] = item
    return payload


def probability(value) -> float:
    if type(value) not in (float, int) or not 0 <= value <= 1:
        raise DecisionError("百炼返回的概率或置信度无效。")
    return float(value)


def distribution(raw, expected) -> dict[str, float]:
    if not isinstance(raw, dict) or raw.keys() != expected:
        raise DecisionError("百炼返回的概率分布与题目选项不符。")
    values = {key: probability(value) for key, value in raw.items()}
    total = math.fsum(values.values())
    # The official examples include float32 probabilities with small sum error.
    if not math.isclose(total, 1.0, rel_tol=1e-5):
        raise DecisionError("百炼返回的概率分布总和无效。")
    return {key: value / total for key, value in values.items()}


def decode_answers(payload: dict, body) -> dict[str, DecisionAnswer]:
    raw_answers = body.get("answers") if isinstance(body, dict) else None
    if not isinstance(raw_answers, dict) or raw_answers.keys() != payload.keys():
        raise DecisionError("百炼返回的答案与题目不匹配。")
    answers = {}
    for name, question in payload.items():
        raw = raw_answers[name]
        kind = question["type"]
        if not isinstance(raw, dict) or raw.get("type") != kind:
            raise DecisionError("百炼返回的答案题型不匹配。")
        if kind == "noul":
            answers[name] = DecisionBooleanAnswer(probability(raw.get("noul")))
            continue
        confidence = probability(raw.get("confidence"))
        if kind == "choice":
            values = distribution(raw.get("probabilities"), question["criteria"].keys())
            choice = raw.get("choice")
            if (
                not isinstance(choice, str)
                or choice not in values
                or values[choice] < max(values.values()) - 1e-7
            ):
                raise DecisionError("百炼返回了无效的选择题结果。")
            answers[name] = DecisionChoiceAnswer(
                choice, values[choice], values, confidence
            )
            continue
        legend = {str(index): level for index, level in enumerate(question["criteria"])}
        score = raw.get("score")
        if (
            raw.get("legend") != legend
            or type(score) not in (int, float)
            or not 0 <= score <= len(legend) - 1
        ):
            raise DecisionError("百炼返回了无效的评分题结果。")
        values = distribution(raw.get("probabilities"), legend.keys())
        answers[name] = DecisionScoreAnswer(float(score), legend, values, confidence)
    return answers
