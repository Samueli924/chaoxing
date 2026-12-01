# -*- coding: utf-8 -*-
"""GimAPI provider 的配置、响应解析与原生协议回归测试."""
import unittest
from unittest.mock import Mock, patch

from api.answer import AI, GimAPI, PROVIDER_REGISTRY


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

    def test_rejects_unknown_protocol(self):
        provider = GimAPI()
        provider.config_set(_base_config(gimapi_protocol="unknown"))
        with self.assertRaisesRegex(ValueError, "openai 或 gemini"):
            provider._init_tiku()


class GimAPINativeProtocolTest(unittest.TestCase):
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
        payload = request.kwargs["json"]
        self.assertEqual(payload["generationConfig"]["responseMimeType"], "application/json")
        self.assertIn("选项内容", payload["contents"][0]["parts"][0]["text"])


if __name__ == "__main__":
    unittest.main()
