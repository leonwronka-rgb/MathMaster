from __future__ import annotations

import json
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from accounts.auth import AuthService
from database.database import Database
from exercises.custom_tasks import (
    CustomTaskError,
    CustomTaskService,
    TaskDownloadError,
)
from exercises.custom_task_screen import CustomTaskScreen
from mathematics.engine import MathEngine
from mathematics.topics import Topic


def _bundle() -> str:
    return json.dumps(
        {
            "format_version": 1,
            "name": "Ułamki — poziom podstawowy",
            "category": "fractions",
            "tasks": [
                {
                    "id": "fraction_001",
                    "name": "Dodawanie ułamków",
                    "question": "Oblicz 1/2 + 1/4",
                    "answer": "3/4",
                    "difficulty": "easy",
                    "explanation": "Sprowadzamy do wspólnego mianownika.",
                    "hint": "Znajdź wspólny mianownik.",
                    "choices": ["1/4", "3/4", "1"],
                    "xp_points": 12,
                },
                {
                    "id": "fraction_invalid",
                    "question": "Które działanie?",
                    "answer": "1",
                    "difficulty": "impossible",
                    "explanation": "Błędny poziom.",
                },
                {
                    "id": "fraction_duplicate",
                    "question": "Oblicz 1/2 + 1/4",
                    "answer": "3/4",
                    "difficulty": "easy",
                    "explanation": "Inny tekst, ten sam problem.",
                },
            ],
        },
        ensure_ascii=False,
    )


class CustomTaskServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp_dir.name) / "custom-tasks.sqlite3")
        self.database.initialize()
        auth = AuthService(self.database)
        self.user = auth.register("task-author", "Task Author", "secure-pass-123")
        self.other_user = auth.register("task-reader", "Task Reader", "secure-pass-456")
        self.service = CustomTaskService(
            self.database, MathEngine(random.Random(404)), rng=random.Random(404)
        )
        self.addCleanup(self.temp_dir.cleanup)
        self.addCleanup(self.database.close)

    def test_create_edit_delete_and_account_isolation(self) -> None:
        task = self.service.create_task(
            self.user.id,
            name="Dodawanie",
            question="Oblicz 1/2 + 1/4",
            answer="3/4",
            explanation="Wspólny mianownik to 4.",
            category="Ułamki",
            topic=Topic.FRACTION_ADDITION,
            difficulty=2,
            xp_points=8,
            hints=("Znajdź wspólny mianownik.",),
            choices=("1/2", "3/4"),
        )
        self.assertEqual(self.service.list_tasks(self.user.id), (task,))
        self.assertEqual(self.service.list_tasks(self.other_user.id), ())
        with self.assertRaises(CustomTaskError):
            self.service.get_task(self.other_user.id, task.id)

        updated = self.service.update_task(
            self.user.id,
            task.id,
            id=task.external_id,
            name="Dodawanie ułamków",
            question=task.question,
            answer=task.answer,
            explanation="Zapisz oba ułamki ze wspólnym mianownikiem.",
            category="Ułamki",
            topic=Topic.FRACTION_ADDITION,
            difficulty=2,
            xp_points=8,
            hints=task.hints,
            choices=task.choices,
            set_id=task.set_id,
        )
        self.assertEqual(updated.name, "Dodawanie ułamków")
        self.service.delete_task(self.user.id, task.id)
        self.assertEqual(self.service.list_tasks(self.user.id), ())

    def test_import_preview_reports_valid_invalid_and_duplicate_records(self) -> None:
        preview = self.service.preview_import(
            _bundle(), self.user.id, source_kind="file", source="fractions.json"
        )

        self.assertEqual(preview.name, "Ułamki — poziom podstawowy")
        self.assertEqual(preview.category, "Ułamki")
        self.assertEqual(preview.valid_count, 1)
        self.assertEqual(preview.invalid_count, 1)
        self.assertEqual(preview.duplicate_count, 1)
        self.assertFalse(preview.records[0].errors)
        self.assertTrue(preview.records[1].errors)
        self.assertTrue(preview.records[2].duplicate)

        result = self.service.import_preview(self.user.id, preview)

        self.assertEqual((result.imported, result.invalid, result.duplicates), (1, 1, 1))
        imported = self.service.list_tasks(self.user.id)
        self.assertEqual(len(imported), 1)
        self.assertEqual(imported[0].source_label, "Import JSON · fractions.json")
        self.assertEqual(imported[0].hints, ("Znajdź wspólny mianownik.",))
        self.assertEqual(imported[0].choices, ("1/4", "3/4", "1"))

    def test_duplicate_set_and_task_are_never_overwritten(self) -> None:
        first = self.service.preview_import(_bundle(), self.user.id, source="set.json")
        self.service.import_preview(self.user.id, first)
        second = self.service.preview_import(_bundle(), self.user.id, source="set.json")

        self.assertTrue(second.duplicate_set)
        self.assertEqual(second.duplicate_count, 2)
        result = self.service.import_preview(self.user.id, second)
        self.assertEqual(result.imported, 0)
        self.assertIsNotNone(result.set_id)
        self.assertEqual(result.set_id, self.service.list_sets(self.user.id)[0].id)
        self.assertEqual(len(self.service.list_tasks(self.user.id)), 1)

    def test_existing_import_can_start_practice_and_scroll_to_session(self) -> None:
        simple_question = json.dumps(
            {
                "question": "Ile to 2+2?",
                "answers": {"B": "4", "A": "3"},
                "correct": "B",
            },
            ensure_ascii=False,
        )
        preview = self.service.preview_import(
            simple_question, self.user.id, source="set.json"
        )
        with self.assertLogs("exercises.custom_tasks", level="INFO") as logs:
            first_import = self.service.import_preview(self.user.id, preview)
        self.assertTrue(any("SUCCESS question_import" in line for line in logs.output))
        self.assertTrue(any(str(self.database.path) in line for line in logs.output))
        duplicate_preview = self.service.preview_import(
            simple_question, self.user.id, source="set.json"
        )
        duplicate_import = self.service.import_preview(
            self.user.id, duplicate_preview
        )

        self.assertEqual(first_import.imported, 1)
        self.assertEqual(duplicate_import.imported, 0)
        self.assertEqual(duplicate_import.set_id, first_import.set_id)

        screen = object.__new__(CustomTaskScreen)
        screen.user_id = self.user.id
        screen.service = self.service
        screen.logger = Mock()
        screen.set_filter = Mock()
        screen.refresh_tasks = Mock()
        screen.question = Mock()
        screen.practice_counter = Mock()
        screen.practice_source = Mock()
        screen.choices = Mock()
        screen.answer = Mock()
        screen.check_button = Mock()
        screen.next_button = Mock()
        screen.hint_button = Mock()
        screen.feedback = Mock()
        screen._message = Mock()
        screen.update_idletasks = Mock()
        screen._parent_canvas = Mock()

        screen._start_imported_practice(first_import)

        self.assertEqual(len(screen.queue), 1)
        self.assertEqual(screen.queue[0].question, "Ile to 2+2?")
        self.assertEqual(screen.queue[0].answer, "4")
        self.assertIs(screen.current_exercise, screen.queue[0])
        screen.question.configure.assert_called_once_with(text="Ile to 2+2?")
        screen.choices.configure.assert_called_once_with(
            values=["A. 3", "B. 4"]
        )
        screen.choices.set.assert_called_once_with("A. 3")
        screen.answer.insert.assert_called_once_with(0, "3")
        screen._choice_selected("B. 4")
        self.assertEqual(screen.answer.insert.call_args.args, (0, "4"))
        screen._parent_canvas.yview_moveto.assert_called_once_with(1.0)
        screen.answer.focus_set.assert_called_once()
        self.assertIn(
            "Rozpoczęto rozwiązywanie",
            screen.feedback.configure.call_args.kwargs["text"],
        )

        screen._start_imported_practice(duplicate_import)
        self.assertEqual(screen._parent_canvas.yview_moveto.call_count, 2)
        self.assertIn(
            "Uruchomiono istniejący zestaw",
            screen.feedback.configure.call_args.kwargs["text"],
        )

    def test_json_export_round_trip_preserves_polish_text_and_category_filter(self) -> None:
        first = self.service.preview_import(_bundle(), self.user.id, source="zestaw.json")
        self.service.import_preview(self.user.id, first)
        exported = self.service.export_json(self.user.id, category="Ułamki")
        payload = json.loads(exported)

        self.assertIn("Ułamki", exported)
        self.assertEqual(payload["format_version"], 1)
        self.assertEqual(payload["tasks"][0]["question"], "Oblicz 1/2 + 1/4")
        self.assertEqual(payload["tasks"][0]["category"], "Ułamki")

    def test_remote_import_keeps_source_name_and_download_time(self) -> None:
        preview = self.service.preview_import(
            _bundle(),
            self.user.id,
            source_kind="url",
            source="raw.githubusercontent.com",
            source_url="https://raw.githubusercontent.com/example/tasks.json",
            downloaded_at="2026-11-12T14:00:00+00:00",
        )
        self.service.import_preview(self.user.id, preview)

        task_set = self.service.list_sets(self.user.id)[0]
        task = self.service.list_tasks(self.user.id)[0]
        self.assertEqual(task_set.source, "raw.githubusercontent.com")
        self.assertEqual(
            task_set.source_url,
            "https://raw.githubusercontent.com/example/tasks.json",
        )
        self.assertEqual(task_set.downloaded_at, "2026-11-12T14:00:00+00:00")
        self.assertEqual(
            task.source_label, "Pobrano z raw.githubusercontent.com"
        )

    def test_generated_practice_mixes_custom_and_builtin_exercises(self) -> None:
        preview = self.service.preview_import(_bundle(), self.user.id)
        self.service.import_preview(self.user.id, preview)

        generated = self.service.generate_exercises(
            self.user.id,
            category="Ułamki",
            topic=Topic.FRACTION_ADDITION,
            difficulty=1,
            count=2,
        )

        self.assertEqual(len(generated), 2)
        self.assertEqual(sum(item.task_id is not None for item in generated), 1)
        self.assertIn(
            "Generator MathMaster",
            {item.source_label for item in generated},
        )
        self.assertTrue(all(item.question for item in generated))

    def test_answer_checking_saves_history_and_awards_custom_xp_only_once(self) -> None:
        preview = self.service.preview_import(_bundle(), self.user.id)
        self.service.import_preview(self.user.id, preview)
        task = self.service.list_tasks(self.user.id)[0]
        exercise = self.service.generate_exercises(
            self.user.id,
            category=task.category,
            topic=task.topic,
            difficulty=task.difficulty,
            count=1,
            custom_ratio=1,
        )[0]
        first = self.service.answer_exercise(
            self.user.id, exercise, "0.75", source_key="attempt-1"
        )
        second = self.service.answer_exercise(
            self.user.id, exercise, "3/4", source_key="attempt-2"
        )

        self.assertTrue(first.correct)
        self.assertGreaterEqual(first.xp_awarded, 12)
        self.assertEqual(second.xp_awarded, 0)
        with self.database.transaction() as connection:
            custom_xp = connection.execute(
                "SELECT amount FROM xp_transactions "
                "WHERE user_id = ? AND source_key LIKE 'custom-exercise:task:%'",
                (self.user.id,),
            ).fetchone()["amount"]
            attempts = connection.execute(
                "SELECT COUNT(*) FROM custom_task_attempts WHERE user_id = ?",
                (self.user.id,),
            ).fetchone()[0]
            history = connection.execute(
                "SELECT COUNT(*) FROM exercise_history WHERE user_id = ?",
                (self.user.id,),
            ).fetchone()[0]
        self.assertEqual(attempts, 2)
        self.assertEqual(history, 2)
        self.assertEqual(custom_xp, 12)

    def test_import_validation_and_selected_record_skipping(self) -> None:
        with self.assertRaises(CustomTaskError):
            self.service.preview_import('{"format_version":1,"format_version":1}', self.user.id)
        preview = self.service.preview_import(_bundle(), self.user.id)
        result = self.service.import_preview(
            self.user.id, preview, selected_indices={0}
        )
        self.assertEqual(result.imported, 1)
        self.assertEqual(len(self.service.list_tasks(self.user.id)), 1)

    def test_download_rejects_non_https_and_private_addresses(self) -> None:
        with self.assertRaises(TaskDownloadError):
            self.service.fetch_json("http://example.org/tasks.json")
        with self.assertRaises(TaskDownloadError):
            self.service.fetch_json("https://127.0.0.1/tasks.json")
        with patch(
            "exercises.custom_tasks.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("10.0.0.5", 443))],
        ):
            with self.assertRaises(TaskDownloadError):
                self.service.fetch_json("https://example.org/tasks.json")

    def test_https_downloader_handles_success_http_error_format_and_timeout(self) -> None:
        class Response:
            status = 200

            def __init__(self, content_type="application/json", body=b'{"ok":true}'):
                self.content_type = content_type
                self.body = body

            def getheader(self, name, default=""):
                return {"Content-Type": self.content_type,
                        "Content-Encoding": "identity",
                        "Content-Length": str(len(self.body))}.get(name, default)

            def read(self, _limit=-1):
                return self.body

        class Connection:
            response = Response()
            request_error = None

            def __init__(self, *_args, **_kwargs):
                pass

            def request(self, *_args, **_kwargs):
                if self.request_error:
                    raise self.request_error

            def getresponse(self):
                return self.response

            def close(self):
                pass

        with patch.object(self.service, "_resolve_public_https", return_value=(
            __import__("urllib.parse").parse.urlsplit("https://example.org/tasks.json"), ("93.184.216.34",)
        )), patch("exercises.custom_tasks._PinnedHTTPSConnection", Connection):
            result = self.service.fetch_json("https://example.org/tasks.json")
            self.assertEqual(json.loads(result.content), {"ok": True})
            Connection.response = Response()
            Connection.response.status = 404
            with self.assertRaises(TaskDownloadError):
                self.service.fetch_json("https://example.org/tasks.json")
            Connection.response = Response("text/html")
            with self.assertRaises(TaskDownloadError):
                self.service.fetch_json("https://example.org/tasks.json")
            Connection.response = Response()
            Connection.request_error = TimeoutError("timed out")
            with self.assertRaises(TaskDownloadError):
                self.service.fetch_json("https://example.org/tasks.json")
        Connection.request_error = None

    def test_url_export_validates_round_trip_and_never_overwrites(self) -> None:
        source = json.dumps({
            "question": "Ile to 2+2?",
            "answers": {"B": "4", "A": "3"},
            "correct": "B",
        }, ensure_ascii=False)
        fetched = Mock(content=source, final_url="https://example.org/quiz.json",
                       source_name="quiz.json", downloaded_at="2026-12-16T10:00:00+00:00")
        with tempfile.TemporaryDirectory() as output:
            with patch.object(self.service, "fetch_json", return_value=fetched):
                path1, content1 = self.service.download_and_export_json(
                    "https://example.org/quiz.json", Path(output)
                )
                path2, content2 = self.service.download_and_export_json(
                    "https://example.org/quiz.json", Path(output)
                )
            self.assertEqual(path1.name, "quiz.json")
            self.assertEqual(path2.name, "quiz_1.json")
            self.assertEqual(path1.read_text(encoding="utf-8"), content1)
            exported = json.loads(content1)
            self.assertEqual(exported["tasks"][0]["question"], "Ile to 2+2?")
            self.assertEqual(exported["tasks"][0]["answer"], "4")
            round_trip = self.service.preview_import(content1, self.other_user.id)
            self.assertEqual(round_trip.valid_count, 1)
            self.assertEqual(json.loads(content2)["tasks"][0]["answer"], "4")

    def test_url_export_rejects_unrecognized_or_incomplete_json_without_saving(self) -> None:
        fetched = Mock(content="<html>no tasks</html>", final_url="https://example.org/page",
                       source_name="page.html", downloaded_at="2026-12-16T10:00:00+00:00")
        with tempfile.TemporaryDirectory() as output:
            with patch.object(self.service, "fetch_json", return_value=fetched):
                with self.assertRaises((CustomTaskError, json.JSONDecodeError)):
                    self.service.download_and_export_json("https://example.org/page", Path(output))
            self.assertEqual(list(Path(output).iterdir()), [])

            fetched.content = json.dumps({
                "question": "Question without answer", "answers": {"A": "one"},
                "correct": "C",
            })
            with patch.object(self.service, "fetch_json", return_value=fetched):
                with self.assertRaises(CustomTaskError):
                    self.service.download_and_export_json("https://example.org/page", Path(output))
            self.assertEqual(list(Path(output).iterdir()), [])

    def test_import_requires_id_and_github_blob_link_is_normalized_to_raw_file(self) -> None:
        payload = json.loads(_bundle())
        payload["tasks"] = [dict(payload["tasks"][0])]
        del payload["tasks"][0]["id"]
        preview = self.service.preview_import(
            json.dumps(payload, ensure_ascii=False), self.user.id
        )
        self.assertEqual(preview.valid_count, 0)
        self.assertIn("Identyfikator", preview.records[0].errors[0])

        self.assertEqual(
            self.service._repository_raw_url(
                "https://github.com/owner/repo/blob/main/tasks.json"
            ),
            "https://raw.githubusercontent.com/owner/repo/main/tasks.json",
        )


if __name__ == "__main__":
    unittest.main()
