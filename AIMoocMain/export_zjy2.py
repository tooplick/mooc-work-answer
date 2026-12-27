"""Export submitted school-course assignments and exams."""

from pathlib import Path
from typing import Any, Dict, List

from AIMoocMain.export_questions import (
    CATEGORY_FALLBACK,
    clean_html_text,
    extract_list,
    get_questions_from_paper,
    parse_question,
    question_to_markdown,
    safe_filename,
    unwrap_paper,
    write_questions_docx,
)
from AIMoocMain.zjy2_api import has_submitted_record
from MoocMain.log import Logger


class Zjy2ExportHandler:
    def __init__(
        self,
        client,
        courses: List[Dict[str, Any]],
        category_ids: List[int],
        output_dir="tiku",
        export_format="md",
        include_unsubmitted=False,
        selected_tasks=None,
    ):
        self.client = client
        self.courses = courses
        self.category_ids = category_ids
        self.output_dir = Path(output_dir)
        self.export_format = export_format
        self.include_unsubmitted = bool(include_unsubmitted)
        self.selected_tasks = selected_tasks
        self.logging = Logger(__name__).get_log()
        self.errors = 0
        self.exported = 0
        self.skipped = 0
        self.success = self.export()

    def export(self) -> bool:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        if self.selected_tasks is not None:
            for selected in self.selected_tasks:
                task = dict(selected)
                course = task.pop("_course", {})
                category_id = task.pop("_category_id")
                submitted = bool(task.pop("_submitted", False))
                records = task.pop("_submitted_records", [])
                if not submitted and not self.include_unsubmitted:
                    self.skipped += 1
                    continue
                if records:
                    record = records[-1]
                    task["taskId"] = record.get("id") or record.get("taskId")
                    task["groupId"] = record.get("groupId", task.get("groupId"))
                task_name = clean_html_text(str(task.get("name") or task.get("examName") or task.get("id") or "未命名"))
                category = CATEGORY_FALLBACK.get(category_id, str(category_id))
                self.logging.info("导出%s%s：%s", category, "" if submitted else "（未交卷）", task_name)
                try:
                    self._export_task(
                        self.output_dir / safe_filename(course.get("courseName") or "未知课程"),
                        course.get("courseName") or "未知课程",
                        category_id,
                        task,
                        submitted=submitted,
                    )
                except Exception as error:
                    self.errors += 1
                    self.logging.error("校内课程导出失败 [%s]: %s", course.get("courseName") or "未知课程", error)
            self.logging.info("校内导出统计：成功 %s，跳过未交卷 %s，错误 %s", self.exported, self.skipped, self.errors)
            return self.errors == 0

        total_courses = len(self.courses)
        for course_index, course in enumerate(self.courses, start=1):
            course_name = course.get("courseName") or "未知课程"
            progress = course.get("studySpeed")
            progress_text = f"{progress}%" if progress is not None else "未知"
            for category_id in self.category_ids:
                category = CATEGORY_FALLBACK.get(category_id, str(category_id))
                self.logging.info(
                    "课程进度 [%s/%s] %s：学习进度 %s，正在读取%s",
                    course_index, total_courses, course_name, progress_text, category,
                )
                try:
                    response = self.client.task_list_all(course, category_id)
                    if isinstance(response, dict) and response.get("code") not in (None, 200, "200"):
                        raise RuntimeError(f"接口返回 {response.get('code')}: {response.get('msg', '请求失败')}")
                    tasks = extract_list(response)
                    course_dir = self.output_dir / safe_filename(course_name)
                    for task in self.tasks_with_submission_status(self.client, tasks):
                        submitted_records = task.get("_submitted_records", [])
                        submitted = task.get("_submitted", False)
                        task_name = clean_html_text(str(
                            task.get("name") or task.get("examName") or task.get("id") or "未命名"
                        ))
                        if not submitted and not self.include_unsubmitted:
                            self.skipped += 1
                            self.logging.info("跳过未交卷%s：%s", category, task_name)
                            continue
                        self.logging.info("导出%s%s：%s", category, "（未交卷）" if not submitted else "", task_name)
                        export_task = dict(task)
                        export_task.pop("_submitted", None)
                        export_task.pop("_submitted_records", None)
                        if submitted_records:
                            record = submitted_records[-1]
                            export_task["taskId"] = record.get("id") or record.get("taskId")
                            export_task["groupId"] = record.get("groupId", task.get("groupId"))
                        self._export_task(course_dir, course_name, category_id, export_task, submitted=submitted)
                except Exception as error:
                    self.errors += 1
                    self.logging.error("校内课程导出失败 [%s]: %s", course_name, error)
        self.logging.info("校内导出统计：成功 %s，跳过未交卷 %s，错误 %s", self.exported, self.skipped, self.errors)
        return self.errors == 0

    @staticmethod
    def tasks_with_submission_status(client, tasks):
        result = []
        for task in tasks:
            submitted_records = []
            if hasattr(client, "submitted_records"):
                record_response = client.submitted_records(task)
                if record_response is None:
                    raise RuntimeError("作答记录接口请求失败或无响应")
                if isinstance(record_response, dict) and record_response.get("code") not in (None, 200, "200"):
                    raise RuntimeError(
                        f"作答记录接口返回 {record_response.get('code')}: "
                        f"{record_response.get('msg', '请求失败')}"
                    )
                if isinstance(record_response, dict) and record_response.get("code") in (200, "200") and not any(
                    key in record_response for key in ("data", "rows", "list", "records", "result", "results")
                ):
                    raise RuntimeError("作答记录接口响应格式异常")
                submitted_records = extract_list(record_response)
            item = dict(task)
            item["_submitted_records"] = submitted_records
            item["_submitted"] = bool(submitted_records) or has_submitted_record(task)
            result.append(item)
        return result

    def _export_task(
        self,
        course_dir: Path,
        course_name: str,
        category_id: int,
        task: Dict[str, Any],
        submitted: bool,
    ) -> None:
        if submitted and hasattr(self.client, "get_submitted_paper"):
            response = self.client.get_submitted_paper(task)
        else:
            response = self.client.get_paper(task)
        if isinstance(response, dict) and response.get("code") not in (None, 200, "200"):
            raise RuntimeError(f"详情接口返回 {response.get('code')}: {response.get('msg', '请求失败')}")
        paper = unwrap_paper(response)
        if isinstance(response, dict) and isinstance(response.get("data"), dict):
            paper = response["data"]
        questions_data = paper.get("questions") or paper.get("rows") or paper.get("records")
        if not isinstance(questions_data, list):
            questions_data = extract_list(response)
        if not isinstance(questions_data, list):
            raise RuntimeError("只读试卷接口未返回题目列表")
        raw_questions = get_questions_from_paper({"questions": questions_data})
        questions = [
            parse_question(question, index, from_record=submitted)
            for index, question in enumerate(raw_questions, 1)
        ]
        if submitted:
            order_by_id = {
                str(question.get("id") or question.get("question_id")): self._question_order(question)
                for question in raw_questions
                if question.get("questionNo") is not None or question.get("order") is not None
            }
            if order_by_id:
                questions.sort(key=lambda question: (
                    order_by_id.get(str(question.get("id") or question.get("question_id")), (1, question["index"])),
                    question["index"],
                ))
                for index, question in enumerate(questions, 1):
                    question["index"] = index
        if not questions:
            raise RuntimeError("试卷没有可导出的题目")

        course_dir.mkdir(parents=True, exist_ok=True)
        category = CATEGORY_FALLBACK.get(category_id, str(category_id))
        title = clean_html_text(str(task.get("name") or task.get("examName") or task.get("id") or "未命名"))
        base = safe_filename(f"{category}_{title}_{task.get('id', '')}")
        markdown = "\n\n".join([
            f"# {title}",
            f"课程：{course_name}",
            f"分类：{category}",
            *[question_to_markdown(question) for question in questions],
        ]) + "\n"
        if self.export_format in ("md", "both"):
            (course_dir / f"{base}.md").write_text(markdown, encoding="utf-8")
        if self.export_format in ("docx", "both"):
            write_questions_docx(
                course_dir / f"{base}.docx",
                title,
                [f"课程：{course_name}", f"分类：{category}"],
                [(None, questions)],
            )
        self.exported += 1

    @staticmethod
    def _question_order(question: Dict[str, Any]):
        value = question.get("questionNo")
        if value in (None, ""):
            value = question.get("order")
        try:
            return 0, int(value)
        except (TypeError, ValueError):
            return 1, 0