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

    def test_keyboard_interrupt_bounds_queue_shutdown_wait(self):
        processor, _ = self._make_processor(self._error_job_info())
        processor.task_queue.unfinished_tasks = 1
        with patch.object(processor.task_queue, "join", side_effect=KeyboardInterrupt) as join, patch(
            "main.time.monotonic", side_effect=[0, 6]
        ), patch("main.threading.Thread.start"), patch("main.time.sleep"):
            with self.assertRaises(KeyboardInterrupt):
                processor.run()
        self.assertTrue(processor.face_verification_cancelled.is_set())
        join.assert_called_once()

    def test_second_keyboard_interrupt_escapes_shutdown_wait(self):
        processor, _ = self._make_processor(self._error_job_info())
        processor.task_queue.unfinished_tasks = 1
        with patch.object(processor.task_queue, "join", side_effect=KeyboardInterrupt) as join, patch(
            "main.time.monotonic", side_effect=[0, KeyboardInterrupt]
        ), patch("main.threading.Thread.start"), patch("main.time.sleep"):
            with self.assertRaises(KeyboardInterrupt):
                processor.run()
        self.assertTrue(processor.face_verification_cancelled.is_set())
        join.assert_called_once()

    def test_chapter_stops_before_next_job_after_cancellation(self):
        chaoxing = Mock()
        chaoxing.rate_limiter.limit_rate.return_value = None
        chaoxing.get_job_list.return_value = ([{"type": "document"}, {"type": "document"}], {})
        cancelled = threading.Event()

        def finish_first_job(*args, **kwargs):
            cancelled.set()
            return main.StudyResult.SUCCESS

        with unittest.mock.patch("main.process_job", side_effect=finish_first_job) as process_job:
            result = main.process_chapter(
                chaoxing,
                {"title": "课程"},
                {"id": "chapter-1", "title": "章节", "has_finished": False},
                1.0,
                cancel_event=cancelled,
            )
        self.assertIs(result, main.ChapterResult.ERROR)
        process_job.assert_called_once()

    def test_face_challenge_preserves_the_forbidden_video_job(self):
        course = {"title": "课程"}
        point = {"id": "chapter-1", "title": "章节", "has_finished": False}
        first_job = {"type": "video", "jobid": "first", "name": "视频一"}
        blocked_job = {"type": "video", "jobid": "blocked", "name": "视频二"}
        task = main.ChapterTask(index=0, point=point, course=course)
        chaoxing = Mock()
        chaoxing.rate_limiter.limit_rate.return_value = None
        chaoxing.get_job_list.return_value = ([first_job, blocked_job], {})
        chaoxing.study_video.side_effect = [
            main.StudyResult.ERROR,
            main.StudyResult.ERROR,
            main.StudyResult.FORBIDDEN,
        ]

        result = main.process_chapter(chaoxing, course, point, 1.0, task=task)

        self.assertIs(result, main.ChapterResult.FACE_CHALLENGE)
        self.assertIs(task.face_job, blocked_job)

    def test_face_challenge_runs_verification_without_retry(self):
        processor, task = self._make_processor(self._error_job_info())
        blocked_job = {"jobid": "blocked", "objectid": "object-2"}
        task.face_job = blocked_job
        chaoxing = Mock()
        session = object()
        chaoxing.get_face_qr.return_value = ("章节", {"qr_base64": "cG5n", "status_tokens": {}}, session)
        processor.chaoxing = chaoxing
        with unittest.mock.patch("main.process_chapter", return_value=main.ChapterResult.FACE_CHALLENGE), unittest.mock.patch(
            "main.wait_for_face_verification", return_value=True
        ) as wait_for_verification, unittest.mock.patch("api.base.SessionManager.get_session", return_value=object()):
            self._run_with_timeout(processor)
        chaoxing.get_face_qr.assert_called_once_with(task.course, task.point, blocked_job)
        wait_for_verification.assert_called_once()
        self.assertIs(wait_for_verification.call_args.args[2], session)
        self.assertEqual(task.tries, 0)
        self.assertTrue(processor.retry_queue.empty())
        self.assertNotIn(task, processor.failed_tasks)
        self.assertTrue(processor.face_verification_complete.is_set())

    def test_verification_error_does_not_leave_queue_unfinished(self):
        processor, task = self._make_processor(self._error_job_info(), max_tries=1)
        chaoxing = Mock()
        session = object()
        chaoxing.get_face_qr.return_value = ("章节", {"qr_base64": "cG5n", "status_tokens": {}}, session)
        processor.chaoxing = chaoxing
        with unittest.mock.patch("main.process_chapter", return_value=main.ChapterResult.FACE_CHALLENGE), unittest.mock.patch(
            "main.wait_for_face_verification", side_effect=RuntimeError("poll failed")
        ), unittest.mock.patch("api.base.SessionManager.get_session", return_value=object()):
            self._run_with_timeout(processor)
        self.assertEqual(task.tries, 1)
        self.assertIn(task, processor.failed_tasks)
        self.assertEqual(processor.task_queue.unfinished_tasks, 0)

    def test_concurrent_face_challenges_start_only_one_verification(self):
        processor, first_task = self._make_processor(self._error_job_info())
        second_task = main.ChapterTask(index=1, point={"id": "chapter-2", "title": "章节2"}, course=first_task.course)
        processor.tasks = [first_task, second_task]
        processor.worker_num = 2
        chaoxing = Mock()
        session = object()
        chaoxing.get_face_qr.return_value = ("章节", {"qr_base64": "cG5n", "status_tokens": {}}, session)
        processor.chaoxing = chaoxing
        barrier = threading.Barrier(2)

        def challenge_after_both_workers_arrive(*args, **kwargs):
            barrier.wait(timeout=2)
            return main.ChapterResult.FACE_CHALLENGE

        with unittest.mock.patch("main.process_chapter", side_effect=challenge_after_both_workers_arrive), unittest.mock.patch(
            "main.wait_for_face_verification", return_value=True
        ) as wait_for_verification, unittest.mock.patch("api.base.SessionManager.get_session", return_value=object()):
            self._run_with_timeout(processor)
        chaoxing.get_face_qr.assert_called_once()
        wait_for_verification.assert_called_once()
        self.assertTrue(processor.retry_queue.empty())
        self.assertFalse(processor.failed_tasks)

    def test_forbidden_video_is_preserved_without_audio_fallback(self):
        chaoxing = Mock()
        chaoxing.study_video.return_value = main.StudyResult.FORBIDDEN
        result = main.process_job(
            chaoxing,
            {"title": "课程"},
            {"type": "video", "jobid": "job-1"},
            {},
            1.0,
        )
        self.assertIs(result, main.StudyResult.FORBIDDEN)
        chaoxing.study_video.assert_called_once()

    def test_chapter_propagates_face_challenge_result(self):
        chaoxing = Mock()
        chaoxing.rate_limiter.limit_rate.return_value = None
        chaoxing.get_job_list.return_value = ([{"type": "video", "jobid": "job-1"}], {})
        chaoxing.study_video.return_value = main.StudyResult.FORBIDDEN
        result = main.process_chapter(
            chaoxing,
            {"title": "课程"},
            {"id": "chapter-1", "title": "章节", "has_finished": False},
            1.0,
        )
        self.assertIs(result, main.ChapterResult.FACE_CHALLENGE)

    def test_forbidden_result_enum_remains_failure(self):
        self.assertTrue(main.StudyResult.FORBIDDEN.is_failure())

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


if __name__ == "__main__":
    unittest.main()