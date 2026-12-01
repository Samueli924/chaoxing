# -*- coding: utf-8 -*-
"""GimAPI provider 的配置、响应解析与原生协议回归测试."""
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main as app_main
from api.answer import AI, GimAPI, PROVIDER_REGISTRY, Tiku, TikuFallback


def _base_config(**overrides):
    conf = {
        "gimapi_protocol": "openai",
        "gimapi_endpoint": "https://example.com/v1",
        "gimapi_key": "test-key",
        "gimapi_model": "test-model",
        "min_interval_seconds": "0",
        "http_proxy": "",
        "gimapi_timeout": "20",
        "gimapi_reasoning_effort": "low",
    }
    conf.update(overrides)
    return conf


class GimAPIResponseTest(unittest.TestCase):
    def test_parse_markdown_json(self):
        content = '```json\n{"Answer": ["A", "B"]}\n```'
        self.assertEqual(GimAPI._parse_model_answer(content), "A\nB")

    def test_parse_lowercase_key_and_string_answer(self):
        self.assertEqual(GimAPI._parse_model_answer('{"answer": "正确"}'), "正确")

    def test_parse_json_with_explanation(self):
        content = '答案如下：\n{"Answer": ["内容"]}\n请核对。'
        self.assertEqual(GimAPI._parse_model_answer(content), "内容")

    def test_plain_text_fallback(self):
        self.assertEqual(GimAPI._parse_model_answer("直接答案"), "直接答案")

    def test_null_answer_is_a_miss(self):
        self.assertIsNone(GimAPI._parse_model_answer('{"Answer": [null]}'))
        self.assertEqual(GimAPI._parse_model_answer('{"Answer": ["A", null]}'), "A")

    def test_truncated_structured_answer_is_a_miss(self):
        self.assertIsNone(GimAPI._parse_model_answer('{"Answer": ["选项内容"'))


class GimAPIConfigTest(unittest.TestCase):
    def test_registered_as_provider(self):
        self.assertIs(PROVIDER_REGISTRY["GimAPI"], GimAPI)

    def test_original_providers_are_preserved(self):
        expected = {
            "TikuYanxi",
            "TikuGo",
            "TikuLike",
            "TikuAdapter",
            "AI",
            "SiliconFlow",
            "TikuManual",
        }
        self.assertTrue(expected.issubset(PROVIDER_REGISTRY))

    def test_openai_defaults(self):
        provider = GimAPI()
        provider.config_set(_base_config(
            gimapi_endpoint="",
            gimapi_model="",
            gimapi_key="",
        ))
        with patch.dict("os.environ", {"GIMAPI_API_KEY": "env-key"}, clear=False):
            provider._init_tiku()
        self.assertEqual(provider.protocol, "openai")
        self.assertEqual(provider.key, "env-key")
        self.assertEqual(provider.endpoint, "https://open.bigmodel.cn/api/paas/v4/")
        self.assertEqual(provider.model, "glm-5.3-flash")

    def test_missing_key_fails_fast(self):
        provider = GimAPI()
        provider.config_set(_base_config(gimapi_key="", key=""))
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(ValueError, "API Key"):
                provider._init_tiku()

    def test_environment_key_precedes_legacy_key(self):
        provider = GimAPI()
        provider.config_set(_base_config(gimapi_key="", key="legacy-key"))
        with patch.dict(os.environ, {"GIMAPI_API_KEY": "env-key"}, clear=False):
            provider._init_tiku()
        self.assertEqual(provider.key, "env-key")

    def test_gemini_protocol_uses_gemini_default_model(self):
        provider = GimAPI()
        provider.config_set(_base_config(
            gimapi_protocol="gemini",
            gimapi_endpoint="",
            gimapi_model="",
        ))
        provider._init_tiku()
        self.assertEqual(provider.endpoint, "https://generativelanguage.googleapis.com/v1beta")
        self.assertEqual(provider.model, "gemini-2.5-flash")

    def test_resolve_config_reads_requested_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.ini"
            config_path.write_text(
                "[tiku]\nprovider=GimAPI\ncheck_llm_connection=false\n",
                encoding="utf-8",
            )
            resolved = Tiku.resolve_config({}, str(config_path))

        self.assertEqual(resolved["provider"], "GimAPI")
        self.assertEqual(resolved["check_llm_connection"], "false")

    def test_startup_connection_check_uses_default_config_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.ini"
            config_path.write_text(
                "\n".join([
                    "[tiku]",
                    "provider=GimAPI",
                    "check_llm_connection=true",
                    "delay=0",
                ]),
                encoding="utf-8",
            )
            fake_tiku = Mock()
            with patch.object(
                app_main.Tiku,
                "get_tiku_from_config",
                return_value=fake_tiku,
            ), patch.object(app_main, "Account"), patch.object(app_main, "Chaoxing") as chaoxing_cls:
                test_password = "".join(("unit", "-", "test", "-", "value"))
                result = app_main.init_chaoxing(
                    {
                        "username": "13800000000",
                        "password": test_password,
                        "use_cookies": False,
                    },
                    {},
                    config_path=str(config_path),
                )

        fake_tiku.init_tiku.assert_called_once()
        fake_tiku.check_llm_connection.assert_called_once()
        self.assertIs(result, chaoxing_cls.return_value)

    def test_rejects_unknown_protocol(self):
        provider = GimAPI()
        provider.config_set(_base_config(gimapi_protocol="unknown"))
        with self.assertRaisesRegex(ValueError, "openai 或 gemini"):
            provider._init_tiku()


class GimAPINativeProtocolTest(unittest.TestCase):
    def test_single_query_returns_and_caches_fresh_answer(self):
        provider = AI()
        provider._query = Mock(return_value="选项内容")
        cache = Mock()
        cache.get_cache.return_value = None

        with patch("api.answer.CacheDAO", return_value=cache):
            answer = provider.query({
                "type": "single",
                "title": "测试题目",
                "options": "A. 选项一\nB. 选项内容",
            })

        self.assertEqual(answer, "选项内容")
        cache.add_cache.assert_called_once_with("测试题目", "选项内容")

    def test_gimapi_openai_client_applies_timeout(self):
        provider = GimAPI()
        provider.config_set(_base_config())
        provider._init_tiku()

        with patch("api.answer.OpenAI") as openai_cls:
            provider._make_openai_client()

        openai_cls.assert_called_once_with(
            base_url="https://example.com/v1",
            api_key="test-key",
            timeout=20.0,
        )

    def test_gimapi_openai_client_applies_timeout_with_proxy(self):
        provider = GimAPI()
        provider.config_set(_base_config(http_proxy="http://127.0.0.1:7890"))
        provider._init_tiku()

        with patch("api.answer.httpx.Client") as http_client_cls, patch("api.answer.OpenAI") as openai_cls:
            provider._make_openai_client()

        http_client_cls.assert_called_once_with(proxy="http://127.0.0.1:7890")
        self.assertEqual(openai_cls.call_args.kwargs["timeout"], 20.0)

    def test_original_ai_provider_still_queries(self):
        provider = AI()
        provider.config_set({
            "endpoint": "https://example.com/v1",
            "key": "test-key",
            "model": "test-model",
            "http_proxy": "",
            "min_interval_seconds": "0",
        })
        provider._init_tiku()
        provider.work_feedback = None

        message = Mock()
        message.content = '{"Answer": ["选项内容"]}'
        completion = Mock()
        completion.choices = [Mock(message=message)]
        client = Mock()
        client.chat.completions.create.return_value = completion

        with patch.object(provider, "_make_openai_client", return_value=client):
            answer = provider._query_locked({
                "type": "single",
                "title": "测试题目",
                "options": "A. 选项一\nB. 选项内容",
            })

        self.assertEqual(answer, "选项内容")

    def test_openai_compatible_query(self):
        provider = GimAPI()
        provider.config_set(_base_config())
        provider._init_tiku()
        provider.work_feedback = None

        message = Mock()
        message.content = '{"Answer": ["选项内容"]}'
        completion = Mock()
        completion.choices = [Mock(message=message)]
        client = Mock()
        client.chat.completions.create.return_value = completion

        with patch.object(provider, "_make_openai_client", return_value=client):
            answer = provider._query_locked({
                "type": "single",
                "title": "测试题目",
                "options": "A. 选项一\nB. 选项内容",
            })

        self.assertEqual(answer, "选项内容")
        request = client.chat.completions.create.call_args.kwargs
        self.assertEqual(request["model"], "test-model")
        self.assertIn("选项内容", request["messages"][-1]["content"])

    def test_zhipu_flash_adds_thinking_parameters(self):
        provider = GimAPI()
        provider.config_set(_base_config(
            gimapi_endpoint="https://open.bigmodel.cn/api/paas/v4/",
            gimapi_model="glm-5.3-flash",
        ))
        provider._init_tiku()

        kwargs = provider._completion_kwargs(
            model=provider.model,
            messages=[{"role": "user", "content": "测试"}],
        )

        self.assertEqual(kwargs["extra_body"]["thinking"]["type"], "enabled")
        self.assertFalse(kwargs["extra_body"]["thinking"]["clear_thinking"])
        self.assertEqual(kwargs["extra_body"]["reasoning_effort"], "low")

    def test_native_gemini_query(self):
        provider = GimAPI()
        provider.config_set(_base_config(
            gimapi_protocol="gemini",
            gimapi_endpoint="https://generativelanguage.googleapis.com/v1beta",
        ))
        provider._init_tiku()
        provider.work_feedback = None

        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "candidates": [
                {"content": {"parts": [{"text": '{"Answer": ["选项内容"]}'}]}}
            ]
        }
        with patch("api.answer.requests.post", return_value=response) as post:
            answer = provider._query_locked({
                "type": "single",
                "title": "测试题目",
                "options": "A. 选项一\nB. 选项内容",
            })

        self.assertEqual(answer, "选项内容")
        request = post.call_args
        self.assertIn("/models/test-model:generateContent", request.args[0])
        self.assertEqual(request.kwargs["headers"]["x-goog-api-key"], "test-key")
        self.assertFalse(request.kwargs["allow_redirects"])
        payload = request.kwargs["json"]
        self.assertEqual(payload["generationConfig"]["responseMimeType"], "application/json")
        self.assertIn("选项内容", payload["contents"][0]["parts"][0]["text"])

    def test_work_feedback_is_isolated_between_concurrent_queries(self):
        barrier = threading.Barrier(2)
        seen = {}
        seen_lock = threading.Lock()

        class FeedbackProbe(AI):
            def _query_all(self, q_list, query_delay=0.0):
                barrier.wait(timeout=5)
                feedback_text = self._build_work_feedback_text()
                with seen_lock:
                    seen[q_list[0]["title"]] = feedback_text
                return ["答案"] * len(q_list)

        provider = FeedbackProbe()
        provider.work_feedback = None

        def run_query(feedback, title):
            provider.query_all(
                [{"title": title, "type": "completion", "options": ""}],
                work_feedback=[feedback],
            )

        threads = [
            threading.Thread(target=run_query, args=("feedback-A", "题目-A")),
            threading.Thread(target=run_query, args=("feedback-B", "题目-B")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)

        self.assertIn("feedback-A", seen["题目-A"])
        self.assertNotIn("feedback-B", seen["题目-A"])
        self.assertIn("feedback-B", seen["题目-B"])
        self.assertNotIn("feedback-A", seen["题目-B"])

    def test_work_feedback_propagates_through_fallback_provider(self):
        seen = []

        class FeedbackProbe(AI):
            def query_all(self, q_list, query_delay=0.0, work_feedback=None):
                seen.append(self._build_work_feedback_text())
                return ["答案"] * len(q_list)

        fallback = TikuFallback([FeedbackProbe()])
        fallback.query_all(
            [{"title": "题目", "type": "completion", "options": ""}],
            work_feedback=["fallback-feedback"],
        )

        self.assertIn("fallback-feedback", seen[0])


if __name__ == "__main__":
    unittest.main()
