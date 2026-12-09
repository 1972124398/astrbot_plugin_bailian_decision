import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx
from astrbot.api.provider import (
    DecisionBooleanQuestion,
    DecisionChoiceQuestion,
    DecisionError,
    DecisionScoreQuestion,
)
from astrbot.core.provider.decision import DecisionService
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.provider.register import provider_cls_map
from astrbot.core.provider.sources.system_one_decision_source import (
    SystemOneDecisionProvider,
)
from astrbot.dashboard.services.config_service import ProviderConfigService

from astrbot_plugin_bailian_decision.bailian import TOKEN_PLAN_BASE
from astrbot_plugin_bailian_decision.main import (
    BailianDecisionPlugin,
    BailianDecisionProvider,
)

BASE = "https://ws-test.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
PROBABILITIES = {
    "pending_payment": 3.6634898492593493e-7,
    "pending_delivery": 0.9999921321868896,
    "signed": 0.0000033668684409349225,
    "cancelled": 4.810578957403777e-8,
    "other": 0.000004223978066875134,
}


class IntegrationTest(IsolatedAsyncioTestCase):
    async def test_native_rejects_documented_rounding(self):
        def handler(_request):
            return httpx.Response(
                200,
                json={
                    "answers": {
                        "order": {
                            "type": "choice",
                            "choice": "pending_delivery",
                            "probabilities": PROBABILITIES,
                            "confidence": 0.9,
                        }
                    }
                },
            )

        native = SystemOneDecisionProvider(
            {"api_base": BASE, "model": "decision-model"},
            {},
            httpx.MockTransport(handler),
        )
        self.addAsyncCleanup(native.terminate)
        with self.assertRaises(DecisionError):
            await native.ask(
                {
                    "order": DecisionChoiceQuestion(
                        "订单状态？", dict.fromkeys(PROBABILITIES, "说明")
                    )
                }
            )

    async def test_provider_registration_calls_retains_id_and_reloads(self):
        config = {"provider": [], "provider_settings": {}}
        manager = ProviderManager(
            SimpleNamespace(confs={"default": config}),
            None,
            SimpleNamespace(default_persona=None),
        )
        plugin = BailianDecisionPlugin(SimpleNamespace(provider_manager=manager))
        self.addAsyncCleanup(plugin.terminate)
        await plugin.initialize()
        dashboard = ProviderConfigService(
            SimpleNamespace(astrbot_config=config, provider_manager=manager)
        )
        templates = dashboard.get_provider_schema()["config_schema"]["provider"][
            "config_template"
        ]
        calls = []

        def handler(request):
            sent = json.loads(request.content)
            calls.append((str(request.url), request.headers["Authorization"], sent))
            if "test" in sent["questions"]:
                if not sent["state"]:
                    return httpx.Response(400, json={"error_code": "STATE_INVALID"})
                return httpx.Response(
                    200, json={"answers": {"test": {"type": "noul", "noul": 0.87}}}
                )
            return httpx.Response(
                200,
                json={
                    "answers": {
                        "order": {
                            "type": "choice",
                            "choice": "pending_delivery",
                            "probabilities": PROBABILITIES,
                            "confidence": 0.9,
                        },
                        "urgent": {"type": "noul", "noul": 0.87},
                        "risk": {
                            "type": "score",
                            "score": 0.6,
                            "legend": {"0": "低", "1": "高"},
                            "probabilities": {"0": 0.4, "1": 0.60000005},
                            "confidence": 0.8,
                        },
                    }
                },
            )

        for adapter, base, key in (
            ("aliyun_bailian_decision", BASE, "sk-example"),
            (
                "aliyun_bailian_token_plan_decision",
                TOKEN_PLAN_BASE + "/systemone",
                "sk-sp-example",
            ),
        ):
            template = templates[adapter]
            self.assertEqual(template["provider_type"], "decision")
            self.assertEqual(template["api_key"], "")
            ident = template["id"]
            provider_config = {
                **template,
                "enable": True,
                "api_base": base,
                "api_key": key,
            }
            config["provider"].append(provider_config)
            await manager.load_provider(provider_config)
            provider = manager.inst_map[ident]
            await provider.client.aclose()
            provider.client = httpx.AsyncClient(
                transport=httpx.MockTransport(handler),
                headers={"Authorization": f"Bearer {key}"},
            )
            state = {"input": "订单还没到"}
            answers = await DecisionService(manager).ask(
                {
                    "order": DecisionChoiceQuestion(
                        "订单状态？", dict.fromkeys(PROBABILITIES, "说明")
                    ),
                    "urgent": DecisionBooleanQuestion("是否紧急？"),
                    "risk": DecisionScoreQuestion("风险多高？", ["低", "高"]),
                },
                state,
                provider_id=ident,
            )
            self.assertEqual(answers["order"].choice, "pending_delivery")
            self.assertAlmostEqual(sum(answers["order"].probabilities.values()), 1)
            self.assertEqual(answers["urgent"].probability, 0.87)
            self.assertEqual(answers["risk"].score, 0.6)
            self.assertAlmostEqual(sum(answers["risk"].probabilities.values()), 1)
            url, authorization, sent = calls[-1]
            self.assertEqual(url, base.removesuffix("/systemone") + "/systemone")
            self.assertEqual(authorization, f"Bearer {key}")
            self.assertEqual(sent["model"], "decision-model")
            self.assertEqual(sent["state"], state)
            self.assertEqual(sent["questions"]["urgent"]["type"], "noul")
            await provider.test()
            self.assertEqual(calls[-1][2]["questions"]["test"]["type"], "noul")
            self.assertIn("订单", calls[-1][2]["state"])
            for state in (None, {}, [], "  "):
                await provider.ask(
                    {"test": DecisionBooleanQuestion("此题有额外背景吗？")}, state
                )
                self.assertTrue(calls[-1][2]["state"].strip())

        await plugin.terminate()
        self.assertNotIn("aliyun_bailian_decision", provider_cls_map)
        self.assertEqual(manager.decision_provider_insts, [])
        manager._mcp_init_task = object()
        await plugin.initialize()
        self.assertEqual(len(manager.decision_provider_insts), 2)

    async def test_http_400_reports_safe_error_metadata(self):
        request_id = "c835bcf8-ed96-9580-8578-cdf94f7efa71"
        provider = BailianDecisionProvider(
            {"api_base": BASE, "api_key": "sk-example"}, {}
        )
        await provider.client.aclose()
        provider.client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    400,
                    json={
                        "error_code": "STATE_INVALID",
                        "code": "InvalidParameter",
                        "message": "private state and sk-example",
                        "request_id": request_id,
                    },
                )
            )
        )
        self.addAsyncCleanup(provider.terminate)

        with self.assertRaises(DecisionError) as raised:
            await provider.test()
        self.assertEqual(
            str(raised.exception),
            f"百炼决策请求失败（HTTP 400，STATE_INVALID，请求 ID {request_id}）。",
        )

    async def test_credentials_address_and_invalid_distribution(self):
        with self.assertRaises(ValueError):
            BailianDecisionProvider(
                {"api_base": BASE + ".example.net", "api_key": "sk-example"}, {}
            )
        with self.assertRaises(ValueError):
            BailianDecisionProvider({"api_base": BASE, "api_key": "sk-sp-example"}, {})
        with patch.dict("os.environ", {"TEST_DECISION_KEY": "sk-example"}):
            provider = BailianDecisionProvider(
                {"api_base": BASE, "api_key": "$TEST_DECISION_KEY"}, {}
            )
        self.assertEqual(provider.client.headers["Authorization"], "Bearer sk-example")
        await provider.client.aclose()

        def handler(_request):
            return httpx.Response(
                200,
                json={
                    "answers": {
                        "q": {
                            "type": "choice",
                            "choice": "yes",
                            "probabilities": {"yes": 0.5, "no": 0.1},
                            "confidence": 1,
                        }
                    }
                },
            )

        provider.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(provider.terminate)
        with self.assertRaisesRegex(DecisionError, "概率分布总和"):
            await provider.ask(
                {
                    "q": DecisionChoiceQuestion(
                        "适合回复吗？", {"yes": "可以", "no": "等一会"}
                    )
                }
            )
