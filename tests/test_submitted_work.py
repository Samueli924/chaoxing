import unittest
from unittest.mock import Mock, patch

from api.base import Chaoxing, SessionManager, StudyResult
from api.decode import decode_questions_info


RESULT = """
<span>已完成</span><div>第 1 次作答</div>
<div>本次成绩 <i>100</i> 分</div>
<div class="singleQuesId">我的答案：ABC</div>
"""


class SubmittedWorkTest(unittest.TestCase):
    @patch.object(SessionManager, "get_session")
    def test_skip_before_query_or_post(self, get_session):
        session = get_session.return_value
        session.get.return_value = Mock(status_code=200, text=RESULT)
        tiku = Mock(DISABLE=False)
        result = Chaoxing(tiku=tiku).study_work(
            dict(clazzId="1", courseId="2"), dict(jobid="work-3", enc="x"),
            dict(knowledgeid="4", ktoken="x", cpi="5"),
        )
        self.assertEqual(result, StudyResult.SUCCESS)
        session.get.assert_called_once()
        tiku.query_all.assert_not_called()
        session.post.assert_not_called()

    def test_read_only_variants(self):
        for html in [
            "<form>第2次作答 本次成绩：0.0分</form>",
            "<div>章节测验</div><b>已提交</b><span>待批阅</span>",
            "<div>我的答案：A</div><div>正确答案：B</div>",
        ]:
            with self.subTest(html=html):
                self.assertTrue(decode_questions_info(html).get("submitted_status"))

    def test_do_not_skip_other_pages(self):
        for html in [
            "任务点已完成", "章节测验 未提交", "请重新登录", "<form></form>",
            RESULT + '<form><input type="hidden" name="answerwqbid"></form>',
            RESULT + '<form><input type="radio" name="answer1"></form>',
        ]:
            with self.subTest(html=html):
                self.assertNotIn("submitted_status", decode_questions_info(html))
