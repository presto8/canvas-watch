import io
import tempfile
import sqlite3
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest import mock
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from canvas_query import (
    alert_tag,
    estimate_grade_level,
    expand_tag_specs,
    hide_assignments,
    latest_run_id,
    mint_tags,
    set_student_graduation_year,
    show_alerts,
    show_assignments,
    show_history,
    parse_args,
    show_not_submitted,
    show_tagged_assignment,
    show_upcoming,
    stored_tag_map,
    student_label,
    teacher_comments,
    unhide_assignments,
)


def alert_sync_data(assignments, submissions=(), student_id=7, student_name="Test Student",
                    course_id=11, course_name="Test Course"):
    """One sync payload whose grading period covers the given assignments."""
    return {
        "scraped_at": "2026-01-01T00:00:00+00:00",
        "source": "Canvas authenticated API",
        "students": [{
            "student": {"id": student_id, "name": student_name},
            "courses": [{
                "course": {
                    "id": course_id,
                    "name": course_name,
                    "term": {"name": "2026/2027 - Test Term"},
                    "enrollments": [{
                        "role": "ObserverEnrollment",
                        "enrollment_state": "active",
                        "current_grading_period_id": 7,
                    }],
                },
                "data_status": "available",
                "grading_periods": [{
                    "id": 7,
                    "title": "Q1",
                    "start_date": "2026-08-01T00:00:00Z",
                    "end_date": "2026-10-31T23:59:59Z",
                }],
                "assignments": list(assignments),
                "submissions": list(submissions),
            }],
        }],
    }


ALERT_ASSIGNMENTS = [
    {"id": 101, "name": "Low Score", "points_possible": 10, "due_at": "2026-10-10T00:00:00Z"},
    {"id": 102, "name": "Missing Work", "points_possible": 10, "due_at": "2026-10-11T00:00:00Z"},
]
from canvas_materials import canvas_file_ids
from canvas_periods import parse_period_selector, select_grading_periods
from canvas_scraper import store_observed_data


class AssignmentQueryTests(unittest.TestCase):
    def test_graduation_year_sets_manual_value_and_estimates_grade(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            with sqlite3.connect(database) as connection:
                connection.execute("CREATE TABLE students (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
                connection.execute("INSERT INTO students (id, name) VALUES (1, 'Test Student')")
            output = io.StringIO()
            with redirect_stdout(output):
                result = set_student_graduation_year(database, "Test Student", 2029)
            self.assertEqual(result, 0)
            with sqlite3.connect(database) as connection:
                graduation_year = connection.execute("SELECT graduation_year FROM students WHERE id=1").fetchone()[0]
            self.assertEqual(graduation_year, 2029)
            self.assertEqual(estimate_grade_level(2029, date(2026, 11, 20)), "10th grade")
            self.assertIn("Class of 2029; estimated 10th grade", student_label("Test Student", graduation_year, date(2026, 11, 20)))

    def test_quarter_and_semester_selectors_use_school_year_and_period_title(self):
        course = {"term": {"name": "2020/2021 - Test School - Year"}}
        periods = [
            {"id": 1, "title": "Q1"},
            {"id": 2, "title": "Q2"},
            {"id": 3, "title": "Q3"},
            {"id": 4, "title": "Q4"},
        ]
        q1 = select_grading_periods(periods, course, None, parse_period_selector("2020-Q1", None))
        semester1 = select_grading_periods(periods, course, None, parse_period_selector(None, "2020-S1"))
        semester2 = select_grading_periods(periods, course, None, parse_period_selector(None, "2020-S2"))
        self.assertEqual([period["id"] for period in q1], [1])
        self.assertEqual([period["id"] for period in semester1], [1, 2])
        self.assertEqual([period["id"] for period in semester2], [3, 4])
        self.assertEqual(select_grading_periods(periods, course, None, parse_period_selector("2019-Q1", None)), [])
        high_school_course = {"term": {"name": "2026/2027 - High School"}}
        tenth_grade_q1 = select_grading_periods(
            periods, high_school_course, None, parse_period_selector("10th-Q1", None), 2029
        )
        tenth_grade_s1 = select_grading_periods(
            periods, high_school_course, None, parse_period_selector(None, "10th-S1"), 2029
        )
        eighth_grade_q1 = select_grading_periods(
            periods, high_school_course, None, parse_period_selector("8th-Q1", None), 2031
        )
        self.assertEqual([period["id"] for period in tenth_grade_q1], [1])
        self.assertEqual([period["id"] for period in tenth_grade_s1], [1, 2])
        self.assertEqual([period["id"] for period in eighth_grade_q1], [1])

    def test_teacher_comments_excludes_student_authored_replies(self):
        comments = teacher_comments({
            "user_id": 7,
            "submission_comments": [
                {"author_id": 7, "author_name": "Student", "comment": "My reply"},
                {"author_id": 9, "author_name": "Teacher", "comment": "<p>Revise &amp; resubmit.</p>"},
            ],
        }, 7)
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["author"], "Teacher")
        self.assertEqual(comments[0]["text"], "Revise & resubmit.")

    def test_assignment_material_links_only_include_canvas_hosted_files(self):
        assignment = {
            "description": (
                '<a href="/courses/12/files/34/download?wrap=1">handout</a>'
                '<a data-api-endpoint="/api/v1/courses/12/files/56">slides</a>'
                '<img src="https://files.example.org/files/78/image.png">'
            )
        }
        self.assertEqual(canvas_file_ids(assignment, "https://canvas.example.edu"), {34, 56})

    def test_show_assignments_includes_grade_and_status(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data({
                "scraped_at": "2026-01-01T00:00:00+00:00",
                "source": "Canvas authenticated API",
                "students": [{
                    "student": {"id": 7, "name": "Test Student"},
                    "courses": [{
                        "course": {
                            "id": 11,
                            "name": "Test Course",
                            "term": {"name": "2020/2021 - Test Term"},
                            "enrollments": [{
                                "role": "ObserverEnrollment",
                                "enrollment_state": "active",
                                "current_grading_period_id": 5,
                            }],
                        },
                        "data_status": "available",
                        "grading_periods": [{
                            "id": 5,
                            "title": "Q1",
                            "start_date": "2020-08-01T00:00:00Z",
                            "end_date": "2020-10-31T23:59:59Z",
                        }],
                        "assignments": [{
                            "id": 101,
                            "name": "Unit Quiz",
                            "points_possible": 10,
                            "due_at": "2020-10-10T00:00:00Z",
                        }],
                        "submissions": [{
                            "id": 201,
                            "assignment_id": 101,
                            "score": 9,
                            "grade": "9",
                            "graded_at": "2020-10-09T00:00:00Z",
                            "raw_json": "{}",
                        }],
                    }],
                }],
            }, database)

            output = io.StringIO()
            with redirect_stdout(output):
                result = show_assignments(
                    database, "Test Student", "Test Course",
                    period_selector=parse_period_selector("2020-Q1", None),
                )

            self.assertEqual(result, 0)
            self.assertIn("Test Student — Test Course", output.getvalue())
            self.assertIn("Unit Quiz", output.getvalue())
            self.assertIn("9/10", output.getvalue())
            self.assertIn("Graded", output.getvalue())
            self.assertNotIn("Not submitted", output.getvalue())

    def test_not_submitted_query_excludes_graded_work(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data({
                "scraped_at": "2026-01-01T00:00:00+00:00",
                "source": "Canvas authenticated API",
                "students": [{
                    "student": {"id": 7, "name": "Test Student"},
                    "courses": [{
                        "course": {
                            "id": 11,
                            "name": "Test Course",
                            "term": {
                                "name": "2020/2021 - Test Term",
                                "start_at": "2020-08-01T00:00:00Z",
                                "end_at": "2021-06-30T23:59:59Z",
                            },
                            "enrollments": [{
                                "role": "ObserverEnrollment",
                                "enrollment_state": "active",
                                "current_grading_period_id": 7,
                            }],
                        },
                        "data_status": "available",
                        "grading_periods": [{
                            "id": 7,
                            "title": "Q1",
                            "start_date": "2020-08-01T00:00:00Z",
                            "end_date": "2020-10-31T23:59:59Z",
                        }],
                        "assignments": [
                            {"id": 101, "name": "Outstanding Work", "due_at": "2020-10-01T00:00:00Z"},
                            {"id": 102, "name": "Already Graded", "due_at": "2020-10-01T00:00:00Z"},
                        ],
                        "submissions": [{
                            "id": 202,
                            "assignment_id": 102,
                            "score": 10,
                            "grade": "10",
                            "graded_at": "2020-10-02T00:00:00Z",
                        }],
                    }],
                }],
            }, database)

            output = io.StringIO()
            with redirect_stdout(output):
                result = show_not_submitted(
                    database, period_selector=parse_period_selector("2020-Q1", None)
                )

            self.assertEqual(result, 0)
            self.assertIn("Outstanding Work", output.getvalue())
            self.assertIn("Overdue", output.getvalue())
            self.assertNotIn("Already Graded", output.getvalue())

    def test_alert_query_finds_low_scores_and_missing_work(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data({
                "scraped_at": "2026-01-01T00:00:00+00:00",
                "source": "Canvas authenticated API",
                "students": [{
                    "student": {"id": 7, "name": "Test Student"},
                    "courses": [{
                        "course": {
                            "id": 11,
                            "name": "Test Course",
                            "term": {"name": "2026/2027 - Test Term"},
                            "enrollments": [{
                                "role": "ObserverEnrollment",
                                "enrollment_state": "active",
                                "current_grading_period_id": 7,
                            }],
                        },
                        "data_status": "available",
                        "grading_periods": [{
                            "id": 7,
                            "title": "Q1",
                            "start_date": "2026-08-01T00:00:00Z",
                            "end_date": "2026-10-31T23:59:59Z",
                        }],
                        "assignments": [
                            {"id": 101, "name": "Low Score", "points_possible": 10, "due_at": "2026-10-10T00:00:00Z"},
                            {"id": 102, "name": "Missing Work", "points_possible": 10, "due_at": "2026-10-11T00:00:00Z"},
                            {"id": 103, "name": "Good Score", "points_possible": 100, "due_at": "2026-10-12T00:00:00Z"},
                        ],
                        "submissions": [
                            {"id": 201, "assignment_id": 101, "score": 8, "grade": "8", "graded_at": "2026-10-10T00:00:00Z"},
                            {"id": 203, "assignment_id": 103, "score": 95, "grade": "95", "graded_at": "2026-10-12T00:00:00Z"},
                        ],
                    }],
                }],
            }, database)
            with sqlite3.connect(database) as connection:
                connection.execute("UPDATE students SET graduation_year=2029 WHERE id=7")

            output = io.StringIO()
            with redirect_stdout(output):
                result = show_alerts(database, period_selector=parse_period_selector("10th-Q1", None))

            self.assertEqual(result, 0)
            self.assertIn("Low Score", output.getvalue())
            self.assertIn("80.0%", output.getvalue())
            self.assertIn("Missing Work", output.getvalue())
            self.assertIn("Missing", output.getvalue())
            self.assertNotIn("Good Score", output.getvalue())
            self.assertIn("10th-Q1 (per student's graduation year)", output.getvalue())

    def test_upcoming_query_defaults_to_unsubmitted_work(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            now = datetime.now(timezone.utc)
            due_soon = (now + timedelta(days=2)).isoformat()
            due_soon_submitted = (now + timedelta(days=3)).isoformat()
            due_later = (now + timedelta(days=20)).isoformat()
            store_observed_data({
                "scraped_at": now.isoformat(),
                "source": "Canvas authenticated API",
                "students": [{
                    "student": {"id": 7, "name": "Test Student"},
                    "courses": [{
                        "course": {
                            "id": 11,
                            "name": "Test Course",
                            "enrollments": [{
                                "role": "ObserverEnrollment",
                                "enrollment_state": "active",
                                "current_grading_period_id": 7,
                            }],
                        },
                        "data_status": "available",
                        "grading_periods": [{
                            "id": 7,
                            "title": "Test Quarter",
                            "start_date": "2020-01-01T00:00:00Z",
                            "end_date": "2099-12-31T23:59:59Z",
                        }],
                        "assignments": [
                            {"id": 101, "name": "Due Soon", "points_possible": 10, "due_at": due_soon},
                            {"id": 102, "name": "Already Submitted", "points_possible": 10, "due_at": due_soon_submitted},
                            {"id": 103, "name": "Due Later", "points_possible": 10, "due_at": due_later},
                        ],
                        "submissions": [{
                            "id": 202,
                            "assignment_id": 102,
                            "score": 10,
                            "grade": "10",
                            "submitted_at": now.isoformat(),
                        }],
                    }],
                }],
            }, database)

            output = io.StringIO()
            with redirect_stdout(output):
                result = show_upcoming(database)
            self.assertEqual(result, 0)
            self.assertIn("Due Soon", output.getvalue())
            self.assertNotIn("Already Submitted", output.getvalue())
            self.assertNotIn("Due Later", output.getvalue())

            output = io.StringIO()
            with redirect_stdout(output):
                result = show_upcoming(database, include_submitted=True)
            self.assertEqual(result, 0)
            self.assertIn("Due Soon", output.getvalue())
            self.assertIn("Already Submitted", output.getvalue())

    def test_history_shows_grade_changes_between_syncs(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            data = {
                "scraped_at": "2026-01-01T00:00:00+00:00",
                "source": "Canvas authenticated API",
                "students": [{
                    "student": {"id": 7, "name": "Test Student"},
                    "courses": [{
                        "course": {
                            "id": 11,
                            "name": "Test Course",
                            "enrollments": [{"role": "ObserverEnrollment", "enrollment_state": "active"}],
                        },
                        "data_status": "available",
                        "assignments": [{"id": 101, "name": "Quiz", "points_possible": 10}],
                        "submissions": [{
                            "id": 201,
                            "assignment_id": 101,
                            "score": 5,
                            "grade": "5",
                            "graded_at": "2026-01-01T00:00:00Z",
                        }],
                    }],
                }],
            }
            store_observed_data(data, database)
            data["scraped_at"] = "2026-01-02T00:00:00+00:00"
            data["students"][0]["courses"][0]["submissions"][0]["score"] = 8
            data["students"][0]["courses"][0]["submissions"][0]["grade"] = "8"
            store_observed_data(data, database)

            output = io.StringIO()
            with redirect_stdout(output):
                result = show_history(database)

            self.assertEqual(result, 0)
            self.assertIn("Recent syncs", output.getvalue())
            self.assertIn("Recent grade/submission changes", output.getvalue())
            self.assertIn("grade 5/10 → 8/10", output.getvalue())


class AlertTagTests(unittest.TestCase):
    def test_alert_tags_encode_two_letters_then_more(self):
        self.assertEqual([alert_tag(0), alert_tag(25), alert_tag(26), alert_tag(675), alert_tag(676)],
                         ["AA", "AZ", "BA", "ZZ", "AAA"])

    def test_mint_tags_stores_one_map_per_sync_run(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data(ALERT_ASSIGNMENTS), database)

            tags = mint_tags(database)
            self.assertEqual(list(tags), ["AA", "AB"])
            self.assertEqual(tags["AA"]["assignment"], "Low Score")
            self.assertEqual(tags["AB"]["assignment"], "Missing Work")
            self.assertEqual(tags["AA"]["scrape_run_id"], latest_run_id(database))

            data = alert_sync_data(ALERT_ASSIGNMENTS)
            data["scraped_at"] = "2026-01-02T00:00:00+00:00"
            store_observed_data(data, database)
            self.assertEqual(latest_run_id(database), 2)
            self.assertEqual(stored_tag_map(database), {})
            self.assertEqual(list(mint_tags(database)), ["AA", "AB"])
            self.assertEqual(len(stored_tag_map(database)), 2)


class AlertTextReportTests(unittest.TestCase):
    def test_text_alerts_show_one_tag_per_row(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data(ALERT_ASSIGNMENTS), database)

            output = io.StringIO()
            with redirect_stdout(output):
                result = show_alerts(database)

            self.assertEqual(result, 0)
            lines = [line for line in output.getvalue().splitlines() if "Test Student" in line]
            self.assertTrue(lines[0].startswith("[AA]"), lines[0])
            self.assertTrue(lines[1].startswith("[AB]"), lines[1])
            self.assertIn("Low Score", lines[0])

    def test_text_alerts_keep_tags_when_filtered_to_one_student(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            first = alert_sync_data(ALERT_ASSIGNMENTS, student_id=7, student_name="Alpha Student")
            second = alert_sync_data(
                [{"id": 301, "name": "Second Student Work", "points_possible": 10,
                  "due_at": "2026-10-12T00:00:00Z"}],
                student_id=8, student_name="Zed Student", course_id=12, course_name="Other Course")
            first["students"].extend(second["students"])
            store_observed_data(first, database)

            output = io.StringIO()
            with redirect_stdout(output):
                result = show_alerts(database, student_filter="Zed")

            self.assertEqual(result, 0)
            self.assertIn("[AC]", output.getvalue())
            self.assertIn("Second Student Work", output.getvalue())
            self.assertNotIn("Low Score", output.getvalue())


class AlertHtmlReportTests(unittest.TestCase):
    def render(self, database, **kwargs):
        output = io.StringIO()
        with redirect_stdout(output):
            result = show_alerts(database, output_format="html", **kwargs)
        self.assertEqual(result, 0)
        return output.getvalue()

    def test_html_alerts_link_https_assignment_urls(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data([
                {"id": 101, "name": "Low Score", "points_possible": 10, "due_at": "2026-10-10T00:00:00Z",
                 "html_url": "https://example.instructure.com/courses/11/assignments/101"},
            ]), database)

            html = self.render(database)
            self.assertIn('<a href="https://example.instructure.com/courses/11/assignments/101">Low Score</a>', html)

    def test_html_alerts_escape_text_and_skip_unsafe_urls(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data([
                {"id": 101, "name": "<script>alert(1)</script>", "points_possible": 10,
                 "due_at": "2026-10-10T00:00:00Z", "html_url": "javascript:alert(1)"},
                {"id": 102, "name": "No Link", "points_possible": 10, "due_at": "2026-10-11T00:00:00Z"},
            ]), database)

            html = self.render(database)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
            self.assertNotIn("javascript:", html)
            self.assertNotIn('href=""', html)
            self.assertIn("No Link", html)

    def test_html_alerts_empty_result_is_complete_document(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data([
                {"id": 101, "name": "Great Work", "points_possible": 10, "due_at": "2026-10-10T00:00:00Z"},
            ], submissions=[{"id": 201, "assignment_id": 101, "score": 10, "grade": "10",
                             "graded_at": "2026-10-10T00:00:00Z"}]), database)

            html = self.render(database)
            self.assertTrue(html.startswith("<!DOCTYPE html>"), html[:40])
            self.assertIn("No assignments below 90%", html)
            self.assertIn("</html>", html)


class AlertHideTests(unittest.TestCase):
    def test_expand_tag_specs_supports_ranges_and_rejects_reversed_ones(self):
        self.assertEqual(expand_tag_specs(["AA-AC", "AZ"]), ["AA", "AB", "AC", "AZ"])
        with self.assertRaises(ValueError):
            expand_tag_specs(["AC-AA"])

    def test_hide_by_tag_removes_rows_and_unhide_restores_them(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data(ALERT_ASSIGNMENTS), database)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(show_alerts(database), 0)
                self.assertEqual(hide_assignments(database, ["AA"], assume_yes=True), 0)
            self.assertIn("Hid 1 assignment", output.getvalue())

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(show_alerts(database), 0)
            self.assertNotIn("Low Score", output.getvalue())
            self.assertIn("Missing Work", output.getvalue())

            data = alert_sync_data(ALERT_ASSIGNMENTS)
            data["scraped_at"] = "2026-01-02T00:00:00+00:00"
            store_observed_data(data, database)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(show_alerts(database), 0)
            self.assertNotIn("Low Score", output.getvalue())

            with redirect_stdout(io.StringIO()):
                self.assertEqual(unhide_assignments(database, ["AA"]), 0)
                self.assertEqual(show_alerts(database), 0)
                output = io.StringIO()

            with redirect_stdout(output):
                self.assertEqual(show_alerts(database), 0)
            self.assertIn("Low Score", output.getvalue())

    def test_hide_refuses_when_latest_sync_has_no_tag_map(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data(ALERT_ASSIGNMENTS), database)

            output = io.StringIO()
            with redirect_stdout(output), redirect_stderr(output):
                result = hide_assignments(database, ["AA"], assume_yes=True)

            self.assertEqual(result, 2)
            self.assertIn("Run `canvas alerts`", output.getvalue())

    def test_show_hidden_lists_hidden_rows_with_tags(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data(ALERT_ASSIGNMENTS), database)

            with redirect_stdout(io.StringIO()):
                show_alerts(database)
                hide_assignments(database, ["AA"], assume_yes=True)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(show_alerts(database, hidden_filter="hidden"), 0)
            self.assertIn("[AA]", output.getvalue())
            self.assertIn("Low Score", output.getvalue())
            self.assertNotIn("Missing Work", output.getvalue())


class AlertZeroPointTests(unittest.TestCase):
    ASSIGNMENTS = [
        {"id": 101, "name": "Zero Points", "points_possible": 0, "due_at": "2026-10-09T00:00:00Z"},
        {"id": 102, "name": "Real Work", "points_possible": 20, "due_at": "2026-10-10T00:00:00Z"},
    ]

    def test_zero_point_assignments_are_excluded_by_default(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data(self.ASSIGNMENTS), database)

            output = io.StringIO()
            with redirect_stdout(output):
                result = show_alerts(database)

            self.assertEqual(result, 0)
            self.assertIn("Real Work", output.getvalue())
            self.assertNotIn("Zero Points", output.getvalue())
            self.assertIn("Excluded 1 assignment worth 0 points", output.getvalue())
            self.assertIn("[AB]", output.getvalue())

    def test_include_zero_points_restores_them(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data(self.ASSIGNMENTS), database)

            output = io.StringIO()
            with redirect_stdout(output):
                result = show_alerts(database, include_zero_points=True)

            self.assertEqual(result, 0)
            self.assertIn("Zero Points", output.getvalue())
            self.assertIn("[AA]", output.getvalue())
            self.assertNotIn("Excluded", output.getvalue())

    def test_null_point_assignments_are_still_reported(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data([
                {"id": 103, "name": "Reading Assignment", "points_possible": None,
                 "due_at": "2026-10-11T00:00:00Z"},
            ]), database)

            output = io.StringIO()
            with redirect_stdout(output):
                result = show_alerts(database)

            self.assertEqual(result, 0)
            self.assertIn("Reading Assignment", output.getvalue())
            self.assertNotIn("Excluded", output.getvalue())


class ReviewFixTests(unittest.TestCase):
    def test_tags_come_from_the_default_report_not_the_callers_filters(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data([
                {"id": 101, "name": "In Period", "points_possible": 10, "due_at": "2026-10-10T00:00:00Z"},
                {"id": 102, "name": "Out Of Period", "points_possible": 10, "due_at": "2026-11-05T00:00:00Z"},
            ]), database)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(show_alerts(database), 0)
                self.assertEqual(show_alerts(database, all_periods=True), 0)

            lines = output.getvalue().splitlines()
            in_period = [line for line in lines if "In Period" in line and "Out Of" not in line]
            out_of_period = [line for line in lines if "Out Of Period" in line]
            self.assertTrue(in_period[0].startswith("[AA]"), in_period[0])
            self.assertTrue(in_period[1].startswith("[AA]"), in_period[1])
            self.assertTrue(out_of_period[0].startswith("[--]"), out_of_period[0])

    def test_hidden_assignment_leaving_the_alert_set_can_still_be_unhidden(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data(ALERT_ASSIGNMENTS), database)
            with redirect_stdout(io.StringIO()):
                show_alerts(database)
                self.assertEqual(hide_assignments(database, ["AA"], assume_yes=True), 0)

            graded = alert_sync_data(ALERT_ASSIGNMENTS, submissions=[
                {"id": 201, "assignment_id": 101, "score": 10, "grade": "10",
                 "graded_at": "2026-10-10T00:00:00Z"},
            ])
            graded["scraped_at"] = "2026-01-02T00:00:00+00:00"
            store_observed_data(graded, database)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(show_alerts(database, hidden_filter="hidden"), 0)
            self.assertIn("Low Score", output.getvalue())
            self.assertIn("[AA]", output.getvalue())

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(unhide_assignments(database, ["AA"]), 0)
            self.assertIn("Unhid 1 assignment", output.getvalue())

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(show_alerts(database, hidden_filter="hidden"), 0)
            self.assertNotIn("Low Score", output.getvalue())

    def test_unhide_reports_when_nothing_was_hidden(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data(ALERT_ASSIGNMENTS), database)
            with redirect_stdout(io.StringIO()):
                show_alerts(database)

            output = io.StringIO()
            with redirect_stdout(output), redirect_stderr(output):
                result = unhide_assignments(database, ["AB"])
            self.assertEqual(result, 2)
            self.assertIn("No alert with those tags is hidden", output.getvalue())

    def test_html_report_mentions_excluded_zero_point_assignments(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data([
                {"id": 101, "name": "Zero Points", "points_possible": 0, "due_at": "2026-10-09T00:00:00Z"},
            ]), database)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(show_alerts(database, output_format="html"), 0)
            self.assertIn("Excluded 1 assignment worth 0 points", output.getvalue())

    def test_html_escapes_quotes_in_assignment_urls(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data([
                {"id": 101, "name": "Quoted", "points_possible": 10, "due_at": "2026-10-10T00:00:00Z",
                 "html_url": 'https://example.instructure.com/courses/1/assignments/2?x="onmouseover=alert(1)'},
            ]), database)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(show_alerts(database, output_format="html"), 0)
            self.assertIn("&quot;onmouseover", output.getvalue())
            self.assertNotIn('x="onmouseover', output.getvalue())

    def test_empty_text_report_says_so(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data([
                {"id": 101, "name": "Great Work", "points_possible": 10, "due_at": "2026-10-10T00:00:00Z"},
            ], submissions=[{"id": 201, "assignment_id": 101, "score": 10, "grade": "10",
                             "graded_at": "2026-10-10T00:00:00Z"}]), database)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(show_alerts(database), 0)
            self.assertIn("No assignments below 90% or missing", output.getvalue())

    def test_tag_ranges_reject_single_letter_endpoints(self):
        with self.assertRaises(ValueError):
            expand_tag_specs(["A-C"])


class TaggedAssignmentTests(unittest.TestCase):
    ASSIGNMENT = {
        "id": 101,
        "name": 'Read "Black-Eyed Women"',
        "points_possible": None,
        "due_at": "2026-10-20T16:00:00Z",
        "html_url": "https://example.instructure.com/courses/11/assignments/101",
        "description": "<p>Read <b>pages</b> 3&ndash;5 &amp; take notes</p>",
    }
    SUBMISSION = {
        "id": 201,
        "assignment_id": 101,
        "submission_comments": [{
            "author_id": 9,
            "author_name": "Teacher",
            "comment": "<p>Nice work</p>",
            "created_at": "2026-11-10T00:00:00Z",
        }],
    }

    def seed(self, directory, with_map=True):
        database = Path(directory) / "canvas.sqlite3"
        store_observed_data(alert_sync_data([self.ASSIGNMENT], submissions=[self.SUBMISSION]), database)
        if with_map:
            mint_tags(database)
        return database

    def test_show_tag_prints_details_and_links(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = self.seed(temporary_directory)
            output = io.StringIO()
            with redirect_stdout(output):
                result = show_tagged_assignment(database, "AA")
            text = output.getvalue()
            self.assertEqual(result, 0)
            self.assertIn('Read "Black-Eyed Women"', text)
            self.assertIn("https://example.instructure.com/courses/11/assignments/101", text)
            self.assertIn("Description:", text)
            self.assertIn("Read pages 3–5 & take notes", text)
            self.assertNotIn("<p>", text)
            self.assertNotIn("Nice work", text)

    def test_show_tag_includes_comments_when_asked(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = self.seed(temporary_directory)
            output = io.StringIO()
            with redirect_stdout(output):
                result = show_tagged_assignment(database, "aa", include_comments=True)
            self.assertEqual(result, 0)
            self.assertIn("Teacher", output.getvalue())
            self.assertIn("Nice work", output.getvalue())

    def test_show_tag_reports_unknown_tags(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = self.seed(temporary_directory)
            output = io.StringIO()
            with redirect_stdout(output), redirect_stderr(output):
                result = show_tagged_assignment(database, "ZZ")
            self.assertEqual(result, 2)
            self.assertIn("No alert has tag", output.getvalue())

    def test_show_tag_refuses_when_no_report_has_been_rendered(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = self.seed(temporary_directory, with_map=False)
            output = io.StringIO()
            with redirect_stdout(output), redirect_stderr(output):
                result = show_tagged_assignment(database, "AA")
            self.assertEqual(result, 2)
            self.assertIn("Run `canvas alerts`", output.getvalue())

    def test_show_accepts_a_bare_tag_or_tag_flag(self):
        with mock.patch("sys.argv", ["canvas_query.py", "assignments", "BE"]):
            self.assertEqual(parse_args().tags, ["BE"])
        with mock.patch("sys.argv", ["canvas_query.py", "assignments", "--tag", "be"]):
            self.assertEqual(parse_args().tag, "be")


class UngradedAlertTests(unittest.TestCase):
    ASSIGNMENTS = [
        {"id": 101, "name": "Reading Only", "points_possible": None,
         "due_at": "2026-10-09T00:00:00Z", "grading_type": "not_graded"},
        {"id": 102, "name": "Real Work", "points_possible": 20, "due_at": "2026-10-10T00:00:00Z"},
    ]

    def test_ungraded_assignments_are_excluded_by_default(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data(self.ASSIGNMENTS), database)

            output = io.StringIO()
            with redirect_stdout(output):
                result = show_alerts(database)

            self.assertEqual(result, 0)
            self.assertIn("Real Work", output.getvalue())
            self.assertNotIn("Reading Only", output.getvalue())
            self.assertIn("Excluded 1 ungraded assignment", output.getvalue())
            self.assertIn("[AB]", output.getvalue())

    def test_include_ungraded_restores_them(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data(self.ASSIGNMENTS), database)

            output = io.StringIO()
            with redirect_stdout(output):
                result = show_alerts(database, include_ungraded=True)

            self.assertEqual(result, 0)
            self.assertIn("Reading Only", output.getvalue())
            self.assertNotIn("Excluded 1 ungraded", output.getvalue())

    def test_html_mentions_excluded_ungraded_assignments(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "canvas.sqlite3"
            store_observed_data(alert_sync_data(self.ASSIGNMENTS), database)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(show_alerts(database, output_format="html"), 0)
            self.assertIn("Excluded 1 ungraded assignment", output.getvalue())


if __name__ == "__main__":
    unittest.main()
