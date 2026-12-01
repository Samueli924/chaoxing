import argparse
import configparser
import enum
import os
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from typing import Any
from tqdm import tqdm
from api.answer import Tiku
from api.base import Chaoxing, Account, StudyResult
from api.exceptions import LoginError, InputFormatError
from api.logger import logger
from api.notification import Notification
from api.live import Live
from api.live_process import LiveProcessor
from api.process import increase_learning_count_for_course

import queue
try:
    from queue import PriorityQueue, ShutDown
except ImportError:
    from queue import PriorityQueue


    class ShutDown(Exception):
        pass


class ChapterResult(enum.Enum):
    SUCCESS = 0,
    ERROR = 1,
    NOT_OPEN = 2,
    PENDING = 3


def log_error(func):
    def wrapper(*args, **kwargs):
        try:
            func(*args, **kwargs)
        except BaseException as e:
            logger.error(f"Error in thread {threading.current_thread().name}: {e}")
            traceback.print_exception(type(e), e, e.__traceback__)
            raise

    return wrapper


def str_to_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def parse_args(args=None):
    """解析命令行参数"""
    raw_args = sys.argv[1:] if args is None else list(args)
    import re
    normalized_args = []
    for a in raw_args:
        if isinstance(a, str) and a.startswith(("—", "–", "－")):
            normalized_args.append(re.sub(r"^[—–－]+-?", "--", a))
        else:
            normalized_args.append(a)

    parser = argparse.ArgumentParser(
        description="Samueli924/chaoxing",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    parser.add_argument("--use-cookies", action="store_true", help="使用cookies登录")

    parser.add_argument(
        "--webui", action="store_true", help="启动本地 Web 控制台服务"
    )
    parser.add_argument(
        "--host", type=str, default=os.environ.get("HOST", "127.0.0.1"),
        help="Web 控制台服务监听地址 (默认 127.0.0.1)"
    )
    parser.add_argument(
        "--port", type=int, default=5000, help="Web 控制台服务端口 (默认 5000)"
    )

    parser.add_argument(
        "-c", "--config", type=str, default=None, help="使用配置文件运行程序"
    )
    parser.add_argument("-u", "--username", type=str, default=None, help="手机号账号")
    parser.add_argument("-p", "--password", type=str, default=None, help="登录密码")
    parser.add_argument(
        "-l", "--list", type=str, default=None, help="要学习的课程ID列表, 以 , 分隔"
    )
    parser.add_argument(
        "-s", "--speed", type=float, default=1.0, help="视频播放倍速 (默认1, 最大2)"
    )
    parser.add_argument(
        "-j", "--jobs", type=int, default=4, help="同时进行的章节数 (默认4, 如果一个章节有多个任务点，不会限制同时处理任务点的数量)"
    )

    parser.add_argument(
        "-v",
        "--verbose",
        "--debug",
        action="store_true",
        help="启用调试模式, 输出DEBUG级别日志",
    )
    parser.add_argument(
        "-a", "--notopen-action", type=str, default="retry",
        choices=["retry", "ask", "continue"],
        help="遇到关闭任务点时的行为: retry-重试, ask-询问, continue-继续"
    )

    parser.add_argument("--auto-sign", action="store_true", help="自动签到")
    parser.add_argument(
        "--retry-interval", type=float, default=1.0, help="重试等待时间, 单位秒 (默认1.0)"
    )

    parser.add_argument(
        "-lc",
        "--add-learning-count",
        action="store_true",
        help="开启章节学习次数增加模式",
    )
    parser.add_argument(
        "-tc",
        "--target-count",
        type=int,
        default=100,
        help="章节学习次数目标总次数 (默认100)",
    )

    # 在解析之前捕获 -h 的行为
    if len(normalized_args) == 1 and normalized_args[0] in {"-h", "--help"}:
        parser.print_help()
        sys.exit(0)

    return parser.parse_args(normalized_args)


def load_config_from_file(config_path):
    """从配置文件加载设置"""
    config = configparser.ConfigParser()
    config.read(config_path, encoding="utf8")

    common_config: dict[str, Any] = {}
    tiku_config: dict[str, Any] = {}
    notification_config: dict[str, Any] = {}

    # 检查并读取common节
    if config.has_section("common"):
        common_config = dict(config.items("common"))
        # 处理course_list，将字符串转换为列表
        if "course_list" in common_config and common_config["course_list"]:
            common_config["course_list"] = [item.strip() for item in common_config["course_list"].split(",") if
                                            item.strip()]
        # 处理speed，将字符串转换为浮点数
        if "speed" in common_config:
            common_config["speed"] = float(common_config["speed"])
        if "jobs" in common_config:
            common_config["jobs"] = int(common_config["jobs"])
        # 处理notopen_action，设置默认值为retry
        if "notopen_action" not in common_config:
            common_config["notopen_action"] = "retry"
        if "retry_interval" in common_config:
            common_config["retry_interval"] = float(common_config["retry_interval"])
        else:
            common_config["retry_interval"] = 1.0
        if "work_max_retries" in common_config:
            try:
                common_config["work_max_retries"] = int(common_config["work_max_retries"])
            except ValueError:
                common_config["work_max_retries"] = 3
        else:
            common_config["work_max_retries"] = 3
        if "work_redo_enabled" in common_config:
            common_config["work_redo_enabled"] = str_to_bool(common_config["work_redo_enabled"])
        if "use_cookies" in common_config:
            common_config["use_cookies"] = str_to_bool(common_config["use_cookies"])
        if "add_learning_count" in common_config:
            common_config["add_learning_count"] = str_to_bool(common_config["add_learning_count"])
        if "target_count" in common_config:
            common_config["target_count"] = int(common_config["target_count"])
        if "daily_watch_limit_minutes" in common_config:
            try:
                common_config["daily_watch_limit_minutes"] = int(common_config["daily_watch_limit_minutes"])
            except ValueError:
                common_config["daily_watch_limit_minutes"] = 0
        if "topic_auto_reply" in common_config:
            common_config["topic_auto_reply"] = str_to_bool(common_config["topic_auto_reply"])
        if "username" in common_config and common_config["username"] is not None:
            common_config["username"] = common_config["username"].strip()
        if "password" in common_config and common_config["password"] is not None:
            common_config["password"] = common_config["password"].strip()

    # 检查并读取tiku节
    if config.has_section("tiku"):
        tiku_config = dict(config.items("tiku"))
        # 处理数值类型转换
        for key in ["delay", "cover_rate"]:
            if key in tiku_config:
                tiku_config[key] = float(tiku_config[key])

    # 检查并读取notification节
    if config.has_section("notification"):
        notification_config = dict(config.items("notification"))

    return common_config, tiku_config, notification_config


def build_config_from_args(args):
    """从命令行参数构建配置"""
    common_config = {
        "use_cookies": args.use_cookies,
        "username": args.username,
        "password": args.password,
        "course_list": [item.strip() for item in args.list.split(",") if item.strip()] if args.list else None,
        "speed": args.speed or 1.0,
        "jobs": args.jobs,
        "notopen_action": args.notopen_action or "retry",
        "retry_interval": args.retry_interval or 1.0,
        "add_learning_count": args.add_learning_count,
        "target_count": args.target_count,
    }
    return common_config, {}, {}


def init_config(args=None):
    """初始化配置"""
    if args is None:
        args = parse_args()

    if args.config:
        common_config, tiku_config, notification_config = load_config_from_file(args.config)
    else:
        common_config, tiku_config, notification_config = build_config_from_args(args)
    return common_config, tiku_config, notification_config, args.config


def init_chaoxing(common_config, tiku_config, config_path=None):
    """初始化超星实例"""
    username = common_config.get("username", "")
    password = common_config.get("password", "")
    use_cookies = common_config.get("use_cookies", False)

    # 如果没有提供用户名密码，从命令行获取
    if (not username or not password) and not use_cookies:
        username = input("请输入你的手机号, 按回车确认\n手机号:")
        password = input("请输入你的密码, 按回车确认\n密码:")

    account = Account(username, password)

    # 设置题库
    tiku = Tiku.get_tiku_from_config(tiku_config, config_path=config_path)  # 载入题库
    tiku.init_tiku()  # 初始化题库

    # 获取查询延迟设置

    # 检查大模型连接（如果使用的是大模型题库）
    # 根据配置文件中的 provider 判断是否为大模型题库
    provider = tiku_config.get('provider', '')
    provider_list = [name.strip() for name in provider.split(',') if name.strip()]
    if any(name in ['AI', 'SiliconFlow'] for name in provider_list):
        check_connection = str_to_bool(tiku_config.get('check_llm_connection', True))
        if check_connection:
            logger.info(f'正在验证大模型配置 (provider={provider})...')
            if not tiku.check_llm_connection():
                logger.error('大模型连接检查失败')
                from api.task_runner import TaskStateHub
                if TaskStateHub().is_web_mode():
                    raise RuntimeError(f"大模型连接检查失败 (provider={provider})，请检查相关 Endpoint、API Key 及 Model 配置")
                choice = input('大模型连接检查失败，无法准确答题，是否继续运行？(Y/n): ').strip().lower()
                if choice not in ('', 'y', 'yes'):
                    raise RuntimeError('用户取消运行')
                logger.info('用户选择继续运行...')

    query_delay = float(tiku_config.get("delay", 0))
    work_max_retries = int(common_config.get("work_max_retries", 3))
    work_redo_enabled = str_to_bool(common_config.get("work_redo_enabled", False))
    daily_watch_limit_minutes = int(common_config.get("daily_watch_limit_minutes", 0) or 0)
    topic_auto_reply = str_to_bool(common_config.get("topic_auto_reply", True))
    topic_reply_content = str(common_config.get("topic_reply_content") or "").strip()

    # 实例化超星API
    chaoxing = Chaoxing(
        account=account,
        tiku=tiku,
        query_delay=query_delay,
        work_max_retries=work_max_retries,
        work_redo_enabled=work_redo_enabled,
        cookies=common_config.get("cookies"),
        daily_watch_limit_minutes=daily_watch_limit_minutes,
        topic_auto_reply=topic_auto_reply,
        topic_reply_content=topic_reply_content,
        username=username,
        config_path=config_path,
    )

    return chaoxing


def process_job(chaoxing: Chaoxing, course: dict, job: dict, job_info: dict, speed: float) -> StudyResult:
    """处理单个任务点"""
    # 视频任务
    if job["type"] == "video":
        logger.trace(f"识别到视频任务, 任务章节: {course['title']} 任务ID: {job['jobid']}")
        # 超星的接口没有返回当前任务是否为Audio音频任务
        video_result = chaoxing.study_video(
            course, job, job_info, _speed=speed, _type="Video"
        )
        if video_result.is_failure():
            from api.task_runner import TaskStateHub
            if TaskStateHub().is_web_mode() and not TaskStateHub().is_task_running():
                return video_result
            logger.warning("当前任务非视频任务, 正在尝试音频任务解码")
            video_result = chaoxing.study_video(
                course, job, job_info, _speed=speed, _type="Audio")
        if video_result.is_failure():
            logger.warning(
                f"出现异常任务 -> 任务章节: {course['title']} 任务ID: {job['jobid']}, 已跳过"
            )
        return video_result
    # 文档任务
    elif job["type"] == "document":
        logger.trace(f"识别到文档任务, 任务章节: {course['title']} 任务ID: {job['jobid']}")
        return chaoxing.study_document(course, job)
    # 测验任务
    elif job["type"] == "workid":
        logger.trace(f"识别到章节检测任务, 任务章节: {course['title']}")
        return chaoxing.study_work(course, job, job_info)
    # 阅读任务
    elif job["type"] == "read":
        logger.trace(f"识别到阅读任务, 任务章节: {course['title']}")
        return chaoxing.study_read(course, job, job_info)
    # 直播任务
    elif job["type"] == "live":
        logger.trace(f"识别到直播任务, 任务章节: {course['title']} 任务ID: {job['jobid']}")
        try:
            # 准备直播所需参数
            defaults = {
                "userid": chaoxing.get_uid(),
                "clazzId": course.get("clazzId"),
                "knowledgeid": job_info.get("knowledgeid")
            }

            live = Live(
                attachment=job,
                defaults=defaults,
                course_id=course.get("courseId"),
                session=chaoxing.get_session(),
            )
            ok = LiveProcessor.run_live(live, speed, course_title=course.get("title", ""))
            return StudyResult.SUCCESS if ok else StudyResult.ERROR
        except Exception as e:
            logger.error(f"处理直播任务时出错: {str(e)}")
            return StudyResult.ERROR
    elif job["type"] == "topic":
        logger.trace(f"识别到话题讨论任务, 任务章节: {course['title']} 话题: {job['title']}")
        return chaoxing.study_topic(course, job, job_info)
    elif job["type"] == "vote":
        logger.trace(f"识别到随堂问答/投票任务, 任务章节: {course['title']} 问答: {job['title']}")
        return chaoxing.study_vote(course, job, job_info)

    logger.error(f"未知任务类型: {job['type']}")
    return StudyResult.ERROR


@dataclass
class ChapterTask:
    index: int
    point: dict[str, Any]
    course: dict[str, Any]
    result: ChapterResult = ChapterResult.PENDING
    tries: int = 0

    def __lt__(self, other):
        """比较两个任务的索引大小，用于优先级队列排序."""
        if not isinstance(other, ChapterTask):
            return NotImplemented
        return self.index < other.index


class JobProcessor:
    def __init__(self, chaoxing: Chaoxing, tasks: list[ChapterTask], config: dict[str, Any]):
        """初始化任务处理器."""
        if "jobs" not in config or not config["jobs"]:
            config["jobs"] = 4

        self.chaoxing = chaoxing
        self.speed = config["speed"]
        self.max_tries = 5
        self.tasks = tasks
        self.failed_tasks: list[ChapterTask] = []
        self.task_queue: PriorityQueue[ChapterTask] = PriorityQueue()
        self.retry_queue: PriorityQueue[ChapterTask] = PriorityQueue()
        self.wait_queue: PriorityQueue[ChapterTask] = PriorityQueue()
        self.threads: list[threading.Thread] = []
        self.worker_num = config["jobs"]
        self.config = config
        self.retry_interval = config.get("retry_interval", 1.0)

    def run(self):
        for task in self.tasks:
            self.task_queue.put(task)

        for i in range(self.worker_num):
            thread = threading.Thread(target=self.worker_thread, name=f"Worker-{i+1}", daemon=True)
            self.threads.append(thread)
            thread.start()

        threading.Thread(target=self.retry_thread, daemon=True).start()

        self.task_queue.join()
        time.sleep(0.5)
        self.shutdown_queues(immediate=False)

    def shutdown_queues(self, immediate: bool = False) -> None:
        if immediate:
            while True:
                try:
                    self.retry_queue.get_nowait()
                    self.task_queue.task_done()
                except (ShutDown, queue.Empty):
                    break
        if hasattr(self.task_queue, "shutdown"):
            self.task_queue.shutdown(immediate=immediate)
        elif immediate:
            while True:
                try:
                    self.task_queue.get_nowait()
                    self.task_queue.task_done()
                except queue.Empty:
                    break
        if hasattr(self.retry_queue, "shutdown"):
            self.retry_queue.shutdown(immediate=True)

    @log_error
    def worker_thread(self):
        while True:
            from api.task_runner import TaskStateHub
            if TaskStateHub().is_web_mode() and not TaskStateHub().is_task_running():
                return
            try:
                task = self.task_queue.get(timeout=1.0)
            except ShutDown:
                return
            except queue.Empty:
                if TaskStateHub().is_web_mode() and not TaskStateHub().is_task_running():
                    return
                continue

            try:
                task.result = process_chapter(self.chaoxing, task.course, task.point, self.speed)
            except Exception as e:
                logger.error(f"章节处理异常 {task.course.get('title')} - {task.point.get('title')}: {e}")
                task.result = ChapterResult.ERROR

            if TaskStateHub().is_web_mode() and not TaskStateHub().is_task_running():
                self.task_queue.task_done()
                return

            match task.result:
                case ChapterResult.SUCCESS:
                    logger.debug("Task success: {} - {}", task.course["title"], task.point["title"])
                    from api.task_runner import TaskStateHub
                    TaskStateHub().increment_completed_jobs()
                    self.task_queue.task_done()
                    logger.debug(f"unfinished task: {self.task_queue.unfinished_tasks}")

                case ChapterResult.NOT_OPEN:
                    if self.config["notopen_action"] == "continue":
                        logger.warning("章节未开启: {} - {}, 正在跳过", task.course["title"], task.point["title"])
                        self.task_queue.task_done()
                        continue

                    task.tries += 1
                    if task.tries >= self.max_tries:
                        logger.error(
                            "章节未开启: {} - {} 可能由于上一章节的章节检测未完成, 也可能由于该章节因为时效已关闭，"
                            "请手动检查完成并提交再重试。或者在配置中配置(自动跳过关闭章节/开启题库并启用提交)"
                            , task.course["title"], task.point["title"])
                        self.task_queue.task_done()
                        continue

                    # self.wait_queue.put(task)
                    self.retry_queue.put(task)

                case ChapterResult.ERROR:
                    task.tries += 1
                    logger.warning("重试任务 {} - {} ({}/{} 次尝试)", task.course["title"], task.point["title"],
                                   task.tries,
                                   self.max_tries)
                    if task.tries >= self.max_tries:
                        logger.error("任务重试次数达到上限: {} - {}", task.course["title"], task.point["title"])
                        self.failed_tasks.append(task)
                        self.task_queue.task_done()
                        continue
                    self.retry_queue.put(task)

                case _:
                    logger.error("任务 {} 的状态无效 {}", task.result, task.point["title"])
                    self.failed_tasks.append(task)
                    self.task_queue.task_done()

    @log_error
    def retry_thread(self):
        try:
            while True:
                from api.task_runner import TaskStateHub
                if TaskStateHub().is_web_mode() and not TaskStateHub().is_task_running():
                    return
                try:
                    task = self.retry_queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                try:
                    waited = 0.0
                    while waited < self.retry_interval:
                        if getattr(self.task_queue, "is_shutdown", False) or (
                            TaskStateHub().is_web_mode() and not TaskStateHub().is_task_running()
                        ):
                            break
                        step = min(0.1, self.retry_interval - waited)
                        time.sleep(step)
                        waited += step
                    if TaskStateHub().is_web_mode() and not TaskStateHub().is_task_running():
                        continue
                    self.task_queue.put(task)
                except ShutDown:
                    continue
                finally:
                    self.task_queue.task_done()
        except ShutDown:
            pass


def process_chapter(chaoxing: Chaoxing, course: dict[str, Any], point: dict[str, Any], speed: float) -> ChapterResult:
    """处理单个章节"""
    logger.info(f'当前章节: {point["title"]}')

    # 随机等待，避免请求过快
    chaoxing.rate_limiter.limit_rate(random_time=True, random_min=0, random_max=0.2)

    # 获取当前章节的所有任务点
    # 注意: 不依赖章节列表的 has_finished 标记(它只表示"访问过"，不代表作业已提交)。
    # decode_course_card 会过滤掉 isPassed 的任务，因此 jobs 为空才是"真正完成"的可靠信号。
    job_info = None
    jobs, job_info = chaoxing.get_job_list(course, point)

    # 发现未开放章节, 根据配置处理
    if job_info.get("notOpen", False):
        return ChapterResult.NOT_OPEN

    if point.get("has_finished") and not jobs:
        logger.info(f'章节：{point["title"]} 已完成所有任务点')
        return ChapterResult.SUCCESS

    # 已经默认处理空任务，此处不需要判断
    if not jobs:
        pass

    job_results: list[StudyResult] = []
    from api.task_runner import TaskStateHub
    hub = TaskStateHub()
    for job in jobs:
        if hub.is_web_mode() and not hub.is_task_running():
            return ChapterResult.ERROR
        result = process_job(chaoxing, course, job, job_info, speed)
        job_results.append(result)

    for result in job_results:
        if result.is_failure():
            return ChapterResult.ERROR

    return ChapterResult.SUCCESS


def is_course_finished(course: dict[str, Any], point_list: dict[str, Any] | None = None) -> bool:
    """判定课程完成度是否已达 100%."""
    if point_list is None:
        course_prog = course.get("progress")
        return course_prog is not None and float(course_prog) >= 100
    if point_list.get("hasLocked"):
        return False
    if point_list.get("is_finished"):
        return True
    prog = point_list.get("progress")
    if prog is not None:
        return float(prog) >= 100
    points = point_list.get("points")
    return bool(points) and all(p.get("has_finished", False) for p in points)


def process_course(chaoxing: Chaoxing, course: dict[str, Any], config: dict):
    """处理单个课程"""
    if is_course_finished(course):
        logger.info(f"课程 {course['title']} 完成度为 100%，直接跳过")
        return

    # 获取当前课程的所有章节
    point_list = chaoxing.get_course_point(
        course["courseId"], course["clazzId"], course["cpi"]
    )
    if is_course_finished(course, point_list):
        logger.info(f"课程 {course['title']} 完成度为 100%，直接跳过")
        return

    logger.info(f"开始学习课程: {course['title']}")

    # 为了支持课程任务回滚, 采用下标方式遍历任务点

    _old_format_sizeof = tqdm.format_sizeof
    tqdm.format_sizeof = format_time

    tasks = []

    for i, point in enumerate(point_list["points"]):
        task = ChapterTask(point=point, index=i, course=course)
        tasks.append(task)
    if tasks:
        p = JobProcessor(chaoxing, tasks, config)
        p.run()

    tqdm.format_sizeof = _old_format_sizeof


def filter_courses(all_course, course_list):
    """过滤要学习的课程"""
    if not course_list:
        from api.task_runner import TaskStateHub
        if TaskStateHub().is_web_mode():
            ongoing = [c for c in all_course if not c.get("is_ended")]
            return ongoing if ongoing else list(all_course)

        # 手动输入要学习的课程ID列表
        print("*" * 10 + "课程列表" + "*" * 10)
        for course in all_course:
            print(f"ID: {course['courseId']} 班级ID: {course['clazzId']} 课程名: {course['title']}")
        print("*" * 28)
        print("提示: 同一 courseId 下若存在多个班级, 将分别完成。")
        try:
            raw_input = input(
                "请输入想要学习的课程列表,以逗号分隔,例: 2151141,189191,198198\n"
            )
            course_list = [item.strip() for item in raw_input.split(",") if item.strip()]
        except Exception as e:
            raise InputFormatError("输入格式错误") from e

    # 筛选需要学习的课程
    course_task = []
    seen_keys = set()
    for course in all_course:
        key = (course["courseId"], course["clazzId"])
        if course["courseId"] in course_list and key not in seen_keys:
            course_task.append(course)
            seen_keys.add(key)

    # 如果没有指定课程，则学习所有课程
    if not course_task:
        for course in all_course:
            key = (course["courseId"], course["clazzId"])
            if key not in seen_keys:
                course_task.append(course)
                seen_keys.add(key)

    return course_task


def format_time(num, suffix='', divisor=''):
    total_time = round(num)
    sec = total_time % 60
    mins = (total_time % 3600) // 60
    hrs = total_time // 3600

    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{sec:02d}"

    return f"{mins:02d}:{sec:02d}"


_current_study_thread = None
_current_study_processor = None
_current_cancel_event = None
_is_task_running = False
_task_run_lock = threading.Lock()


def start_study_task(common_config: dict[str, Any], tiku_config: dict[str, Any], notification_config: dict[str, Any], config_path: str | None = None) -> bool:
    global _current_study_thread, _is_task_running, _current_cancel_event
    with _task_run_lock:
        if _is_task_running:
            return False
        _is_task_running = True
        _current_cancel_event = threading.Event()
        cancel_evt = _current_cancel_event
    from api.task_runner import TaskStateHub
    TaskStateHub().set_task_running(True)

    def runner():
        global _is_task_running, _current_study_processor
        notification = None
        try:
            from api.task_runner import TaskStateHub
            hub = TaskStateHub()
            if cancel_evt.is_set():
                return
            common_config["speed"] = min(2.0, max(1.0, float(common_config.get("speed", hub.get_global_speed() or 1.0))))
            common_config["notopen_action"] = common_config.get("notopen_action", "retry")
            add_learning_count = str_to_bool(common_config.get("add_learning_count", False))
            target_count = int(common_config.get("target_count", 100) or 100)

            notification = Notification()
            notification.config_set(notification_config or {})
            notification = notification.get_notification_from_config()
            notification.init_notification()

            chaoxing = init_chaoxing(common_config, tiku_config, config_path=config_path)
            _login_state = chaoxing.login(login_with_cookies=common_config.get("use_cookies", False))
            if not _login_state.get("status"):
                raise LoginError(str(_login_state.get("msg", "登录校验失败")))

            if cancel_evt.is_set():
                logger.warning("任务在登录校验后被用户终止")
                return

            all_course = chaoxing.get_course_list()
            course_task = filter_courses(all_course, common_config.get("course_list"))
            logger.info(f"课程列表过滤完毕，当前任务课程数量: {len(course_task)}")

            tasks = []
            page_total = 0
            page_finished = 0
            local_total = 0
            local_finished = 0
            for course in course_task:
                if cancel_evt.is_set():
                    logger.warning("任务在读取课程章节阶段被用户终止")
                    return
                if is_course_finished(course):
                    logger.info(f"课程 {course['title']} 完成度为 100%，直接跳过")
                    continue
                logger.info(f"正在读取课程章节: {course['title']}")
                point_list = chaoxing.get_course_point(
                    course["courseId"], course["clazzId"], course["cpi"]
                )
                if is_course_finished(course, point_list):
                    logger.info(f"课程 {course['title']} 完成度为 100%，直接跳过")
                    continue
                for i, point in enumerate(point_list["points"]):
                    local_total += 1
                    if point.get("has_finished"):
                        local_finished += 1
                        continue
                    tasks.append(ChapterTask(point=point, index=i, course=course))
                page_total += point_list.get("page_total", 0)
                page_finished += point_list.get("page_finished", 0)

            if cancel_evt.is_set():
                logger.warning("任务在执行前被用户终止")
                return

            # 分母与起始已完成数取课程页统计值，与课程列表完成度同源；缺统计时回退本地章节口径
            if page_total:
                hub.set_total_jobs(page_total, completed_base=page_finished)
            else:
                hub.set_total_jobs(local_total, completed_base=local_finished)

            if tasks:
                p = JobProcessor(chaoxing, tasks, common_config)
                if not cancel_evt.is_set():
                    _current_study_processor = p
                    p.run()

            if cancel_evt.is_set():
                logger.warning("课程学习任务已由用户终止")
                return

            try:
                from api.web_server import _course_progress_cache
                _course_progress_cache.clear()
            except Exception:
                pass

            logger.info("所有课程学习任务已完成")
            notification.send("chaoxing : 所有课程学习任务已完成")

            if add_learning_count and not cancel_evt.is_set():
                logger.info("刷课完成，开始增加章节学习次数...")
                common_config["target_count"] = target_count
                for course in course_task:
                    if cancel_evt.is_set():
                        break
                    increase_learning_count_for_course(chaoxing, course, common_config)
                if not cancel_evt.is_set():
                    logger.info("所有课程章节学习次数增加完成")
                    notification.send("chaoxing : 所有课程章节学习次数增加完成")
        except Exception as e:
            logger.error(f"自动化刷课执行异常: {e}")
            if notification:
                try:
                    notification.send(f"chaoxing : 出现错误 {type(e).__name__}: {e}")
                except Exception:
                    pass
        finally:
            is_active_runner = False
            with _task_run_lock:
                if _current_study_thread is threading.current_thread():
                    _is_task_running = False
                    _current_study_processor = None
                    is_active_runner = True
            if is_active_runner:
                from api.task_runner import TaskStateHub
                TaskStateHub().clear_workers()
                TaskStateHub().set_task_running(False)

    _current_study_thread = threading.Thread(target=runner, daemon=True)
    _current_study_thread.start()
    return True


def stop_study_task() -> bool:
    global _is_task_running, _current_study_processor
    with _task_run_lock:
        if not _is_task_running:
            return False
        _is_task_running = False
        if _current_cancel_event:
            _current_cancel_event.set()
        if _current_study_processor:
            try:
                _current_study_processor.shutdown_queues(immediate=True)
            except Exception:
                pass
        _current_study_processor = None
        from api.task_runner import TaskStateHub
        TaskStateHub().clear_workers()
        TaskStateHub().set_task_running(False, stopped=True)
        return True


def main():
    """主程序入口"""
    try:
        args = parse_args()
        if args.webui:
            from api.logger import setup_webui_logging
            setup_webui_logging()

            from api.web_server import create_app
            host = args.host
            port = args.port
            app_cfg = {}
            if args.config:
                app_cfg["DEFAULT_CONFIG_PATH"] = os.path.abspath(args.config)
            app = create_app(test_config=app_cfg or None)
            print(f"Web 控制台已在后台运行，请通过浏览器访问: http://{host}:{port}")
            app.run(host=host, port=port, debug=False)
            return

        # 初始化配置
        common_config, tiku_config, notification_config, config_path = init_config(args=args)

        # 强制播放按照配置文件调节
        common_config["speed"] = min(2.0, max(1.0, common_config.get("speed", 1.0)))
        common_config["notopen_action"] = common_config.get("notopen_action", "retry")
        
        # 初始化增加章节学习次数配置
        add_learning_count = str_to_bool(common_config.get("add_learning_count", False))
        target_count = int(common_config.get("target_count", 100))
        
        # 初始化超星实例
        chaoxing = init_chaoxing(common_config, tiku_config, config_path=config_path)

        # 设置外部通知
        notification = Notification()
        notification.config_set(notification_config)
        notification = notification.get_notification_from_config()
        notification.init_notification()

        # 检查当前登录状态
        _login_state = chaoxing.login(login_with_cookies=common_config.get("use_cookies", False))
        if not _login_state["status"]:
            raise LoginError(_login_state["msg"])

        # 获取所有的课程列表
        all_course = chaoxing.get_course_list()

        # 过滤要学习的课程
        course_task = filter_courses(all_course, common_config.get("course_list"))

        # 开始学习
        logger.info(f"课程列表过滤完毕, 当前课程任务数量: {len(course_task)}")

        _old_format_sizeof = tqdm.format_sizeof
        tqdm.format_sizeof = format_time

        tasks = []
        for course in course_task:
            if is_course_finished(course):
                logger.info(f"课程 {course['title']} 完成度为 100%，直接跳过")
                continue
            logger.info(f"正在读取课程章节: {course['title']}")
            point_list = chaoxing.get_course_point(
                course["courseId"], course["clazzId"], course["cpi"]
            )
            if is_course_finished(course, point_list):
                logger.info(f"课程 {course['title']} 完成度为 100%，直接跳过")
                continue
            for i, point in enumerate(point_list["points"]):
                task = ChapterTask(point=point, index=i, course=course)
                tasks.append(task)

        # 全局并发执行所有课程的任务点
        if tasks:
            p = JobProcessor(chaoxing, tasks, common_config)
            p.run()

        tqdm.format_sizeof = _old_format_sizeof

        logger.info("所有课程学习任务已完成")
        notification.send("chaoxing : 所有课程学习任务已完成")

        # 刷课完成后，如果开启了增加章节学习次数，则执行
        if add_learning_count:
            logger.info("刷课完成，开始增加章节学习次数...")
            common_config["target_count"] = target_count
            for course in course_task:
                increase_learning_count_for_course(chaoxing, course, common_config)
            logger.info("所有课程章节学习次数增加完成")
            notification.send("chaoxing : 所有课程章节学习次数增加完成")
        
    except SystemExit as e:
        if e.code != 0:
            logger.error(f"错误: 程序异常退出, 返回码: {e.code}")
        sys.exit(e.code)
    except KeyboardInterrupt as e:
        logger.error(f"错误: 程序被用户手动中断, {e}")
    except BaseException as e:
        logger.error(f"错误: {type(e).__name__}: {e}")
        logger.error(traceback.format_exc())
        try:
            notification.send(f"chaoxing : 出现错误 {type(e).__name__}: {e}\n{traceback.format_exc()}")
        except Exception:
            pass  # 如果通知发送失败，忽略异常
        raise e


if __name__ == "__main__":
    main()
