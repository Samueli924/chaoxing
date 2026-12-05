# -*- coding: utf-8 -*-
"""Issue #612 的回归测试：未开放章节不再无限重试."""
import os
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402


class DummyChaoxing:
    """仅提供 process_chapter 所需的最小接口，不发任何网络请求."""

    def __init__(self, job_info):
        """初始化测试替身，保存固定的任务点数据."""
        self.job_info = job_info
        self.rate_limiter = _NoopRateLimiter()

    def get_job_list(self, course, point):
        return self.job_info["jobs"], self.job_info["job_info"]


class _NoopRateLimiter:
    def limit_rate(self, *args, **kwargs):
        return None


class JobProcessorTestCase(unittest.TestCase):
    def setUp(self):
        main.logger.remove()  # 关闭所有 handler，避免测试日志刷屏

    def _make_processor(self, job_info, notopen_action="retry", max_tries=3):
        course = {"title": "课程"}
        point = {"title": "章节", "has_finished": False}
        task = main.ChapterTask(index=0, point=point, course=course)
        config = {
            "speed": 1.0,
            "jobs": 1,
            "notopen_action": notopen_action,
            "retry_interval": 0.01,
        }
        processor = main.JobProcessor(DummyChaoxing(job_info), [task], config)
        processor.max_tries = max_tries
        return processor, task

    def _run_with_timeout(self, processor, timeout=5.0):
        """在独立线程中运行 run()，超时抛出异常，避免旧代码无限重试导致测试永久卡死."""
        exception = {}

        def target():
            try:
                processor.run()
            except BaseException as exc:  # noqa: BLE001 - 子线程异常需在主线程重新抛出
                exception["exc"] = exc

        thread = threading.Thread(target=target)
        thread.daemon = True
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            self.fail(
                f"JobProcessor.run() 超过 {timeout}s 未返回，疑似无限重试（Issue #612）"
            )
        if exception:
            raise exception["exc"]

    def _not_open_job_info(self):
        return {"jobs": [], "job_info": {"notOpen": True}}

    def _error_job_info(self):
        # 未知任务类型会走 ERROR 分支，不依赖网络。
        return {"jobs": [{"type": "unknown"}], "job_info": {}}

    def test_not_open_does_not_retry_forever(self):
        processor, _ = self._make_processor(self._not_open_job_info(), max_tries=3)
        self._run_with_timeout(processor)

    def test_not_open_tries_increment(self):
        processor, task = self._make_processor(self._not_open_job_info(), max_tries=3)
        self._run_with_timeout(processor)
        self.assertEqual(task.tries, 3)

    def test_not_open_stops_after_max_tries(self):
        processor, task = self._make_processor(self._not_open_job_info(), max_tries=3)
        self._run_with_timeout(processor)
        self.assertEqual(task.tries, 3)
        self.assertTrue(processor.task_queue.empty())
        self.assertTrue(processor.retry_queue.empty())
        self.assertEqual(processor.task_queue.unfinished_tasks, 0)

    def test_not_open_queue_joins_normally(self):
        for _ in range(3):
            processor, _ = self._make_processor(self._not_open_job_info(), max_tries=3)
            self._run_with_timeout(processor)

    def test_not_open_continue_skips_without_retry(self):
        processor, task = self._make_processor(
            self._not_open_job_info(), notopen_action="continue", max_tries=3
        )
        self._run_with_timeout(processor)
        self.assertEqual(task.tries, 0)
        self.assertTrue(processor.retry_queue.empty())

    def test_error_retry_behavior_unchanged(self):
        processor, task = self._make_processor(self._error_job_info(), max_tries=3)
        self._run_with_timeout(processor)
        self.assertEqual(task.tries, 3)
        self.assertIn(task, processor.failed_tasks)

    def test_success_does_not_retry(self):
        # 已完成章节直接 SUCCESS，不应有任何重试。
        # 用"任务列表为空、非未开放"的替身，模拟所有任务 isPassed 的场景。
        course = {"title": "课程"}
        point = {"title": "章节", "has_finished": True}
        task = main.ChapterTask(index=0, point=point, course=course)
        config = {
            "speed": 1.0,
            "jobs": 1,
            "notopen_action": "retry",
            "retry_interval": 0.01,
        }
        finished_job_info = {"jobs": [], "job_info": {}}
        processor = main.JobProcessor(DummyChaoxing(finished_job_info), [task], config)
        processor.max_tries = 3
        self._run_with_timeout(processor)
        self.assertEqual(task.tries, 0)
        self.assertTrue(processor.retry_queue.empty())

    def test_has_finished_but_jobs_exist_still_processed(self):
        """has_finished=True 但仍有未完成任务时，必须继续处理而非跳过（防止假完成）."""
        course = {"title": "课程"}
        point = {"title": "章节", "has_finished": True}
        task = main.ChapterTask(index=0, point=point, course=course)
        config = {
            "speed": 1.0,
            "jobs": 1,
            "notopen_action": "retry",
            "retry_interval": 0.01,
        }
        # 任务列表非空（有 unknown 任务会走 ERROR 分支）
        processor = main.JobProcessor(DummyChaoxing(self._error_job_info()), [task], config)
        processor.max_tries = 1
        self._run_with_timeout(processor)
        # 如果该章节被错误跳过，task.tries 会是 0；现在应被处理走 ERROR 重试
        self.assertGreaterEqual(task.tries, 1)

    def test_locked_chapter_waits_for_its_course_without_blocking_other_courses(self):
        course = {"courseId": "1", "clazzId": "1", "cpi": "1", "title": "同名课程"}
        other_course = {**course, "clazzId": "2"}
        prerequisite = {"id": "a", "title": "前置章节"}
        locked = {"id": "b", "title": "待解锁章节", "need_unlock": True}
        other = {"id": "c", "title": "另一班级的章节"}
        open_chapter = {"id": "d", "title": "已开放章节"}
        tasks = [main.ChapterTask(0, prerequisite, course), main.ChapterTask(1, open_chapter, course),
                 main.ChapterTask(2, locked, course),
                 main.ChapterTask(0, other, other_course)]
        prerequisite_finished = threading.Event()
        other_started = threading.Event()
        course_refreshed = threading.Event()
        client = Mock()
        course_order = []

        def process(client, course, point, speed):
            if point is not other:
                course_order.append(point["id"])
            if point is prerequisite:
                if not other_started.wait(2):
                    return main.ChapterResult.ERROR
                prerequisite_finished.set()
            elif point is other:
                other_started.set()
            elif point is open_chapter and not course_refreshed.is_set():
                return main.ChapterResult.ERROR
            elif not prerequisite_finished.is_set() or point.get("need_unlock"):
                return main.ChapterResult.ERROR
            return main.ChapterResult.SUCCESS

        def refresh(*args):
            course_refreshed.set()
            return {"points": [{**locked, "need_unlock": not prerequisite_finished.is_set()}]}

        client.get_course_point.side_effect = refresh
        processor = main.JobProcessor(client, tasks, {"speed": 1.0, "jobs": 2})
        with patch.object(main, "process_chapter", side_effect=process):
            self._run_with_timeout(processor)
        client.get_course_point.assert_called_once_with("1", "1", "1")
        self.assertTrue(all(task.result == main.ChapterResult.SUCCESS for task in tasks))
        self.assertTrue(all(task.tries == 0 for task in tasks))
        self.assertEqual(course_order, ["a", "d", "b"])
        self.assertFalse(processor.blocked_tasks)

    def test_unlocked_course_can_use_two_workers(self):
        course = {"courseId": "1", "clazzId": "1", "title": "课程"}
        tasks = [main.ChapterTask(index, {"title": str(index), "need_unlock": False}, course)
                 for index in range(2)]
        both_started = threading.Barrier(2, timeout=2)
        client = Mock()

        def process(*args):
            both_started.wait()
            return main.ChapterResult.SUCCESS

        processor = main.JobProcessor(client, tasks, {"speed": 1.0, "jobs": 2})
        processor.max_tries = 1
        with patch.object(main, "process_chapter", side_effect=process):
            self._run_with_timeout(processor)
        self.assertTrue(all(task.result == main.ChapterResult.SUCCESS for task in tasks))
        client.get_course_point.assert_not_called()

    def test_chapter_that_remains_locked_is_reported_without_processing(self):
        course = {"courseId": "1", "clazzId": "1", "cpi": "1", "title": "课程"}
        open_point = {"id": "a", "title": "已开放章节"}
        locked = {"id": "b", "title": "待解锁章节", "need_unlock": True}
        tasks = [main.ChapterTask(0, open_point, course), main.ChapterTask(1, locked, course)]
        client = Mock()
        client.get_course_point.return_value = {"points": [locked]}
        processor = main.JobProcessor(client, tasks, {"speed": 1.0, "jobs": 2})
        with patch.object(main, "process_chapter", return_value=main.ChapterResult.SUCCESS) as process:
            self._run_with_timeout(processor)
        process.assert_called_once_with(client, course, open_point, 1.0)
        self.assertEqual(processor.blocked_tasks, [tasks[1]])
        self.assertEqual(tasks[1].tries, 0)

    def test_only_confirmed_complete_chapter_skips_processing(self):
        course = {"courseId": "1", "clazzId": "1", "title": "课程"}
        completed = {"title": "已完成章节", "completion_confirmed": True}
        uncertain = {"title": "需检查章节", "has_finished": True}
        tasks = [main.ChapterTask(0, completed, course), main.ChapterTask(1, uncertain, course)]
        client = Mock()
        processor = main.JobProcessor(client, tasks, {"speed": 1.0, "jobs": 1})
        with patch.object(main, "process_chapter", return_value=main.ChapterResult.SUCCESS) as process:
            self._run_with_timeout(processor)
        process.assert_called_once_with(client, course, uncertain, 1.0)
        client.get_course_point.assert_not_called()
        self.assertEqual(tasks[0].result, main.ChapterResult.SUCCESS)
        self.assertEqual(tasks[0].tries, 0)


if __name__ == "__main__":
    unittest.main()
