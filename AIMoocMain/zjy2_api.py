"""Read-only client for the zjy2 school-course API."""

import ctypes
import ctypes.wintypes
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from base.api_client import BaseAPIClient
from base.pagination import collect_rows


ZJY2_BASE_URL = "https://zjy2.icve.com.cn/prod-api"
COOKIE_CREDENTIAL_NAME = "zjy2-cookie.dpapi"


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _dpapi_transform(data: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise OSError("校内 Cookie 的本机保存目前仅支持 Windows")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    source_buffer = ctypes.create_string_buffer(data)
    source = _DataBlob(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_byte)))
    target = _DataBlob()
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    function.restype = ctypes.wintypes.BOOL
    if protect:
        ok = function(ctypes.byref(source), "MOOC Work Answer zjy2 Cookie", None, None, None, 0x1, ctypes.byref(target))
    else:
        ok = function(ctypes.byref(source), None, None, None, None, 0x1, ctypes.byref(target))
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)


def _cookie_credential_path() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise OSError("无法定位当前用户的 LocalAppData")
    return Path(local_app_data) / "mooc-work-answer" / COOKIE_CREDENTIAL_NAME


def save_zjy2_cookie(cookie: str) -> None:
    path = _cookie_credential_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_dpapi_transform(cookie.encode("utf-8"), protect=True))


def load_zjy2_cookie() -> Optional[str]:
    path = _cookie_credential_path()
    if not path.exists():
        return None
    return _dpapi_transform(path.read_bytes(), protect=False).decode("utf-8")


def delete_zjy2_cookie() -> None:
    _cookie_credential_path().unlink(missing_ok=True)


class Zjy2Api(BaseAPIClient):
    """Uses the shared MOOC/AI browser cookie for zjy2 requests."""

    def __init__(self, cookie: str):
        super().__init__(ZJY2_BASE_URL)
        if not isinstance(cookie, str) or not cookie.strip():
            raise ValueError("MOOC/AI 优课 Cookie 不能为空")
        cookie = cookie.strip()
        token = next((
            part.split("=", 1)[1].strip()
            for part in cookie.split(";")
            if part.strip().partition("=")[0].strip() == "Token"
        ), "")
        if not token:
            raise ValueError("Cookie 中未找到 zjy2 所需的 Token 字段")
        self.set_auth_token(token)
        self.session.headers.update({"Cookie": cookie})
        self.session.headers.update({"Referer": "https://zjy2.icve.com.cn/study/v2/"})

    def my_course_list(self, page_num: int = 1, page_size: int = 100):
        return self.get("/spoc/courseInfoStudent/myCourseListNew", params={
            "pageNum": page_num, "pageSize": page_size,
        }, origin_response=True)

    def my_course_list_all(self) -> Dict[str, Any]:
        response = self.my_course_list(1, 100)
        if isinstance(response, dict) and response.get("code") in (401, "401"):
            raise RuntimeError("zjy2 未接受 Cookie 中的 Token；请从已登录 zjy2 页面重新复制完整 Cookie，并确认登录未过期")
        rows = collect_rows(lambda page, size: self.my_course_list(page, size))
        return {"rows": rows, "total": len(rows)}

    def task_list(self, course: Dict[str, Any], category_id: int, page_num: int = 1, page_size: int = 100):
        return self.get("/spoc/exam/answeredExamList", params={
            "pageNum": page_num,
            "pageSize": page_size,
            "categoryId": category_id,
            "flag": -1,
            "courseInfoId": course.get("courseInfoId") or course.get("id"),
            "courseId": course.get("courseId"),
            "classId": course.get("classId"),
        }, origin_response=True)

    def task_list_all(self, course: Dict[str, Any], category_id: int) -> Dict[str, Any]:
        rows = collect_rows(lambda page, size: self.task_list(course, category_id, page, size))
        return {"rows": rows, "total": len(rows)}

    def get_paper(self, task: Dict[str, Any]) -> Any:
        """Fetch an existing paper via GET; callers must check submitted state first."""
        return self.get("/spoc/exam/paper", params={
            "id": task.get("id"),
            "classId": task.get("classId"),
            "groupId": task.get("groupId") if task.get("groupId") is not None else "",
            "device": "1",
        }, origin_response=True)

    def get_submitted_paper(self, task: Dict[str, Any]) -> Any:
        """Read the submitted answer view used by zjy2's review page."""
        return self.get("/spoc/taskExamProblemRecord/examRecordPaperList", params={
            "examId": task.get("id"),
            "groupId": task.get("groupId") if task.get("groupId") is not None else "",
            "taskId": task.get("taskId"),
            "classId": task.get("classId"),
        }, origin_response=True)

    def submitted_records(self, task: Dict[str, Any]) -> Any:
        """List actual submission records for one assignment or exam."""
        return self.get("/spoc/exam/record/list", params={
            "examId": task.get("id"),
            "pageNum": 1,
            "pageSize": 10000,
            "classId": task.get("classId"),
        }, origin_response=True)


def has_submitted_record(task: Dict[str, Any]) -> bool:
    records = task.get("taskExamRecords")
    if isinstance(records, list):
        if any(isinstance(record, dict) and bool(
            record.get("submitTime") or record.get("submitted") or record.get("status") in (1, 2, "1", "2", "submitted")
        ) for record in records):
            return True
    return bool(
        task.get("taskId")
        or task.get("submitTime")
        or task.get("studentSubmitTime")
        or task.get("submitted")
    )