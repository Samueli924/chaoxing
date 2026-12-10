import base64
import re
from urllib.parse import quote

import requests

MOOC1 = "https://mooc1.chaoxing.com"

_HIDDEN_IDS = (
    "videoJobId",
    "chapterVideoObjectId",
    "collectionTime",
    "videoRandomCollectTime",
    "mid",
    "chapterIdid",
    "fcclazzIdQr",
    "fccourseIdQr",
    "fccpiQr",
    "faceBlockEnterVideoQr",
)


def parse_tree_enc(tree_html: str) -> str | None:
    match = re.search(r'var\s+enc\s*=\s*["\']([0-9a-f]{32})["\']', tree_html)
    return match.group(1) if match else None


def parse_hidden(html: str, field_id: str) -> str:
    escaped_id = re.escape(field_id)
    for pattern in (
        rf'\bid=["\']{escaped_id}["\'][^>]*\bvalue=["\']([^"\']*)["\']',
        rf'\bvalue=["\']([^"\']*)["\'][^>]*\bid=["\']{escaped_id}["\']',
    ):
        match = re.search(pattern, html)
        if match:
            return match.group(1)
    return ""


def has_face_demand(study_html: str) -> bool:
    return parse_hidden(study_html, "videoCaptureGetQrStatuse") == "1"


def parse_study_tokens(study_html: str) -> dict | None:
    match = re.search(r"/qr/produce\?uuid=([\w-]+)&enc=([\w-]+)", study_html)
    if not match:
        return None
    tokens = {"produceUuid": match.group(1), "produceEnc": match.group(2)}
    tokens.update({field: parse_hidden(study_html, field) for field in _HIDDEN_IDS})
    return tokens


def fill_tokens_from_job(tokens: dict, job: dict, chapter_id: str) -> dict:
    result = dict(tokens)
    result["videoJobId"] = str(job.get("jobid", ""))
    result["chapterVideoObjectId"] = str(job.get("objectid", ""))
    result["collectionTime"] = result.get("collectionTime") or "0"
    result["videoRandomCollectTime"] = result.get("videoRandomCollectTime") or "0"
    result["mid"] = str(job.get("mid") or result.get("mid", ""))
    result["chapterIdid"] = str(chapter_id)
    return result


def produce_face_qr(session, tokens: dict) -> dict:
    response = session.get(
        f"{MOOC1}/mooc-ans/qr/produce",
        params={
            "uuid": tokens["produceUuid"],
            "enc": tokens["produceEnc"],
            "clazzid": tokens["fcclazzIdQr"],
            "videojobid": tokens["videoJobId"],
            "chaptervideoobjectid": tokens["chapterVideoObjectId"],
            "videoCollectTime": tokens.get("collectionTime") or "0",
        },
    )
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError("二维码生成响应不是有效 JSON") from exc
    if not isinstance(data, dict) or not data.get("url"):
        raise RuntimeError("二维码生成响应缺少 URL")
    if not data.get("qrcContentEnc") or not data.get("newUuid") or not data.get("newEnc"):
        raise RuntimeError("二维码生成响应缺少状态凭据")

    qr_url = (
        f"{MOOC1}/mooc-ans/phone/course/qrc?content={quote(data['url'], safe='%:/?')}"
        f"&enc={quote(data['qrcContentEnc'], safe='')}"
    )
    image_response = session.get(qr_url)
    try:
        image_response.raise_for_status()
    except requests.RequestException as exc:
        raise RuntimeError("二维码图片请求失败") from exc
    image = image_response.content
    if not image.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("二维码图片响应不是有效 PNG")
    return {
        "qr_base64": base64.b64encode(image).decode("ascii"),
        "status_tokens": {
            "uuid": data.get("newUuid", ""),
            "enc": data.get("newEnc", ""),
            "clazzid": tokens["fcclazzIdQr"],
            "courseid": tokens["fccourseIdQr"],
            "cpi": tokens["fccpiQr"],
            "mid": tokens["mid"],
            "chapterId": tokens["chapterIdid"],
            "videoObjectId": tokens["chapterVideoObjectId"],
            "collectionTime": tokens.get("collectionTime") or "0",
            "videoRandomCollectTime": tokens.get("videoRandomCollectTime") or "0",
        },
    }


def poll_face_status(session, status_tokens: dict) -> dict:
    response = session.get(
        f"{MOOC1}/mooc-ans/qr/getqrstatus",
        params={
            "uuid": status_tokens.get("uuid", ""),
            "enc": status_tokens.get("enc", ""),
            "clazzid": status_tokens.get("clazzid", ""),
            "courseid": status_tokens.get("courseid", ""),
            "cpi": status_tokens.get("cpi", ""),
            "collectionTime": status_tokens.get("collectionTime", ""),
            "mid": status_tokens.get("mid", ""),
            "videoObjectId": status_tokens.get("videoObjectId", ""),
            "videoRandomCollectTime": status_tokens.get("videoRandomCollectTime", ""),
            "chapterId": status_tokens.get("chapterId", ""),
        },
    )
    if response.status_code == 202:
        return {"done": True, "failed": False, "status": 202, "code": None}
    if response.status_code != 200:
        return {"done": False, "failed": True, "status": response.status_code, "code": None}
    try:
        data = response.json()
    except ValueError:
        return {"done": False, "failed": True, "status": response.status_code, "code": None}
    status = data.get("status") if isinstance(data, dict) else None
    code = data.get("code") if isinstance(data, dict) else None
    if status == 0:
        return {"done": False, "failed": False, "status": status, "code": code}
    if status == 1:
        return {"done": True, "failed": False, "status": status, "code": code}
    return {"done": False, "failed": True, "status": status, "code": code}
