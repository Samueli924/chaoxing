import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

import requests
import main

from api.faceqr import (
    has_face_demand,
    parse_hidden,
    parse_study_tokens,
    parse_tree_enc,
    fill_tokens_from_job,
    poll_face_status,
    produce_face_qr,
)


class FaceQrParserTests(unittest.TestCase):
    def test_video_progress_display_closes_bar_in_manual_mode(self):
        chaoxing = main.Chaoxing()
        progress = Mock()
        with patch("api.base.TikuManual") as manual_mode:
            manual_mode._manual_lock.locked.return_value = True
            result = chaoxing._update_video_progress_display(progress, 100, 20, "video")
        self.assertIsNone(result)
        self.assertFalse(progress.leave)
        progress.close.assert_called_once()

    def test_video_progress_display_updates_bar_in_normal_mode(self):
        chaoxing = main.Chaoxing()
        progress = Mock()
        with patch("api.base.TikuManual") as manual_mode, patch(
            "api.base.tqdm", return_value=progress
        ) as tqdm_mock:
            manual_mode._manual_lock.locked.return_value = False
            result = chaoxing._update_video_progress_display(None, 100, 20, "video")
        self.assertIs(result, progress)
        tqdm_mock.assert_called_once()
        self.assertEqual(progress.n, 20)
        progress.refresh.assert_called_once()

    @patch("api.base.SessionManager.get_session")
    def test_cancel_during_video_metadata_skips_initial_progress_report(self, get_session):
        cancelled = threading.Event()
        session = Mock()

        def get_video_metadata(*args, **kwargs):
            cancelled.set()
            response = Mock()
            response.json.return_value = {
                "status": "success", "dtoken": "d", "crc": "c", "key": "k", "duration": "100"
            }
            return response

        session.get.side_effect = get_video_metadata
        get_session.return_value = session
        chaoxing = main.Chaoxing()

        with patch.object(chaoxing, "get_fid", return_value="fid"), patch.object(
            chaoxing, "video_progress_log"
        ) as report:
            result = chaoxing.study_video(
                {"clazzId": "class-1"},
                {"objectid": "object-1", "playTime": 0, "name": "video"},
                {},
                cancel_event=cancelled,
            )

        self.assertIs(result, main.StudyResult.TIMEOUT)
        report.assert_not_called()

    @patch("api.base.SessionManager.get_session")
    def test_cancelled_video_stops_before_next_progress_report(self, get_session):
        cancelled = threading.Event()
        session = Mock()
        session.get.return_value.json.return_value = {
            "status": "success", "dtoken": "d", "crc": "c", "key": "k", "duration": "100"
        }
        get_session.return_value = session
        chaoxing = main.Chaoxing()

        def report_progress(*args, **kwargs):
            cancelled.set()
            return False, 200

        with patch.object(chaoxing, "get_fid", return_value="fid"), patch.object(
            chaoxing, "video_progress_log", side_effect=report_progress
        ) as report:
            result = chaoxing.study_video(
                {"clazzId": "class-1"},
                {"objectid": "object-1", "playTime": 0, "name": "video"},
                {},
                cancel_event=cancelled,
            )

        self.assertIs(result, main.StudyResult.TIMEOUT)
        report.assert_called_once()

    @patch("api.base.SessionManager.get_session")
    def test_cancelled_video_does_not_start_network_requests(self, get_session):
        cancelled = unittest.mock.Mock()
        cancelled.is_set.return_value = True
        result = main.Chaoxing().study_video(
            {}, {}, {}, cancel_event=cancelled
        )
        self.assertIs(result, main.StudyResult.TIMEOUT)
        get_session.assert_not_called()

    def test_parse_tree_enc(self):
        html = '<script>var enc = "60f046f94cbf2eb5fc76ba2d0aedd470";</script>'
        self.assertEqual(parse_tree_enc(html), "60f046f94cbf2eb5fc76ba2d0aedd470")
        self.assertIsNone(parse_tree_enc("<html></html>"))

    def test_parse_hidden_accepts_either_attribute_order(self):
        self.assertEqual(parse_hidden('<input id="field" value="alpha"/>', "field"), "alpha")
        self.assertEqual(parse_hidden('<input value="beta" id="field"/>', "field"), "beta")
        self.assertEqual(parse_hidden('<input id="empty" value=""/>', "empty"), "")
        self.assertEqual(parse_hidden('<html></html>', "missing"), "")

    def test_face_demand_requires_exact_one(self):
        self.assertTrue(has_face_demand('<input id="videoCaptureGetQrStatuse" value="1"/>'))
        self.assertTrue(has_face_demand('<input value="1" id="videoCaptureGetQrStatuse"/>'))
        self.assertFalse(has_face_demand('<input id="videoCaptureGetQrStatuse" value="0"/>'))
        self.assertFalse(has_face_demand("<html></html>"))

    def test_parse_study_tokens_extracts_produce_credentials_and_fields(self):
        html = (
            '<input id="fcclazzIdQr" value="106478659"/>'
            '<input value="course-1" id="fccourseIdQr"/>'
            '<script>var qr = "/qr/produce?uuid=uuid-1&enc=enc-1&clazzid=7";</script>'
        )
        tokens = parse_study_tokens(html)
        self.assertEqual(tokens["produceUuid"], "uuid-1")
        self.assertEqual(tokens["produceEnc"], "enc-1")
        self.assertEqual(tokens["fcclazzIdQr"], "106478659")
        self.assertEqual(tokens["fccourseIdQr"], "course-1")
        self.assertIsNone(parse_study_tokens("<html>no token</html>"))


class FaceQrProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tokens = {
            "produceUuid": "uuid-1",
            "produceEnc": "enc-1",
            "fcclazzIdQr": "class-1",
            "videoJobId": "job-1",
            "chapterVideoObjectId": "object-1",
            "collectionTime": "0",
            "videoRandomCollectTime": "0",
            "mid": "mid-1",
            "chapterIdid": "chapter-1",
            "fccourseIdQr": "course-1",
            "fccpiQr": "cpi-1",
        }

    def test_fill_tokens_from_job_supplies_runtime_video_context(self):
        result = fill_tokens_from_job(self.tokens, {"jobid": "job-2", "objectid": "object-2"}, "chapter-2")
        self.assertEqual(result["videoJobId"], "job-2")
        self.assertEqual(result["chapterVideoObjectId"], "object-2")
        self.assertEqual(result["chapterIdid"], "chapter-2")
        self.assertEqual(self.tokens["videoJobId"], "job-1")

    def test_produce_qr_requests_image_and_returns_status_context(self):
        session = Mock()
        session.get.side_effect = [
            Mock(json=lambda: {"url": "encoded-url", "qrcContentEnc": "qr-enc", "newUuid": "new-u", "newEnc": "new-e"}),
            Mock(content=b"\x89PNG\r\n\x1a\nimage-data"),
        ]
        result = produce_face_qr(session, self.tokens)
        self.assertEqual(session.get.call_args_list[0].kwargs["params"]["videojobid"], "job-1")
        image_url = session.get.call_args_list[1].args[0]
        parsed_image_url = urlparse(image_url)
        self.assertEqual(parsed_image_url.scheme, "https")
        self.assertEqual(parsed_image_url.netloc, "mooc1.chaoxing.com")
        self.assertEqual(parsed_image_url.path, "/mooc-ans/phone/course/qrc")
        query = parse_qs(parsed_image_url.query)
        self.assertEqual(query["content"], ["encoded-url"])
        self.assertEqual(query["enc"], ["qr-enc"])
        self.assertEqual(result["qr_base64"], "iVBORw0KGgppbWFnZS1kYXRh")
        self.assertEqual(result["status_tokens"]["uuid"], "new-u")
        self.assertEqual(result["status_tokens"]["chapterId"], "chapter-1")

    def test_produce_qr_encodes_reserved_query_values(self):
        session = Mock()
        content_url = "https://qr.example/path?a=1&b=two+three#fragment"
        session.get.side_effect = [
            Mock(json=lambda: {"url": content_url, "qrcContentEnc": "enc+value&x", "newUuid": "u", "newEnc": "e"}),
            Mock(content=b"\x89PNG\r\n\x1a\nimage-data"),
        ]
        produce_face_qr(session, self.tokens)
        image_url = session.get.call_args_list[1].args[0]
        query = parse_qs(urlparse(image_url).query)
        self.assertEqual(query["content"], [content_url])
        self.assertEqual(query["enc"], ["enc+value&x"])

    def test_produce_qr_rejects_missing_status_credentials(self):
        session = Mock()
        session.get.return_value.json.return_value = {
            "url": "encoded-url",
            "qrcContentEnc": "qr-enc",
        }
        with self.assertRaisesRegex(RuntimeError, "状态凭据"):
            produce_face_qr(session, self.tokens)
        self.assertEqual(session.get.call_count, 1)

    def test_produce_qr_rejects_failed_image_response(self):
        session = Mock()
        session.get.side_effect = [
            Mock(json=lambda: {"url": "encoded-url", "qrcContentEnc": "qr-enc", "newUuid": "u", "newEnc": "e"}),
            Mock(raise_for_status=Mock(side_effect=requests.HTTPError("403")), content=b""),
        ]
        with self.assertRaisesRegex(RuntimeError, "图片请求失败"):
            produce_face_qr(session, self.tokens)

    def test_produce_qr_rejects_non_png_image(self):
        session = Mock()
        session.get.side_effect = [
            Mock(json=lambda: {"url": "encoded-url", "qrcContentEnc": "qr-enc", "newUuid": "u", "newEnc": "e"}),
            Mock(content=b"not an image"),
        ]
        with self.assertRaisesRegex(RuntimeError, "PNG"):
            produce_face_qr(session, self.tokens)

    def test_produce_qr_rejects_invalid_or_missing_url_response(self):
        for json_result in (ValueError("bad json"), {"status": 0}):
            session = Mock()
            session.get.return_value.json.side_effect = json_result if isinstance(json_result, Exception) else None
            if not isinstance(json_result, Exception):
                session.get.return_value.json.return_value = json_result
            with self.subTest(response=json_result), self.assertRaises(RuntimeError):
                produce_face_qr(session, self.tokens)
            self.assertEqual(session.get.call_count, 1)

    def test_poll_status_accepts_only_success_protocol_values(self):
        session = Mock()
        session.get.return_value.status_code = 202
        self.assertTrue(poll_face_status(session, {})["done"])

        session.get.return_value.status_code = 200
        session.get.return_value.json.return_value = {"status": 1}
        self.assertTrue(poll_face_status(session, {})["done"])

        session.get.return_value.json.return_value = {"status": 0}
        self.assertFalse(poll_face_status(session, {})["done"])

        for status in (-1, 2, None):
            session.get.return_value.json.return_value = {"status": status}
            with self.subTest(status=status):
                self.assertTrue(poll_face_status(session, {})["failed"])

        session.get.return_value.status_code = 500
        self.assertTrue(poll_face_status(session, {})["failed"])

        session.get.return_value.status_code = 200
        session.get.return_value.json.side_effect = ValueError("bad json")
        self.assertTrue(poll_face_status(session, {})["failed"])


class ChaoxingFaceQrTests(unittest.TestCase):
    def setUp(self):
        self.course = {"courseId": "course-1", "clazzId": "class-1", "cpi": "cpi-1"}
        self.points = [{"id": str(index), "title": f"chapter-{index}"} for index in range(12)]
        self.tree_html = '<script>var enc = "60f046f94cbf2eb5fc76ba2d0aedd470";</script>'
        self.tokens_html = (
            '<input id="videoCaptureGetQrStatuse" value="1"/>'
            '<input id="videoJobId" value=""/>'
            '<input id="chapterVideoObjectId" value=""/>'
            '<input id="fcclazzIdQr" value="class-1"/>'
            '<input id="fccourseIdQr" value="course-1"/>'
            '<input id="fccpiQr" value="cpi-1"/>'
            '<script>"/qr/produce?uuid=u-1&enc=e-1"</script>'
        )
        self.payload = {"qr_base64": "cG5n", "status_tokens": {"uuid": "u"}}
        self.session = Mock()
        self.session.get.side_effect = lambda url, **kwargs: Mock(
            text=self.tree_html if "studentcourse" in url else self.tokens_html
        )
        self.chaoxing = main.Chaoxing()

    @patch("api.base.produce_face_qr", create=True)
    @patch("api.base.SessionManager.get_session")
    def test_face_qr_uses_blocked_chapter_and_passed_video_job(self, get_session, produce):
        get_session.return_value = self.session
        produce.side_effect = lambda session, tokens: {"qr_base64": "cG5n", "status_tokens": tokens}
        blocked_job = {"jobid": "j5", "objectid": "o5"}

        result = self.chaoxing.get_face_qr(self.course, self.points[5], blocked_job)

        self.assertEqual(result[0], "chapter-5")
        self.assertEqual(result[1]["qr_base64"], "cG5n")
        self.assertIs(result[2], self.session)
        self.assertEqual(self.session.get.call_count, 2)
        tokens = produce.call_args.args[1]
        self.assertEqual(tokens["videoJobId"], "j5")
        self.assertEqual(tokens["chapterVideoObjectId"], "o5")
        self.assertEqual(tokens["chapterIdid"], "5")
        self.assertIs(produce.call_args.args[0], self.session)

    @patch("api.base.produce_face_qr", create=True)
    @patch("api.base.SessionManager.get_session")
    def test_face_qr_matches_page_video_ids_for_fallback(self, get_session, produce):
        get_session.return_value = self.session
        self.tokens_html = self.tokens_html.replace('id="videoJobId" value=""', 'id="videoJobId" value="j2"')
        self.tokens_html = self.tokens_html.replace('id="chapterVideoObjectId" value=""', 'id="chapterVideoObjectId" value="o2"')
        self.chaoxing.get_job_list = Mock(return_value=([
            {"type": "video", "jobid": "j1", "objectid": "o1"},
            {"type": "video", "jobid": "j2", "objectid": "o2"},
        ], {}))
        produce.return_value = self.payload

        result = self.chaoxing.get_face_qr(self.course, self.points[5])

        self.assertEqual(result[:2], ("chapter-5", self.payload))
        self.chaoxing.get_job_list.assert_called_once()
        self.assertEqual(produce.call_args.args[1]["videoJobId"], "j2")
        self.assertEqual(produce.call_args.args[1]["chapterVideoObjectId"], "o2")

    @patch("api.base.SessionManager.get_session")
    def test_face_qr_never_uses_another_chapter_qr(self, get_session):
        get_session.return_value = self.session
        self.session.get.side_effect = lambda url, **kwargs: Mock(
            text=self.tree_html if "studentcourse" in url else '<html>no face</html>'
        )
        result = self.chaoxing.get_face_qr(
            self.course, self.points[0], {"jobid": "j0", "objectid": "o0"}
        )
        self.assertIsNone(result)
        self.assertEqual(self.session.get.call_count, 2)

    @patch("api.base.SessionManager.get_session")
    def test_face_qr_returns_none_without_tree_enc_or_study_tokens(self, get_session):
        get_session.return_value = self.session
        self.session.get.side_effect = lambda url, **kwargs: Mock(text="<html></html>")
        self.assertIsNone(self.chaoxing.get_face_qr(self.course, self.points[0], {"jobid": "j0"}))
        self.assertEqual(self.session.get.call_count, 1)

        self.session.get.side_effect = lambda url, **kwargs: Mock(
            text=self.tree_html if "studentcourse" in url else "<html>missing QR tokens</html>"
        )
        self.session.get.reset_mock()
        self.assertIsNone(self.chaoxing.get_face_qr(self.course, self.points[0], {"jobid": "j0"}))
        self.assertEqual(self.session.get.call_count, 2)


class CliFaceVerificationTests(unittest.TestCase):
    def test_verification_writes_qr_polls_and_cleans_file(self):
        with patch("main.poll_face_status", side_effect=[{"done": False, "failed": False}, {"done": True, "failed": False}]) as poll, patch(
            "main.time.sleep"
        ) as sleep:
            with unittest.mock.patch("main.tempfile.NamedTemporaryFile") as named_file:
                handle = Mock(name="qr.png")
                handle.name = "qr.png"
                named_file.return_value.__enter__.return_value = handle
                named_file.return_value.__exit__.return_value = False
                with patch("main.os.unlink") as unlink, patch("builtins.print") as output:
                    result = main.wait_for_face_verification(
                        {"qr_base64": "cG5n", "status_tokens": {"uuid": "u"}},
                        "章节 1",
                        object(),
                    )

        self.assertEqual(poll.call_count, 2)
        self.assertTrue(result)
        handle.write.assert_called_once_with(b"png")
        self.assertEqual(sleep.call_args_list[0].args, (3,))
        unlink.assert_called_once_with("qr.png")
        self.assertTrue(any("重新启动" in str(call) for call in output.call_args_list))

    def test_missing_qr_file_does_not_turn_success_into_failure(self):
        with patch("main.poll_face_status", return_value={"done": True, "failed": False}), patch(
            "main.tempfile.NamedTemporaryFile"
        ) as named_file, patch("main.os.unlink", side_effect=FileNotFoundError), patch("builtins.print"):
            handle = Mock(name="qr.png")
            handle.name = "qr.png"
            named_file.return_value.__enter__.return_value = handle
            named_file.return_value.__exit__.return_value = False
            result = main.wait_for_face_verification(
                {"qr_base64": "cG5n", "status_tokens": {"uuid": "u"}},
                "章节 1",
                object(),
            )
        self.assertTrue(result)

    def test_verification_stops_and_cleans_file_when_status_fails(self):
        with patch("main.poll_face_status", return_value={"done": False, "failed": True}), patch(
            "main.tempfile.NamedTemporaryFile"
        ) as named_file, patch("main.os.unlink") as unlink:
            handle = Mock(name="qr.png")
            handle.name = "qr.png"
            named_file.return_value.__enter__.return_value = handle
            named_file.return_value.__exit__.return_value = False
            with self.assertRaisesRegex(RuntimeError, "状态查询失败"):
                main.wait_for_face_verification(
                    {"qr_base64": "cG5n", "status_tokens": {"uuid": "u"}},
                    "章节 1",
                    object(),
                )
        unlink.assert_called_once_with("qr.png")

    def test_verification_cleans_file_when_cancelled(self):
        cancelled = unittest.mock.Mock()
        cancelled.is_set.return_value = True
        with patch("main.poll_face_status") as poll, patch("main.tempfile.NamedTemporaryFile") as named_file, patch(
            "main.os.unlink"
        ) as unlink:
            handle = Mock(name="qr.png")
            handle.name = "qr.png"
            named_file.return_value.__enter__.return_value = handle
            named_file.return_value.__exit__.return_value = False
            result = main.wait_for_face_verification(
                {"qr_base64": "cG5n", "status_tokens": {"uuid": "u"}},
                "章节 1",
                object(),
                cancel_event=cancelled,
            )
        self.assertFalse(result)
        poll.assert_not_called()
        unlink.assert_called_once_with("qr.png")

    def test_verification_cleans_file_when_interrupted(self):
        with patch("main.poll_face_status", return_value={"done": False, "failed": False}), patch(
            "main.time.sleep", side_effect=KeyboardInterrupt
        ), patch("main.tempfile.NamedTemporaryFile") as named_file, patch("main.os.unlink") as unlink:
            handle = Mock(name="qr.png")
            handle.name = "qr.png"
            named_file.return_value.__enter__.return_value = handle
            named_file.return_value.__exit__.return_value = False
            with self.assertRaises(KeyboardInterrupt):
                main.wait_for_face_verification(
                    {"qr_base64": "cG5n", "status_tokens": {"uuid": "u"}},
                    "章节 1",
                    object(),
                )
        unlink.assert_called_once_with("qr.png")


if __name__ == "__main__":
    unittest.main()
