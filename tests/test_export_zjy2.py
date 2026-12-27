import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from AIMoocMain.export_zjy2 import Zjy2ExportHandler
from AIMoocMain.zjy2_api import (
    Zjy2Api,
    delete_zjy2_cookie,
    has_submitted_record,
    load_zjy2_cookie,
    save_zjy2_cookie,
)


class Zjy2ApiTests(unittest.TestCase):
    def test_cookie_credential_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            with unittest.mock.patch.dict("os.environ", {"LOCALAPPDATA": directory}):
                save_zjy2_cookie("Token=sample-only")
                credential_path = Path(directory) / "mooc-work-answer" / "zjy2-cookie.dpapi"
                self.assertNotIn(b"sample-only", credential_path.read_bytes())
                self.assertEqual(load_zjy2_cookie(), "Token=sample-only")
                delete_zjy2_cookie()
                self.assertIsNone(load_zjy2_cookie())

    def test_cookie_token_is_sent_as_bearer_auth(self):
        api = Zjy2Api("token=other; Token=case-sensitive-value; Admin-Expires-In=10")
        self.assertEqual(api.session.headers["Cookie"], "token=other; Token=case-sensitive-value; Admin-Expires-In=10")
        self.assertEqual(api.session.headers["Authorization"], "Bearer case-sensitive-value")
        self.assertEqual(api.session.headers["Referer"], "https://zjy2.icve.com.cn/study/v2/")

    def test_cookie_without_token_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Token"):
            Zjy2Api("session=value")

    def test_task_list_uses_page_and_course_context(self):
        api = Zjy2Api.__new__(Zjy2Api)
        api.get = Mock(return_value={"code": 200, "data": {"rows": []}})
        course = {"courseInfoId": "info", "courseId": "course", "classId": "class"}
        api.task_list(course, 1, 2, 25)
        self.assertEqual(api.get.call_args.args[0], "/spoc/exam/answeredExamList")
        self.assertEqual(api.get.call_args.kwargs["params"], {
            "pageNum": 2, "pageSize": 25, "categoryId": 1, "flag": -1,
            "courseInfoId": "info", "courseId": "course", "classId": "class",
        })

    def test_paper_request_is_get_only(self):
        api = Zjy2Api.__new__(Zjy2Api)
        api.get = Mock(return_value={"questions": []})
        api.get_paper({"id": "task", "classId": "class", "groupId": 0})
        self.assertEqual(api.get.call_args.args[0], "/spoc/exam/paper")
        self.assertEqual(api.get.call_args.kwargs["params"], {
            "id": "task", "classId": "class", "groupId": 0, "device": "1",
        })

    def test_submitted_paper_uses_review_page_endpoint(self):
        api = Zjy2Api.__new__(Zjy2Api)
        api.get = Mock(return_value={"code": 200, "data": {"rows": []}})
        api.get_submitted_paper({
            "id": "task", "taskId": "record", "classId": "class",
            "courseId": "course", "courseInfoId": "info", "groupId": 0,
        })
        self.assertEqual(api.get.call_args.args[0], "/spoc/taskExamProblemRecord/examRecordPaperList")
        self.assertEqual(api.get.call_args.kwargs["params"], {
            "examId": "task", "groupId": 0, "taskId": "record", "classId": "class",
        })

    def test_submitted_records_use_assignment_and_class_ids(self):
        api = Zjy2Api.__new__(Zjy2Api)
        api.get = Mock(return_value={"code": 200, "rows": []})
        api.submitted_records({"id": "task", "classId": "class"})
        self.assertEqual(api.get.call_args.args[0], "/spoc/exam/record/list")
        self.assertEqual(api.get.call_args.kwargs["params"], {
            "examId": "task", "pageNum": 1, "pageSize": 10000, "classId": "class",
        })

    def test_unknown_or_unsubmitted_items_are_skipped(self):
        self.assertFalse(has_submitted_record({"id": "pending"}))
        self.assertFalse(has_submitted_record({"taskExamRecords": []}))
        self.assertFalse(has_submitted_record({"status": 1, "taskId": None, "taskExamRecords": None}))
        self.assertTrue(has_submitted_record({"status": 1, "taskId": "record-1"}))
        self.assertTrue(has_submitted_record({"status": "1", "submitTime": "2026-12-01 10:00:00"}))
        self.assertTrue(has_submitted_record({"submitTime": "2026-12-01 10:00:00"}))
        self.assertTrue(has_submitted_record({
            "taskExamRecords": [{"status": 2}],
        }))


class Zjy2ExportTests(unittest.TestCase):
    def test_export_logs_course_learning_progress(self):
        client = Mock()
        client.task_list_all.return_value = {"rows": []}
        with tempfile.TemporaryDirectory() as directory:
            with self.assertLogs("AIMoocMain.export_zjy2", level="INFO") as captured:
                Zjy2ExportHandler(
                    client, [{"courseName": "课程甲", "studySpeed": "37"}], [1], directory
                )
        self.assertTrue(any("[1/1]" in line and "37%" in line for line in captured.output))

    def test_unsubmitted_task_never_fetches_paper(self):
        client = Mock()
        client.task_list_all.return_value = {"rows": [{"id": "pending", "name": "未交作业甲"}]}
        with tempfile.TemporaryDirectory() as directory:
            with self.assertLogs("AIMoocMain.export_zjy2", level="INFO") as captured:
                exporter = Zjy2ExportHandler(client, [{"courseName": "课程"}], [1], directory)
        self.assertTrue(exporter.success)
        self.assertEqual(exporter.skipped, 1)
        client.get_paper.assert_not_called()
        self.assertTrue(any("未交作业甲" in line for line in captured.output))

    def test_task_with_submission_record_is_exported_using_record_id(self):
        client = Mock()
        client.task_list_all.return_value = {"rows": [{"id": "task-1", "name": "待批阅作业"}]}
        client.submitted_records.return_value = {"code": 200, "rows": [{
            "id": "record-1", "submitTime": "2026-12-25 14:15:41", "groupId": 0,
        }]}
        client.get_submitted_paper.return_value = {"code": 200, "data": {"rows": [{
            "id": "q1", "typeId": 1, "title": "已提交题目", "dataJson": [], "answer": "A",
        }]}}
        with tempfile.TemporaryDirectory() as directory:
            exporter = Zjy2ExportHandler(client, [{"courseName": "课程"}], [1], directory)
        self.assertTrue(exporter.success)
        self.assertEqual(exporter.exported, 1)
        self.assertEqual(exporter.skipped, 0)
        client.get_submitted_paper.assert_called_once_with({
            "id": "task-1", "name": "待批阅作业", "taskId": "record-1", "groupId": 0,
        })

    def test_selected_task_mode_exports_only_selected_item_without_refetching_list(self):
        client = Mock()
        client.get_submitted_paper.return_value = {"code": 200, "data": [{
            "id": "q1", "typeId": 1, "title": "选中的题目", "dataJson": [], "answer": "A",
        }]}
        selected = {
            "id": "task-1", "name": "选中作业", "taskId": "record-1",
            "_course": {"courseName": "课程甲"}, "_category_id": 1,
            "_submitted": True, "_submitted_records": [{"id": "record-1"}],
        }
        with tempfile.TemporaryDirectory() as directory:
            exporter = Zjy2ExportHandler(
                client, [], [], directory, selected_tasks=[selected]
            )
            files = list(Path(directory).rglob("*.md"))
        self.assertTrue(exporter.success)
        self.assertEqual(exporter.exported, 1)
        client.task_list_all.assert_not_called()
        client.get_submitted_paper.assert_called_once()
        self.assertEqual(len(files), 1)

    def test_submitted_paper_accepts_questions_directly_in_data(self):
        client = Mock()
        client.task_list_all.return_value = {"rows": [{
            "id": "task-1", "name": "已交作业", "submitTime": "2026-12-25 14:15:41",
        }]}
        client.submitted_records.return_value = {"code": 200, "rows": [{"id": "record-1"}]}
        client.get_submitted_paper.return_value = {"code": 200, "data": [{
            "id": "q1", "typeId": 1, "title": "已提交题目", "dataJson": [], "answer": "A",
        }]}
        with tempfile.TemporaryDirectory() as directory:
            exporter = Zjy2ExportHandler(client, [{"courseName": "课程"}], [1], directory)
            files = list(Path(directory).rglob("*.md"))
        self.assertTrue(exporter.success)
        self.assertEqual(exporter.exported, 1)
        self.assertEqual(exporter.errors, 0)
        self.assertEqual(len(files), 1)

    def test_submitted_questions_follow_platform_question_number(self):
        client = Mock()
        client.task_list_all.return_value = {"rows": [{"id": "task-1", "name": "已交作业"}]}
        client.submitted_records.return_value = {"code": 200, "rows": [{"id": "record-1"}]}
        client.get_submitted_paper.return_value = {"code": 200, "data": [
            {"id": "q2", "questionId": "q2", "questionNo": "1", "typeId": 6, "title": "第二题问答", "answer": "答2"},
            {"id": "q1", "questionId": "q1", "questionNo": "0", "typeId": 1, "title": "第一题选择", "dataJson": [], "answer": "A"},
        ]}
        with tempfile.TemporaryDirectory() as directory:
            exporter = Zjy2ExportHandler(client, [{"courseName": "课程"}], [1], directory)
            content = next(Path(directory).rglob("*.md")).read_text(encoding="utf-8")
        self.assertTrue(exporter.success)
        self.assertLess(content.index("第一题选择"), content.index("第二题问答"))
        self.assertIn("### 1.", content)
        self.assertIn("### 2.", content)

    def test_unsubmitted_task_can_be_exported_by_opt_in(self):
        client = Mock()
        client.task_list_all.return_value = {"rows": [{"id": "pending", "examName": "待完成考试乙"}]}
        client.get_paper.return_value = {"code": 200, "questions": [{
            "id": "q1", "typeId": 1, "title": "考试题目", "dataJson": [], "stdAnswer": "0",
        }]}
        with tempfile.TemporaryDirectory() as directory:
            exporter = Zjy2ExportHandler(
                client, [{"courseName": "课程"}], [2], directory, include_unsubmitted=True
            )
            files = list(Path(directory).rglob("*.md"))
            self.assertEqual(len(files), 1)
            content = files[0].read_text(encoding="utf-8")
        self.assertTrue(exporter.success)
        self.assertIn("待完成考试乙", content)
        client.get_paper.assert_called_once()

    def test_submitted_question_is_exported_to_markdown(self):
        client = Mock()
        client.task_list_all.return_value = {"rows": [{
            "id": "task-1", "name": "已交作业", "submitTime": "2026-12-01 10:00:00",
        }]}
        client.get_submitted_paper.return_value = {"code": 200, "data": {"rows": [{
            "id": "q1", "questionId": "q1", "typeId": 1, "title": "选择正确答案",
            "dataJson": [
                {"SortOrder": 0, "Content": "选项甲", "IsAnswer": False},
                {"SortOrder": 1, "Content": "选项乙", "IsAnswer": False},
            ],
            "answer": "1", "recordAnswer": "1",
        }]}}
        with tempfile.TemporaryDirectory() as directory:
            exporter = Zjy2ExportHandler(client, [{"courseName": "课程"}], [1], directory)
            files = list(Path(directory).rglob("*.md"))
            self.assertEqual(len(files), 1)
            content = files[0].read_text(encoding="utf-8")
        self.assertTrue(exporter.success)
        self.assertIn("选择正确答案", content)
        self.assertIn("**正确答案：** B", content)
        self.assertIn("**B. 选项乙**", content)


if __name__ == "__main__":
    unittest.main()