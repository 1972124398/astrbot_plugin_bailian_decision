"""Register Bailian and Token Plan providers in AstrBot's Decision category."""

import asyncio
import math
import os
from collections.abc import Mapping

import httpx
from astrbot.api import logger
from astrbot.api.provider import (
    DecisionAnswer,
    DecisionBooleanQuestion,
    DecisionError,
    DecisionQuestion,
    DecisionState,
    ProviderType,
)
from astrbot.api.star import Star
from astrbot.core.provider.provider import DecisionProvider
from astrbot.core.provider.register import (
    provider_cls_map,
    provider_registry,
    register_provider_adapter,
)
from astrbot.core.provider.sources.request_retry import retry_provider_request

from .bailian import (
    MODEL,
    TOKEN_PLAN_BASE,
    decode_answers,
    encode_questions,
    endpoint,
    http_error_message,
)


class BailianDecisionProvider(DecisionProvider):
    token_plan = False
    base = ""
    key_env = "DASHSCOPE_API_KEY"

    def __init__(self, provider_config: dict, provider_settings: dict) -> None:
        super().__init__(provider_config, provider_settings)
        self.url = endpoint(
            str(provider_config.get("api_base") or self.base).strip(),
            token_plan=self.token_plan,
        )
        key = str(provider_config.get("api_key") or "").strip()
        env_var = key[1:] if key.startswith("$") else self.key_env
        if not key or key.startswith("$"):
            key = os.getenv(env_var, "").strip()
        if (
            not key
            or any(char.isspace() for char in key)
            or key.startswith("sk-sp-") != self.token_plan
        ):
            raise ValueError("请为该提供商填写与百炼计费类型匹配的 API Key。")
        model = str(provider_config.get("model") or MODEL).strip()
        if model != MODEL:
            raise ValueError(f"请使用正式版模型 {MODEL}。")
        self.set_model(model)
        timeout = float(provider_config.get("timeout", 3))
        self.total_timeout = float(provider_config.get("total_timeout", 5))
        concurrency = int(provider_config.get("max_concurrency", 4))
        if not (
            math.isfinite(timeout)
            and timeout > 0
            and math.isfinite(self.total_timeout)
            and self.total_timeout > 0
            and concurrency > 0
        ):
            raise ValueError("超时时间与最大并发数必须为正数。")
        self.slot = asyncio.Semaphore(concurrency)
        self.client = httpx.AsyncClient(
            timeout=timeout,
            proxy=str(provider_config.get("proxy") or "").strip() or None,
            headers={"Authorization": f"Bearer {key}"},
            follow_redirects=False,
            trust_env=False,
        )

    async def ask(
        self,
        questions: Mapping[str, DecisionQuestion],
        state: DecisionState | None = None,
        *,
        request_max_retries: int = 0,
    ) -> Mapping[str, DecisionAnswer]:
        encoded = encode_questions(questions)
        # Bailian rejects an empty state, including the host's generic test payload.
        if not state or (isinstance(state, str) and not state.strip()):
            state = "本次判断没有额外背景。"

        async def post():
            response = await self.client.post(
                self.url,
                json={
                    "model": self.get_model(),
                    "state": state,
                    "questions": encoded,
                },
            )
            response.raise_for_status()
            return response.json()

        try:
            async with asyncio.timeout(self.total_timeout), self.slot:
                body = await retry_provider_request(
                    "Bailian Decision", post, max_attempts=request_max_retries + 1
                )
        except (TimeoutError, httpx.TimeoutException):
            raise DecisionError("百炼决策请求超时。") from None
        except httpx.HTTPStatusError as error:
            raise DecisionError(http_error_message(error.response)) from None
        except (httpx.RequestError, ValueError, TypeError):
            raise DecisionError("百炼决策请求失败或返回了无效 JSON。") from None
        return decode_answers(encoded, body)

    async def test(self) -> None:
        await self.ask(
            {"test": DecisionBooleanQuestion("买家是否在申请退款？")},
            "买家要求退回已支付的订单款项。",
        )

    async def terminate(self) -> None:
        await self.client.aclose()


class TokenPlanDecisionProvider(BailianDecisionProvider):
    token_plan = True
    base = TOKEN_PLAN_BASE
    key_env = "BAILIAN_TOKEN_PLAN_API_KEY"


ADAPTERS = {
    "aliyun_bailian_decision": (
        BailianDecisionProvider,
        "阿里云百炼决策模型",
        "bailian_decision",
    ),
    "aliyun_bailian_token_plan_decision": (
        TokenPlanDecisionProvider,
        "阿里云百炼 Token Plan 决策模型",
        "bailian_token_plan_decision",
    ),
}


class BailianDecisionPlugin(Star):
    async def initialize(self) -> None:
        manager = self.context.provider_manager
        async with manager.reload_lock:
            for name, (provider, display, provider_id) in ADAPTERS.items():
                register_provider_adapter(
                    name,
                    display,
                    provider_type=ProviderType.DECISION,
                    provider_display_name=display,
                    default_config_tmpl={
                        "id": provider_id,
                        "type": name,
                        "provider": "dashscope",
                        "provider_type": "decision",
                        "enable": False,
                        "api_key": "",
                        "api_base": provider.base,
                        "model": MODEL,
                        "timeout": 3,
                        "total_timeout": 5,
                        "max_concurrency": 4,
                        "proxy": "",
                    },
                )(provider)

            if getattr(manager, "_mcp_init_task", None) is not None:
                for config in manager.providers_config:
                    merged = manager.get_merged_provider_config(config)
                    if (
                        merged.get("type") in ADAPTERS
                        and merged.get("enable")
                        and merged["id"] not in manager.inst_map
                    ):
                        try:
                            await manager.load_provider(config)
                        except (RuntimeError, ValueError, TypeError) as error:
                            logger.warning(
                                "百炼决策提供商加载失败 (%s)", type(error).__name__
                            )
                if (
                    manager.curr_decision_provider_inst is None
                    and manager.decision_provider_insts
                ):
                    manager.curr_decision_provider_inst = (
                        manager.decision_provider_insts[0]
                    )

    async def terminate(self) -> None:
        manager = self.context.provider_manager
        async with manager.reload_lock:
            for provider_id, instance in list(manager.inst_map.items()):
                if isinstance(instance, BailianDecisionProvider):
                    await manager.terminate_provider(provider_id)
            for name, (provider, _, _) in ADAPTERS.items():
                metadata = provider_cls_map.get(name)
                if metadata is not None and metadata.cls_type is provider:
                    del provider_cls_map[name]
                    provider_registry.remove(metadata)
            if (
                manager.curr_decision_provider_inst is None
                and manager.decision_provider_insts
            ):
                manager.curr_decision_provider_inst = manager.decision_provider_insts[0]
