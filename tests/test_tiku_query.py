# -*- coding: utf-8 -*-
"""Tiku.query() 单题查询与缓存/重做反馈分支的回归测试."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.answer import CacheDAO, Tiku  # noqa: E402


class _StubTiku(Tiku):
    """用于离线测试 Tiku.query() 控制流的桩题库."""

    def __init__(self, response=None):
        super().__init__()
        self.name = '测试题库'
        self.DISABLE = False
        self.true_list = ['正确', '对']
        self.false_list = ['错误', '错']
        self._response = response
        self.query_calls = 0

    def _query(self, q_info: dict):
        self.query_calls += 1
        return self._response


class TikuQueryTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._cache_file = Path(self._tmpdir.name) / 'cache.json'
        self._cache_patcher = mock.patch(
            'api.answer.CacheDAO',
            side_effect=lambda: CacheDAO(file=str(self._cache_file)),
        )
        self._cache_patcher.start()

    def tearDown(self):
        self._cache_patcher.stop()
        self._tmpdir.cleanup()

    def test_cache_hit_returns_cached_answer_without_calling_query(self):
        """缓存命中时直接返回去空白后的缓存答案，不触发底层查询."""
        CacheDAO(file=str(self._cache_file)).add_cache('水的化学式是？', ' H2O ')
        tiku = _StubTiku(response='CO2')

        result = tiku.query({'type': 'single', 'title': '1水的化学式是？（2.0分）'})

        self.assertEqual(result, 'H2O')
        self.assertEqual(tiku.query_calls, 0)

    def test_cache_miss_returns_queried_answer_and_writes_cache(self):
        """正常模式缓存未命中时应返回底层查询结果并写入缓存."""
        tiku = _StubTiku(response='  光合作用  ')

        result = tiku.query({'type': 'single', 'title': '2植物吸收光能转化为什么？（1.0分）'})

        self.assertEqual(result, '光合作用')
        self.assertEqual(tiku.query_calls, 1)
        self.assertEqual(
            CacheDAO(file=str(self._cache_file)).get_cache('植物吸收光能转化为什么？'),
            '光合作用',
        )

    def test_invalid_answer_type_is_discarded_and_not_cached(self):
        """答案类型校验未通过时应返回 None 且不写入缓存."""
        tiku = _StubTiku(response='正确')

        result = tiku.query({'type': 'single', 'title': '下列哪项是哺乳动物？'})

        self.assertIsNone(result)
        self.assertEqual(tiku.query_calls, 1)
        self.assertIsNone(
            CacheDAO(file=str(self._cache_file)).get_cache('下列哪项是哺乳动物？')
        )

    def test_work_feedback_skips_cache_without_unbound_error_and_updates_cache(self):
        """重做模式携带 work_feedback 时应跳过旧缓存、不抛 UnboundLocalError 并更新缓存."""
        CacheDAO(file=str(self._cache_file)).add_cache('地球绕着什么转？', '月球')
        tiku = _StubTiku(response='太阳')
        tiku.work_feedback = ['上次回答月球错误，正确答案应为太阳']

        result = tiku.query({'type': 'single', 'title': '地球绕着什么转？'})

        self.assertEqual(result, '太阳')
        self.assertEqual(tiku.query_calls, 1)
        self.assertEqual(
            CacheDAO(file=str(self._cache_file)).get_cache('地球绕着什么转？'),
            '太阳',
        )

    def test_query_failure_returns_none(self):
        """底层查询返回 None 时应返回 None 且不写缓存."""
        tiku = _StubTiku(response=None)

        result = tiku.query({'type': 'single', 'title': '未知题目'})

        self.assertIsNone(result)
        self.assertEqual(tiku.query_calls, 1)
        self.assertIsNone(CacheDAO(file=str(self._cache_file)).get_cache('未知题目'))

    def test_disabled_tiku_returns_none(self):
        """题库禁用时直接返回 None，不访问缓存也不调用底层查询."""
        CacheDAO(file=str(self._cache_file)).add_cache('题目A', '答案A')
        tiku = _StubTiku(response='答案B')
        tiku.DISABLE = True

        result = tiku.query({'type': 'single', 'title': '题目A'})

        self.assertIsNone(result)
        self.assertEqual(tiku.query_calls, 0)


if __name__ == '__main__':
    unittest.main()
