#!/usr/bin/env python3
"""Show observed students and courses whose Canvas term is current."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path
import textwrap
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from canvas_periods import (
    assignment_matches_period,
    parse_period_selector,
    select_grading_periods,
    selector_requested,
    students_without_graduation_year,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("view", nargs="?", choices=("all", "students", "classes", "assignments", "comments", "not-submitted", "alerts", "upcoming", "history", "student-set", "hide", "unhide"), default="all",
                        help="Show students, classes, grades, comments, alerts, deadlines, recent history, or hide alerts")
    parser.add_argument("--db", type=Path, default=Path("data/canvas.sqlite3"), help="SQLite database path")
    parser.add_argument("--student", help="Show only a student whose name contains this text")
    parser.add_argument("--graduation-year", type=int, help="Graduation year to save for a student")
    parser.add_argument("--course", help="Course name or ID (required for assignments view)")
    parser.add_argument("--tag", help="Alert tag to show in full, e.g. BE")
    parser.add_argument("--all-periods", "--all-classes", dest="all_periods", action="store_true",
                        help="Include assignments outside the current grading period in show/missing views")
    period_group = parser.add_mutually_exclusive_group()
    period_group.add_argument("--quarter", metavar="YEAR/GRADE-QN",
                              help="Select a school-year or grade-based quarter, e.g. 2020-Q1 or 10th-Q1")
    period_group.add_argument("--semester", metavar="YEAR/GRADE-SN",
                              help="Select two quarters, e.g. 2020-S1 or 10th-S1")
    parser.add_argument("--threshold", type=float, default=90.0, help="Low-grade percentage threshold (default: 90)")
    parser.add_argument("--format", choices=("text", "html"), default="text",
                        help="Alerts output format: text (default) or html")
    parser.add_argument("--days", type=int, default=7, help="Upcoming deadline window in days (default: 7)")
    parser.add_argument("--include-submitted", action="store_true", help="Include assignments already submitted or graded")
    parser.add_argument("--limit", type=int, default=10, help="Number of recent runs/changes to show (default: 10)")
    parser.add_argument("--with-comments", action="store_true", help="Include non-student comments in an assignment view")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today(), metavar="YYYY-MM-DD",
                        help="Date used to determine current terms (default: today)")
    parser.add_argument("--show-hidden", action="store_true", help="Show only alerts that are hidden")
    parser.add_argument("--include-zero-points", action="store_true",
                        help="Include assignments worth 0 points in the alerts report")
    parser.add_argument("--include-ungraded", action="store_true",
                        help="Include assignments Canvas marks as not graded")
    parser.add_argument("tags", nargs="*", help="Alert tags for hide/unhide, e.g. AA or AA-AC")
    parser.add_argument("--yes", action="store_true", help="Hide without asking for confirmation")
    return parser.parse_args()


def term_dates(term: dict) -> tuple[date | None, date | None]:
    def parse(value):
        if not value:
            return None
        try:
            return date.fromisoformat(value[:10])
        except (TypeError, ValueError):
            return None

    return parse(term.get("start_at")), parse(term.get("end_at"))


def estimate_grade_level(graduation_year: int | None, as_of: date | None = None) -> str | None:
    if graduation_year is None:
        return None
    as_of = as_of or date.today()
    school_year_start = as_of.year if as_of.month >= 8 else as_of.year - 1
    grade_number = 13 - (graduation_year - school_year_start)
    if grade_number == 0:
        return "Kindergarten"
    if grade_number < 0:
        return "pre-K or earlier"
    if grade_number > 12:
        return "graduated"
    suffix = "th" if 11 <= grade_number % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(grade_number % 10, "th")
    return f"{grade_number}{suffix} grade"


def student_label(name: str, graduation_year: int | None, as_of: date | None = None) -> str:
    if graduation_year is None:
        return name
    estimated = estimate_grade_level(graduation_year, as_of)
    return f"{name} — Class of {graduation_year}; estimated {estimated}"


def ensure_graduation_year_column(db_path: Path) -> None:
    with sqlite3.connect(db_path) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(students)")}
        if "graduation_year" not in columns:
            connection.execute("ALTER TABLE students ADD COLUMN graduation_year INTEGER")
    os.chmod(db_path, 0o600)


def alert_tag(index: int) -> str:
    """Encode a zero-based alert position as AA..ZZ, then AAA, and so on."""
    if index < 0:
        raise ValueError("Alert tag index must not be negative.")
    length = 2
    remaining = index
    while remaining >= 26 ** length:
        remaining -= 26 ** length
        length += 1
    letters = []
    for _ in range(length):
        letters.append(chr(ord("A") + remaining % 26))
        remaining //= 26
    return "".join(reversed(letters))


def ensure_annotation_tables(db_path: Path) -> None:
    """Create the tables that store local annotations about Canvas data."""
    connection = sqlite3.connect(db_path)
    try:
        with connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS alert_tags (
                    scrape_run_id INTEGER NOT NULL,
                    tag TEXT NOT NULL,
                    student_id INTEGER NOT NULL,
                    course_id INTEGER NOT NULL,
                    assignment_id INTEGER NOT NULL,
                    student_name TEXT,
                    course_name TEXT,
                    assignment_name TEXT,
                    PRIMARY KEY (scrape_run_id, tag)
                );
                CREATE INDEX IF NOT EXISTS idx_alert_tags_assignment
                    ON alert_tags(scrape_run_id, student_id, course_id, assignment_id);
                CREATE TABLE IF NOT EXISTS hidden_assignments (
                    student_id INTEGER NOT NULL,
                    course_id INTEGER NOT NULL,
                    assignment_id INTEGER NOT NULL,
                    tag TEXT,
                    student_name TEXT,
                    course_name TEXT,
                    assignment_name TEXT,
                    hidden_at TEXT NOT NULL,
                    PRIMARY KEY (student_id, course_id, assignment_id)
                );
            """)
        hidden_columns = {row[1] for row in connection.execute("PRAGMA table_info(hidden_assignments)")}
        if "tag" not in hidden_columns:
            connection.execute("ALTER TABLE hidden_assignments ADD COLUMN tag TEXT")
    finally:
        connection.close()
    os.chmod(db_path, 0o600)


def latest_run_id(db_path: Path) -> int | None:
    connection = sqlite3.connect(db_path)
    try:
        row = connection.execute("SELECT MAX(id) FROM scrape_runs").fetchone()
    finally:
        connection.close()
    return row[0] if row and row[0] is not None else None


def alert_rows(
    db_path: Path,
    student_filter: str | None = None,
    threshold: float = 90.0,
    all_periods: bool = False,
    period_selector: dict | None = None,
    hidden_filter: str = "visible",
    include_zero_points: bool = False,
    include_ungraded: bool = False,
) -> list[sqlite3.Row]:
    """Run the alerts query and return its rows."""
    sql = (Path(__file__).parent / "queries" / "below_threshold_or_missing.sql").read_text(encoding="utf-8")
    selector = period_selector or parse_period_selector(None, None)
    connection = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        return connection.execute(sql, {
            "student": student_filter,
            "threshold": threshold,
            "all_periods": int(all_periods),
            "hidden_filter": hidden_filter,
            "include_zero_points": int(include_zero_points),
            "include_ungraded": int(include_ungraded),
            **selector,
        }).fetchall()
    finally:
        connection.close()


def stored_tag_map(db_path: Path) -> dict[str, sqlite3.Row]:
    """Return the tag map stored for the latest sync run, if it has one."""
    run_id = latest_run_id(db_path)
    if run_id is None:
        return {}
    connection = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute("""
            SELECT tag, scrape_run_id, student_id, course_id, assignment_id,
                   student_name AS student, course_name AS course, assignment_name AS assignment
            FROM alert_tags
            WHERE scrape_run_id = ?
            ORDER BY tag
        """, (run_id,)).fetchall()
    finally:
        connection.close()
    return {row["tag"]: row for row in rows}


def mint_tags(db_path: Path) -> dict[str, sqlite3.Row]:
    """Tag the latest sync's standard alert report, store the map, and return it.

    The tag set is always the default report (90% threshold, current grading
    period, all hidden and zero-point rows included) so that flags such as
    ``--all-periods`` or ``--threshold`` never renumber a tag.
    """
    ensure_annotation_tables(db_path)
    run_id = latest_run_id(db_path)
    rows = alert_rows(db_path, None, 90.0, False, parse_period_selector(None, None),
                      hidden_filter="all", include_zero_points=True, include_ungraded=True)
    tags = {alert_tag(index): dict(row, scrape_run_id=run_id)
            for index, row in enumerate(rows)}
    connection = sqlite3.connect(db_path)
    try:
        with connection:
            connection.execute("DELETE FROM alert_tags WHERE scrape_run_id = ?", (run_id,))
            connection.executemany("""
                INSERT OR REPLACE INTO alert_tags (
                    scrape_run_id, tag, student_id, course_id, assignment_id,
                    student_name, course_name, assignment_name
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, [
                (run_id, tag, row["student_id"], row["course_id"], row["assignment_id"],
                 row["student"], row["course"], row["assignment"])
                for tag, row in tags.items()
            ])
    finally:
        connection.close()
    os.chmod(db_path, 0o600)
    return tags


def set_student_graduation_year(db_path: Path, student_query: str, graduation_year: int) -> int:
    if not 1900 <= graduation_year <= 2200:
        print("Graduation year must be between 1900 and 2200.", file=sys.stderr)
        return 2
    try:
        ensure_graduation_year_column(db_path)
        connection = sqlite3.connect(db_path)
    except (sqlite3.Error, OSError) as exc:
        print(f"Could not open database: {exc}", file=sys.stderr)
        return 1
    try:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(students)")}
        if "graduation_year" not in columns:
            connection.execute("ALTER TABLE students ADD COLUMN graduation_year INTEGER")
        matches = connection.execute(
            "SELECT id, name FROM students WHERE lower(name) LIKE ? ORDER BY name",
            (f"%{student_query.casefold()}%",),
        ).fetchall()
        if not matches:
            print(f"No student matched {student_query!r} in the database.")
            return 0
        if len(matches) > 1:
            print("Student name is ambiguous; use a more specific --student value:")
            for _, name in matches:
                print(f"  • {name}")
            return 2
        student_id, name = matches[0]
        with connection:
            connection.execute("UPDATE students SET graduation_year=? WHERE id=?", (graduation_year, student_id))
        connection.close()
        print(f"Set {name}'s graduation year to {graduation_year}.")
        return 0
    except sqlite3.Error as exc:
        print(f"Could not save graduation year: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            connection.close()
            if db_path.exists():
                db_path.chmod(0o600)
        except (sqlite3.Error, OSError):
            pass


def period_scope(selector: dict, all_periods: bool) -> str:
    if all_periods:
        return "all stored periods"
    grade_level = selector.get("grade_level")
    if grade_level is not None:
        if selector.get("quarter_number") is not None:
            return f"{selector['grade_label']}-Q{selector['quarter_number']} (per student's graduation year)"
        return f"{selector['grade_label']}-S{selector['semester_number']} (per student's graduation year)"
    year = selector.get("academic_year")
    if year is None:
        return "current quarter"
    if selector.get("quarter_number") is not None:
        return f"{year}-Q{selector['quarter_number']}"
    return f"{year}-S{selector['semester_number']}"


def warn_unconfigured_students(names: list[str]) -> None:
    if names:
        joined = ", ".join(names)
        print(f"\nSkipped students without a saved graduation year: {joined}.")
        print("Set one with `canvas student set --student NAME --graduation-year YYYY`.")


def teacher_comments(submission: dict, student_id: int) -> list[dict]:
    """Return non-student-authored comments attached to a submission."""
    result = []
    student_author_id = submission.get("user_id", student_id)
    for comment in submission.get("submission_comments") or []:
        if not isinstance(comment, dict):
            continue
        author_id = comment.get("author_id")
        if author_id is not None and str(author_id) == str(student_author_id):
            continue
        text = html.unescape(str(comment.get("comment") or "")).strip()
        text = re.sub(r"<[^>]*>", "", text).strip()
        if text:
            result.append({
                "author": comment.get("author_name") or "Author not identified",
                "created_at": comment.get("created_at"),
                "text": text,
                "attachments": comment.get("attachments") or [],
            })
    return result


def show_tagged_assignment(db_path: Path, tag: str, include_comments: bool = False) -> int:
    """Show the details of the alert with the given tag."""
    wanted = (tag or "").strip().upper()
    if not wanted:
        print("Name an alert tag, e.g. canvas show BE.", file=sys.stderr)
        return 2
    try:
        ensure_annotation_tables(db_path)
        tags = stored_tag_map(db_path)
    except (sqlite3.Error, OSError) as exc:
        print(f"Could not read alert tags: {exc}", file=sys.stderr)
        return 1
    if not tags:
        print("Tags refresh with each sync and the latest sync has no tagged alert report yet. "
              "Run `canvas alerts` to see the current tags.", file=sys.stderr)
        return 2
    item = tags.get(wanted)
    if item is None:
        print(f"No alert has tag {wanted}. Run `canvas alerts` to see the current tags.", file=sys.stderr)
        return 2

    connection = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        assignment = connection.execute("""
            SELECT a.name, a.points_possible, a.due_at, a.raw_json
            FROM assignments AS a
            WHERE a.student_id = ? AND a.course_id = ? AND a.assignment_id = ?
              AND a.scrape_run_id = (
                SELECT MAX(latest.scrape_run_id) FROM course_scrapes AS latest
                WHERE latest.student_id = a.student_id AND latest.course_id = a.course_id
              )
        """, (item["student_id"], item["course_id"], item["assignment_id"])).fetchone()
        submission = connection.execute("""
            SELECT score, grade, submitted_at, graded_at, workflow_state, raw_json
            FROM submissions
            WHERE student_id = ? AND course_id = ? AND assignment_id = ?
              AND scrape_run_id = (
                SELECT MAX(latest.scrape_run_id) FROM course_scrapes AS latest
                WHERE latest.student_id = submissions.student_id
                  AND latest.course_id = submissions.course_id
              )
            LIMIT 1
        """, (item["student_id"], item["course_id"], item["assignment_id"])).fetchone()
        period = connection.execute("""
            SELECT gp.title
            FROM grading_periods AS gp
            JOIN enrollments AS e
              ON e.scrape_run_id = gp.scrape_run_id AND e.student_id = gp.student_id
             AND e.course_id = gp.course_id
            WHERE gp.student_id = ? AND gp.course_id = ?
              AND gp.scrape_run_id = (
                SELECT MAX(latest.scrape_run_id) FROM course_scrapes AS latest
                WHERE latest.student_id = gp.student_id AND latest.course_id = gp.course_id
              )
              AND gp.grading_period_id = CAST(json_extract(e.raw_json, '$.current_grading_period_id') AS INTEGER)
            LIMIT 1
        """, (item["student_id"], item["course_id"])).fetchone()
    except sqlite3.Error as exc:
        print(f"Could not read the assignment: {exc}", file=sys.stderr)
        return 1
    finally:
        connection.close()

    assignment_data = json.loads(assignment["raw_json"] or "{}") if assignment else {}
    submission_data = json.loads(submission["raw_json"] or "{}") if submission else {}
    name = assignment["name"] if assignment else item["assignment"]

    print(f"[{wanted}] {name}")
    print(f"  Student: {item['student']}")
    print(f"  Course:  {item['course']}")
    if period and period["title"]:
        print(f"  Period:  {period['title']}")
    print(f"  Due:     {format_due(assignment['due_at'] if assignment else None)}")
    if assignment and assignment["points_possible"] is not None:
        print(f"  Points:  {assignment['points_possible']:g}")
    else:
        print("  Points:  —")
    print(f"  Score:   {describe_score(submission, assignment)}")
    print(f"  Status:  {describe_status(submission, assignment)}")
    url = safe_https_url(assignment_data.get("html_url"))
    print(f"  Canvas:  {url or '—'}")

    description = plain_text(assignment_data.get("description"))
    if description:
        print("\nDescription:")
        for line in textwrap.wrap(description, width=88):
            print(f"  {line}")

    if include_comments:
        comments = teacher_comments(submission_data, item["student_id"])
        print("\nComments:")
        if not comments:
            print("  (none)")
        for comment in comments:
            created = (comment.get("created_at") or "")[:10] or "date unknown"
            print(f"  {created} {comment['author']}: {comment['text']}")
    return 0


def plain_text(value) -> str:
    """Convert a Canvas HTML fragment to readable plain text."""
    if not value:
        return ""
    text = html.unescape(str(value))
    text = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]*>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def describe_score(submission, assignment) -> str:
    if submission is None:
        return "—"
    score = submission["score"]
    points = assignment["points_possible"] if assignment else None
    if score is not None:
        return f"{score:g}/{points:g}" if points is not None else f"{score:g}"
    return submission["grade"] or "—"


def describe_missing(submission, assignment) -> str:
    if submission is not None and submission["submitted_at"]:
        return "Submitted"
    due = assignment["due_at"] if assignment else None
    if due and due < datetime.now(timezone.utc).isoformat():
        return "Missing"
    return "Not submitted"


def describe_status(submission, assignment) -> str:
    state = (submission["workflow_state"] or "").lower() if submission else ""
    labels = {
        "graded": "Graded",
        "submitted": "Submitted",
        "pending_review": "Submitted, awaiting review",
        "unsubmitted": "Not submitted",
    }
    return labels.get(state) or describe_missing(submission, assignment)


def format_due(value: str | None) -> str:
    """Show a Canvas due date in local time, e.g. 2026-10-20 09:00 PDT."""
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    local = parsed.astimezone()
    return local.strftime("%Y-%m-%d %H:%M %Z")


def show_assignments(db_path: Path, student_query: str, course_query: str,
                     all_periods: bool = False, include_comments: bool = False,
                     period_selector: dict | None = None) -> int:
    connection = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        student_matches = connection.execute(
            "SELECT id, name, graduation_year FROM students WHERE lower(name) LIKE ? ORDER BY name",
            (f"%{student_query.casefold()}%",),
        ).fetchall()
        if not student_matches:
            print(f"No student matched {student_query!r}.")
            return 0
        if len(student_matches) > 1:
            print("Student name is ambiguous; use a more specific --student value:")
            for student in student_matches:
                print(f"  • {student['name']}")
            return 2
        student = student_matches[0]
        courses = connection.execute("""
            SELECT cs.course_id, cs.scrape_run_id, cs.data_status, cs.raw_course_json,
                   c.name AS course_name
            FROM course_scrapes AS cs
            JOIN courses AS c ON c.id = cs.course_id
            WHERE cs.student_id = ?
              AND cs.scrape_run_id = (
                SELECT MAX(latest.scrape_run_id)
                FROM course_scrapes AS latest
                WHERE latest.student_id = cs.student_id
              )
            ORDER BY c.name
        """, (student["id"],)).fetchall()

        query = course_query.casefold()
        matches = [course for course in courses if str(course["course_id"]) == course_query]
        if not matches:
            matches = [course for course in courses if query in (course["course_name"] or "").casefold()]
        if not matches:
            print(f"No course matched {course_query!r} for {student['name']}.")
            print("Available courses:")
            for course in courses:
                label = course["course_name"] or f"Course {course['course_id']}"
                print(f"  • {label}")
            return 0

        for course in matches:
            course_id = course["course_id"]
            run_id = course["scrape_run_id"]
            metadata = json.loads(course["raw_course_json"] or "{}")
            term = metadata.get("term") or {}
            term_label = f" — {term['name']}" if term.get("name") else ""
            course_name = course["course_name"] or f"Course {course_id}"
            enrollment = connection.execute("""
                SELECT raw_json FROM enrollments
                WHERE scrape_run_id=? AND student_id=? AND course_id=? AND enrollment_state='active'
                LIMIT 1
            """, (run_id, student["id"], course_id)).fetchone()
            enrollment_data = json.loads(enrollment["raw_json"] or "{}") if enrollment else {}
            period_rows = connection.execute("""
                SELECT grading_period_id AS id, title, start_at, end_at FROM grading_periods
                WHERE scrape_run_id=? AND student_id=? AND course_id=?
            """, (run_id, student["id"], course_id)).fetchall()
            selector = period_selector or parse_period_selector(None, None)
            periods = select_grading_periods(
                period_rows, metadata, enrollment_data.get("current_grading_period_id"), selector,
                student["graduation_year"],
            )
            period_label = ""
            if all_periods:
                period_label = " — all stored periods"
            elif periods:
                label = ", ".join(period["title"] for period in periods)
                period_label = f" — {label} ({(periods[0]['start_at'] or '')[:10]} to {(periods[-1]['end_at'] or '')[:10]})"
            print(f"\n{student['name']} — {course_name}{term_label}{period_label}")
            if course["data_status"] == "partial":
                print("  Note: Canvas provided partial data for this course.")

            if not all_periods and not periods:
                if selector.get("grade_level") is not None and student["graduation_year"] is None:
                    print("  Cannot resolve grade-level period; set this student's graduation year first.")
                else:
                    print("  Requested Canvas grading period is unavailable. Run `canvas sync` to refresh or select another period.")
                continue

            assignment_sql = """
                SELECT a.assignment_id, a.name, a.points_possible, a.due_at, a.raw_json AS assignment_json,
                       sub.score, sub.grade, sub.submitted_at, sub.graded_at,
                       sub.raw_json AS submission_json
                FROM assignments AS a
                LEFT JOIN submissions AS sub
                  ON sub.scrape_run_id = a.scrape_run_id
                 AND sub.student_id = a.student_id
                 AND sub.course_id = a.course_id
                 AND sub.assignment_id = a.assignment_id
                WHERE a.scrape_run_id = ? AND a.student_id = ? AND a.course_id = ?
            """
            params = [run_id, student["id"], course_id]
            assignment_sql += " ORDER BY CASE WHEN a.due_at IS NULL THEN 1 ELSE 0 END, a.due_at, a.name"
            rows = connection.execute(assignment_sql, params).fetchall()
            if not all_periods:
                rows = [
                    row for row in rows
                    if assignment_matches_period(
                        json.loads(row["assignment_json"] or "{}"),
                        json.loads(row["submission_json"] or "{}"),
                        periods,
                    )
                ]
            if not rows:
                print("  No assignment records were stored for this course.")
                continue

            print(f"  {'ASSIGNMENT':48} {'GRADE':16} {'DUE':12} STATUS")
            print(f"  {'-' * 48} {'-' * 16} {'-' * 12} {'-' * 14}")
            for assignment in rows:
                submission = json.loads(assignment["submission_json"] or "{}")
                if submission.get("excused"):
                    grade_label = "Excused"
                elif assignment["score"] is None:
                    grade_label = assignment["grade"] or "Not graded"
                else:
                    score = f"{assignment['score']:g}"
                    points = assignment["points_possible"]
                    grade_label = f"{score}/{points:g}" if points is not None else score
                    if assignment["grade"] and assignment["grade"] != score:
                        grade_label += f" ({assignment['grade']})"
                if submission.get("missing"):
                    status = "Missing"
                elif submission.get("late"):
                    status = "Late"
                elif (
                    assignment["score"] is not None
                    or assignment["grade"] is not None
                    or assignment["graded_at"] is not None
                ):
                    status = "Graded"
                elif assignment["submitted_at"]:
                    status = "Submitted"
                else:
                    status = "Not submitted"
                name = (assignment["name"] or f"Assignment {assignment['assignment_id']}")[:48]
                due = (assignment["due_at"] or "")[:10] or "—"
                print(f"  {name:48} {grade_label:16} {due:12} {status}")
                if include_comments:
                    for comment in teacher_comments(submission, student["id"]):
                        comment_time = _format_history_time(comment["created_at"]) if comment["created_at"] else "date unknown"
                        body = textwrap.fill(comment["text"], width=96, initial_indent="      ", subsequent_indent="      ")
                        print(f"      {comment['author']} ({comment_time}):\n{body}")
                        if comment["attachments"]:
                            print(f"      [comment attachment(s): {len(comment['attachments'])}]")
        return 0
    except sqlite3.Error as exc:
        print(f"Could not query database: {exc}", file=sys.stderr)
        return 1
    finally:
        connection.close()


def show_comments(db_path: Path, student_filter: str | None = None, course_filter: str | None = None,
                  all_periods: bool = False, period_selector: dict | None = None) -> int:
    try:
        connection = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        print(f"Could not open database: {exc}", file=sys.stderr)
        return 1

    try:
        rows = connection.execute("""
            WITH latest AS (
                SELECT student_id, course_id, MAX(scrape_run_id) AS run_id
                FROM course_scrapes GROUP BY student_id, course_id
            )
            SELECT s.id AS student_id, s.name AS student, s.graduation_year, cs.course_id,
                   COALESCE(c.name, 'Course ' || cs.course_id) AS course,
                   a.assignment_id, a.name AS assignment, a.raw_json AS assignment_json,
                   cs.raw_course_json AS course_json, e.raw_json AS enrollment_json,
            (SELECT json_group_array(json_object('id', p.grading_period_id, 'title', p.title,
                              'start_at', p.start_at, 'end_at', p.end_at))
                    FROM grading_periods AS p
                    WHERE p.scrape_run_id=cs.scrape_run_id AND p.student_id=cs.student_id
                      AND p.course_id=cs.course_id) AS periods_json,
                   sub.raw_json AS submission_json
            FROM latest l
            JOIN course_scrapes cs
              ON cs.student_id=l.student_id AND cs.course_id=l.course_id AND cs.scrape_run_id=l.run_id
            JOIN students s ON s.id=cs.student_id
            LEFT JOIN courses c ON c.id=cs.course_id
            JOIN enrollments e
              ON e.scrape_run_id=cs.scrape_run_id AND e.student_id=cs.student_id AND e.course_id=cs.course_id
            JOIN assignments a
              ON a.scrape_run_id=cs.scrape_run_id AND a.student_id=cs.student_id AND a.course_id=cs.course_id
            JOIN submissions sub
              ON sub.scrape_run_id=a.scrape_run_id AND sub.student_id=a.student_id
             AND sub.course_id=a.course_id AND sub.assignment_id=a.assignment_id
            WHERE e.enrollment_state='active'
              AND (:student IS NULL OR lower(s.name) LIKE '%' || lower(:student) || '%')
              AND (:course IS NULL OR lower(c.name) LIKE '%' || lower(:course) || '%')
            ORDER BY s.name, c.name, a.name
        """, {"student": student_filter, "course": course_filter}).fetchall()
    except sqlite3.Error as exc:
        print(f"Could not query assignment comments: {exc}", file=sys.stderr)
        return 1
    finally:
        connection.close()

    comments = []
    selector = period_selector or parse_period_selector(None, None)
    missing_year_students = set()
    for row in rows:
        assignment = json.loads(row["assignment_json"] or "{}")
        submission = json.loads(row["submission_json"] or "{}")
        enrollment = json.loads(row["enrollment_json"] or "{}")
        course_data = json.loads(row["course_json"] or "{}")
        if selector.get("grade_level") is not None and row["graduation_year"] is None:
            missing_year_students.add(row["student"])
        periods = select_grading_periods(
            json.loads(row["periods_json"] or "[]"), course_data,
            enrollment.get("current_grading_period_id"), selector, row["graduation_year"],
        )
        if not all_periods and not assignment_matches_period(assignment, submission, periods):
            continue
        for comment in teacher_comments(submission, row["student_id"]):
            comments.append((row, comment))

    scope = period_scope(selector, all_periods)
    if not comments:
        print(f"No non-student assignment comments found in the {scope}.")
        if missing_year_students:
            print(f"Skipped {len(missing_year_students)} student(s) without a saved graduation year.")
        return 0
    print(f"Assignment comments in the {scope}: {len(comments)}")
    for row, comment in comments:
        assignment_name = row["assignment"] or f"Assignment {row['assignment_id']}"
        comment_time = _format_history_time(comment["created_at"]) if comment["created_at"] else "date unknown"
        print(f"\n{row['student']} — {row['course']} — {assignment_name}")
        print(f"  {comment['author']} · {comment_time}")
        print(textwrap.fill(comment["text"], width=96, initial_indent="  ", subsequent_indent="  "))
        if comment["attachments"]:
            print(f"  [comment attachment(s): {len(comment['attachments'])}]")
    if missing_year_students:
        print(f"\nSkipped {len(missing_year_students)} student(s) without a saved graduation year.")
    return 0


def show_not_submitted(db_path: Path, student_filter: str | None = None, all_periods: bool = False,
                       period_selector: dict | None = None) -> int:
    query_path = Path(__file__).parent / "queries" / "not_submitted.sql"
    try:
        sql = query_path.read_text(encoding="utf-8")
        connection = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
    except (OSError, sqlite3.Error) as exc:
        print(f"Could not open not-submitted query/database: {exc}", file=sys.stderr)
        return 1

    try:
        selector = period_selector or parse_period_selector(None, None)
        params = {"student": student_filter, "all_periods": int(all_periods), **selector}
        rows = connection.execute(sql, params).fetchall()
        partial_query = """
            WITH latest_course_runs AS (
                SELECT student_id, course_id, MAX(scrape_run_id) AS scrape_run_id
                FROM course_scrapes GROUP BY student_id, course_id
            )
            SELECT COUNT(*) FROM latest_course_runs AS latest
            JOIN course_scrapes AS cs
              ON cs.scrape_run_id=latest.scrape_run_id
             AND cs.student_id=latest.student_id AND cs.course_id=latest.course_id
            JOIN students AS s ON s.id=cs.student_id
            JOIN enrollments AS e
              ON e.scrape_run_id=cs.scrape_run_id
             AND e.student_id=cs.student_id AND e.course_id=cs.course_id
            LEFT JOIN grading_periods AS gp
              ON gp.scrape_run_id=e.scrape_run_id
             AND gp.student_id=e.student_id AND gp.course_id=e.course_id
             AND gp.grading_period_id=CAST(json_extract(e.raw_json, '$.current_grading_period_id') AS INTEGER)
            WHERE cs.data_status='partial'
              AND e.enrollment_state='active'
              AND (:all_periods=1 OR gp.grading_period_id IS NOT NULL)
              AND (:student IS NULL OR lower(s.name) LIKE '%' || lower(:student) || '%')
        """
        partial_count = connection.execute(partial_query, params).fetchone()[0]
    except sqlite3.Error as exc:
        print(f"Could not query not-submitted assignments: {exc}", file=sys.stderr)
        return 1
    finally:
        connection.close()

    if not rows:
        scope = period_scope(selector, all_periods)
        print(f"No not-submitted assignments found in {scope}.")
    else:
        scope = period_scope(selector, all_periods)
        print(f"Not-submitted assignments in {scope}: {len(rows)}")
        print(f"{'STUDENT':24} {'COURSE':36} {'ASSIGNMENT':42} {'DUE':12} STATUS")
        print(f"{'-' * 24} {'-' * 36} {'-' * 42} {'-' * 12} {'-' * 14}")
        for row in rows:
            student = (row["student"] or "")[:24]
            course = (row["course"] or "")[:36]
            assignment = (row["assignment"] or "")[:42]
            due = (row["due_at"] or "")[:10] or "—"
            status = row["due_status"]
            if row["data_status"] == "partial":
                status += "*"
            print(f"{student:24} {course:36} {assignment:42} {due:12} {status}")
    if partial_count:
        print(
            f"\nNote: {partial_count} latest course record(s) have partial Canvas data; "
            "assignments hidden from the signed-in account cannot appear in this result."
        )
    if selector.get("grade_level") is not None:
        warn_unconfigured_students(students_without_graduation_year(db_path, student_filter))
    return 0


def safe_https_url(value: str | None) -> str | None:
    """Return the URL only when it is an absolute HTTPS link."""
    if not value:
        return None
    try:
        parsed = urlparse(value)
    except ValueError:
        return None
    if parsed.scheme != "https" or not parsed.netloc:
        return None
    return value


def exclusion_notes(excluded_zero_points: int, excluded_ungraded: int) -> list[str]:
    """Human-readable lines explaining rows the alerts filters left out."""
    notes = []
    if excluded_zero_points:
        label = "assignment" if excluded_zero_points == 1 else "assignments"
        notes.append(f"Excluded {excluded_zero_points} {label} worth 0 points; "
                     "use --include-zero-points to see them.")
    if excluded_ungraded:
        label = "assignment" if excluded_ungraded == 1 else "assignments"
        notes.append(f"Excluded {excluded_ungraded} ungraded {label}; "
                     "use --include-ungraded to see them.")
    return notes


def print_exclusion_notes(excluded_zero_points: int, excluded_ungraded: int) -> None:
    for note in exclusion_notes(excluded_zero_points, excluded_ungraded):
        print(note)


def alert_html(rows: list[sqlite3.Row], tags: dict[str, sqlite3.Row],
               threshold: float = 90.0, scope: str = "current quarter",
               excluded_zero_points: int = 0, excluded_ungraded: int = 0) -> str:
    """Render alert rows as a complete HTML document with assignment links."""
    tag_of = {(item["student_id"], item["course_id"], item["assignment_id"]): tag
              for tag, item in tags.items()}

    def text(value) -> str:
        return html.escape("" if value is None else str(value), quote=True)

    def assignment_cell(row: sqlite3.Row) -> str:
        name = text(row["assignment"])
        url = safe_https_url(row["html_url"])
        if url is None:
            return name
        return f'<a href="{html.escape(str(url), quote=True)}">{name}</a>'

    parts = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        '<head><meta charset="utf-8"><title>Canvas alerts</title></head>',
        "<body>",
        "<h1>Canvas alerts</h1>",
    ]
    for note in exclusion_notes(excluded_zero_points, excluded_ungraded):
        parts.append(f"<p>{html.escape(note, quote=True)}</p>")
    if not rows:
        parts.append(f"<p>No assignments below {threshold:g}% or missing in the {text(scope)}.</p>")
    else:
        parts.append(f"<p>Assignments below {threshold:g}% or missing in the {text(scope)}: {len(rows)}</p>")
        parts.append("<table>")
        parts.append("<thead><tr>" + "".join(
            f"<th>{heading}</th>" for heading in
            ("Tag", "Student", "Course", "Assignment", "Score", "Percent", "Due", "Flag")
        ) + "</tr></thead>")
        parts.append("<tbody>")
        for row in rows:
            key = (row["student_id"], row["course_id"], row["assignment_id"])
            tag = f"[{tag_of[key]}]" if key in tag_of else "[--]"
            score = "—"
            if row["score"] is not None:
                score = f"{row['score']:g}"
                if row["points_possible"] is not None:
                    score += f"/{row['points_possible']:g}"
            elif row["grade"]:
                score = str(row["grade"])
            percentage = f"{row['percentage']:.1f}%" if row["percentage"] is not None else "—"
            flag = row["reason"] + ("*" if row["data_status"] == "partial" else "")
            cells = [
                tag,
                row["student"],
                row["course"],
                assignment_cell(row),
                score,
                percentage,
                (row["due_at"] or "")[:10] or "—",
                flag,
            ]
            parts.append("<tr>" + "".join(f"<td>{text(cell)}</td>" if index != 3 else f"<td>{cell}</td>"
                                          for index, cell in enumerate(cells)) + "</tr>")
        parts.append("</tbody>")
        parts.append("</table>")
    parts.append("<p>Percentages use Canvas score ÷ points possible. "
                 "Letter-only grades without numeric scores may not be comparable.</p>")
    parts.append("</body>")
    parts.append("</html>")
    return "\n".join(parts) + "\n"


def expand_tag_specs(specs: list[str]) -> list[str]:
    """Expand tag specs such as ``AA-AC`` into individual tags."""
    expanded: list[str] = []
    for spec in specs:
        text = spec.strip().upper()
        if not text:
            continue
        if "-" in text:
            start, _, end = text.partition("-")
            if len(start) < 2 or len(start) != len(end) or not start.isalpha() or not end.isalpha():
                raise ValueError(f"Invalid tag range: {spec!r}")
            first = tag_index(start)
            last = tag_index(end)
            if last < first:
                raise ValueError(f"Tag range runs backwards: {spec!r}")
            expanded.extend(alert_tag(index) for index in range(first, last + 1))
        else:
            expanded.append(text)
    return expanded


def tag_index(tag: str) -> int:
    """Inverse of ``alert_tag`` for tags of one length."""
    if not tag.isalpha():
        raise ValueError(f"Invalid alert tag: {tag!r}")
    length = len(tag)
    index = sum(26 ** size for size in range(2, length))
    value = 0
    for position, letter in enumerate(tag):
        value += (ord(letter) - ord("A")) * 26 ** (length - 1 - position)
    return index + value


def hide_assignments(db_path: Path, specs: list[str], assume_yes: bool = False) -> int:
    """Hide alerts named by tag, after showing exactly what will be hidden."""
    try:
        ensure_annotation_tables(db_path)
    except (sqlite3.Error, OSError) as exc:
        print(f"Could not prepare alert annotations: {exc}", file=sys.stderr)
        return 1
    tags = stored_tag_map(db_path)
    if not tags:
        print("Tags refresh with each sync and the latest sync has no tagged alert report yet. "
              "Run `canvas alerts` and hide by the tags it shows.", file=sys.stderr)
        return 2
    try:
        wanted = expand_tag_specs(specs)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    unknown = [tag for tag in wanted if tag not in tags]
    if unknown:
        print(f"No alert has tag: {', '.join(unknown)}", file=sys.stderr)
        return 2

    targets = [tags[tag] for tag in wanted]
    for tag, item in zip(wanted, targets):
        print(f"[{tag}] {item['student']}  {item['course']}  {item['assignment']}")
    if not assume_yes:
        answer = input(f"Hide these {len(targets)} assignment(s)? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("Nothing hidden.")
            return 0

    connection = sqlite3.connect(db_path)
    try:
        with connection:
            connection.executemany("""
                INSERT OR REPLACE INTO hidden_assignments (
                    student_id, course_id, assignment_id, tag,
                    student_name, course_name, assignment_name, hidden_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, [
                (item["student_id"], item["course_id"], item["assignment_id"], tag,
                 item["student"], item["course"], item["assignment"],
                 datetime.now(timezone.utc).isoformat())
                for tag, item in zip(wanted, targets)
            ])
    except sqlite3.Error as exc:
        print(f"Could not hide alerts: {exc}", file=sys.stderr)
        return 1
    finally:
        connection.close()
    os.chmod(db_path, 0o600)
    print(f"Hid {len(targets)} assignment(s). Use `canvas alerts --show-hidden` to review them.")
    return 0


def unhide_assignments(db_path: Path, specs: list[str]) -> int:
    """Unhide alerts previously hidden by tag."""
    try:
        ensure_annotation_tables(db_path)
    except (sqlite3.Error, OSError) as exc:
        print(f"Could not prepare alert annotations: {exc}", file=sys.stderr)
        return 1
    try:
        wanted = expand_tag_specs(specs)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    connection = sqlite3.connect(db_path)
    removed = 0
    try:
        with connection:
            for tag in wanted:
                cursor = connection.execute("DELETE FROM hidden_assignments WHERE tag = ?", (tag,))
                removed += cursor.rowcount
    except sqlite3.Error as exc:
        print(f"Could not unhide alerts: {exc}", file=sys.stderr)
        return 1
    finally:
        connection.close()
    os.chmod(db_path, 0o600)
    if not removed:
        print(f"No alert with those tags is hidden: {', '.join(wanted)}", file=sys.stderr)
        return 2
    print(f"Unhid {removed} assignment(s).")
    return 0


def hidden_assignment_rows(db_path: Path) -> list[sqlite3.Row]:
    """List hidden alerts from storage, even if they no longer qualify as alerts."""
    connection = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        return connection.execute("""
            SELECT tag, student_name AS student, course_name AS course,
                   assignment_name AS assignment, hidden_at
            FROM hidden_assignments
            ORDER BY student_name, course_name, assignment_name
        """).fetchall()
    finally:
        connection.close()


def show_hidden_assignments(db_path: Path, output_format: str = "text") -> int:
    rows = hidden_assignment_rows(db_path)
    if not rows:
        if output_format == "html":
            print("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
                  "<title>Hidden Canvas alerts</title></head><body>"
                  "<h1>Hidden Canvas alerts</h1><p>No assignments are hidden.</p>"
                  "</body></html>", end="")
        else:
            print("No assignments are hidden.")
        return 0
    if output_format == "html":
        parts = [
            "<!DOCTYPE html>",
            '<html lang="en">',
            '<head><meta charset="utf-8"><title>Hidden Canvas alerts</title></head>',
            "<body>",
            "<h1>Hidden Canvas alerts</h1>",
            "<table>",
            "<thead><tr><th>Tag</th><th>Student</th><th>Course</th><th>Assignment</th><th>Hidden</th></tr></thead>",
            "<tbody>",
        ]
        for row in rows:
            cells = [f"[{row['tag']}]" if row["tag"] else "[--]", row["student"], row["course"],
                     row["assignment"], (row["hidden_at"] or "")[:10]]
            parts.append("<tr>" + "".join(
                f"<td>{html.escape('' if cell is None else str(cell), quote=True)}</td>" for cell in cells
            ) + "</tr>")
        parts.extend(["</tbody>", "</table>", "</body>", "</html>"])
        print("\n".join(parts), end="")
        return 0

    print(f"Hidden assignments: {len(rows)}")
    print(f"{'TAG':5} {'STUDENT':24} {'COURSE':36} {'ASSIGNMENT':42} HIDDEN")
    print(f"{'-' * 5} {'-' * 24} {'-' * 36} {'-' * 42} {'-' * 10}")
    for row in rows:
        tag = f"[{row['tag']}]" if row["tag"] else "[--]"
        print(f"{tag:5} {(row['student'] or '')[:24]:24} {(row['course'] or '')[:36]:36} "
              f"{(row['assignment'] or '')[:42]:42} {(row['hidden_at'] or '')[:10]}")
    return 0


def show_alerts(
    db_path: Path,
    student_filter: str | None = None,
    threshold: float = 90.0,
    all_periods: bool = False,
    period_selector: dict | None = None,
    output_format: str = "text",
    hidden_filter: str = "visible",
    include_zero_points: bool = False,
    include_ungraded: bool = False,
) -> int:
    if not 0 <= threshold <= 100:
        print("--threshold must be between 0 and 100.", file=sys.stderr)
        return 2
    if output_format not in ("text", "html"):
        print("--format must be text or html.", file=sys.stderr)
        return 2
    try:
        ensure_annotation_tables(db_path)
    except (sqlite3.Error, OSError) as exc:
        print(f"Could not prepare alert annotations: {exc}", file=sys.stderr)
        return 1
    if hidden_filter == "hidden":
        return show_hidden_assignments(db_path, output_format)
    try:
        selector = period_selector or parse_period_selector(None, None)
        rows = alert_rows(db_path, student_filter, threshold, all_periods, selector,
                          hidden_filter=hidden_filter, include_zero_points=include_zero_points,
                          include_ungraded=include_ungraded)
        excluded_zero_points = 0
        excluded_ungraded = 0
        if not include_zero_points:
            excluded_zero_points = len(alert_rows(
                db_path, student_filter, threshold, all_periods, selector,
                hidden_filter=hidden_filter, include_zero_points=True,
                include_ungraded=include_ungraded)) - len(rows)
        if not include_ungraded:
            excluded_ungraded = len(alert_rows(
                db_path, student_filter, threshold, all_periods, selector,
                hidden_filter=hidden_filter, include_zero_points=include_zero_points,
                include_ungraded=True)) - len(rows)
    except sqlite3.Error as exc:
        print(f"Could not query low-grade/missing assignments: {exc}", file=sys.stderr)
        return 1

    scope = period_scope(selector, all_periods)
    try:
        tags = mint_tags(db_path)
    except (sqlite3.Error, OSError) as exc:
        print(f"Could not tag alerts: {exc}", file=sys.stderr)
        return 1
    if output_format == "html":
        print(alert_html(rows, tags, threshold, scope, excluded_zero_points, excluded_ungraded), end="")
        if selector.get("grade_level") is not None:
            warn_unconfigured_students(students_without_graduation_year(db_path, student_filter))
        return 0

    if not rows:
        print_exclusion_notes(excluded_zero_points, excluded_ungraded)
        print(f"No assignments below {threshold:g}% or missing in the {scope}.")
        return 0

    tag_of = {(item["student_id"], item["course_id"], item["assignment_id"]): tag
              for tag, item in tags.items()}

    print(f"Assignments below {threshold:g}% or missing in the {scope}: {len(rows)}")
    print_exclusion_notes(excluded_zero_points, excluded_ungraded)
    print(f"{'TAG':5} {'STUDENT':24} {'COURSE':36} {'ASSIGNMENT':42} {'SCORE':14} {'PERCENT':10} {'DUE':12} FLAG")
    print(f"{'-' * 5} {'-' * 24} {'-' * 36} {'-' * 42} {'-' * 14} {'-' * 10} {'-' * 12} {'-' * 18}")
    for row in rows:
        key = (row["student_id"], row["course_id"], row["assignment_id"])
        tag = f"[{tag_of[key]}]" if key in tag_of else "[--]"
        student = (row["student"] or "")[:24]
        course = (row["course"] or "")[:36]
        assignment = (row["assignment"] or "")[:42]
        score = "—"
        if row["score"] is not None:
            score = f"{row['score']:g}"
            if row["points_possible"] is not None:
                score += f"/{row['points_possible']:g}"
        elif row["grade"]:
            score = str(row["grade"])
        percentage = f"{row['percentage']:.1f}%" if row["percentage"] is not None else "—"
        due = (row["due_at"] or "")[:10] or "—"
        flag = row["reason"]
        if row["data_status"] == "partial":
            flag += "*"
        print(f"{tag:5} {student:24} {course:36} {assignment:42} {score:14} {percentage:10} {due:12} {flag}")
    print("\nPercentages use Canvas score ÷ points possible. Letter-only grades without numeric scores may not be comparable.")
    if selector.get("grade_level") is not None:
        warn_unconfigured_students(students_without_graduation_year(db_path, student_filter))
    return 0


def show_upcoming(
    db_path: Path,
    student_filter: str | None = None,
    days: int = 7,
    all_periods: bool = False,
    include_submitted: bool = False,
    period_selector: dict | None = None,
) -> int:
    if not 1 <= days <= 365:
        print("--days must be between 1 and 365.", file=sys.stderr)
        return 2
    query_path = Path(__file__).parent / "queries" / "upcoming.sql"
    try:
        sql = query_path.read_text(encoding="utf-8")
        connection = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
    except (OSError, sqlite3.Error) as exc:
        print(f"Could not open upcoming query/database: {exc}", file=sys.stderr)
        return 1

    try:
        selector = period_selector or parse_period_selector(None, None)
        rows = connection.execute(sql, {
            "student": student_filter,
            "days": days,
            "all_periods": int(all_periods),
            "include_submitted": int(include_submitted),
            **selector,
        }).fetchall()
    except sqlite3.Error as exc:
        print(f"Could not query upcoming deadlines: {exc}", file=sys.stderr)
        return 1
    finally:
        connection.close()

    scope = period_scope(selector, all_periods)
    submission_scope = "all assignments" if include_submitted else "not-yet-submitted assignments"
    if not rows:
        print(f"No {submission_scope} due in the next {days} days in the {scope}.")
        return 0

    print(f"Upcoming deadlines in the next {days} days ({scope}): {len(rows)}")
    print(f"{'STUDENT':24} {'COURSE':36} {'ASSIGNMENT':42} {'DUE (LOCAL)':25} STATUS")
    print(f"{'-' * 24} {'-' * 36} {'-' * 42} {'-' * 25} {'-' * 14}")
    for row in rows:
        student = (row["student"] or "")[:24]
        course = (row["course"] or "")[:36]
        assignment = (row["assignment"] or "")[:42]
        due = "—"
        if row["due_at"]:
            try:
                due_at = datetime.fromisoformat(row["due_at"].replace("Z", "+00:00"))
                if row["time_zone"]:
                    try:
                        due_at = due_at.astimezone(ZoneInfo(row["time_zone"]))
                    except ZoneInfoNotFoundError:
                        pass
                due = due_at.strftime("%Y-%m-%d %H:%M %Z").strip()
            except ValueError:
                due = row["due_at"][:16].replace("T", " ")
        status = row["status"]
        if row["data_status"] == "partial":
            status += "*"
        print(f"{student:24} {course:36} {assignment:42} {due:25} {status}")
    if selector.get("grade_level") is not None:
        warn_unconfigured_students(students_without_graduation_year(db_path, student_filter))
    return 0


def _format_history_time(value: str) -> str:
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return timestamp.astimezone().strftime("%Y-%m-%d %H:%M")
    except (AttributeError, ValueError):
        return (value or "")[:16].replace("T", " ")


def _print_columns(headers: tuple[str, ...], rows: list[tuple[str, ...]], widths: tuple[int, ...]) -> None:
    def fit(value: str, width: int) -> str:
        value = str(value)
        if len(value) > width:
            return value[:width - 1] + "…"
        return value.ljust(width)

    print("  ".join(fit(header, width) for header, width in zip(headers, widths)))
    print("  ".join("─" * width for width in widths))
    for row in rows:
        print("  ".join(fit(value, width) for value, width in zip(row, widths)))


def show_history(db_path: Path, student_filter: str | None = None, limit: int = 10) -> int:
    if not 1 <= limit <= 100:
        print("--limit must be between 1 and 100.", file=sys.stderr)
        return 2
    try:
        connection = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        print(f"Could not open database: {exc}", file=sys.stderr)
        return 1

    try:
        runs = connection.execute("""
            SELECT r.id, r.scraped_at, r.source,
                   COUNT(DISTINCT cs.student_id) AS students,
                   COUNT(cs.course_id) AS courses,
                   COALESCE(SUM(cs.assignment_count), 0) AS assignments,
                   COALESCE(SUM(cs.submission_count), 0) AS submissions
            FROM scrape_runs AS r
            LEFT JOIN course_scrapes AS cs ON cs.scrape_run_id = r.id
            LEFT JOIN students AS s ON s.id = cs.student_id
            WHERE (:student IS NULL OR lower(s.name) LIKE '%' || lower(:student) || '%')
            GROUP BY r.id
            ORDER BY r.id DESC
            LIMIT :limit
        """, {"student": student_filter, "limit": limit}).fetchall()

        changes = connection.execute("""
            WITH ranked AS (
                SELECT sub.*,
                       r.scraped_at,
                       LAG(sub.scrape_run_id) OVER w AS previous_run_id,
                       LAG(sub.score) OVER w AS previous_score,
                       LAG(sub.grade) OVER w AS previous_grade,
                       LAG(sub.submitted_at) OVER w AS previous_submitted_at,
                       LAG(sub.graded_at) OVER w AS previous_graded_at,
                       json_extract(sub.raw_json, '$.missing') AS missing_flag,
                       json_extract(sub.raw_json, '$.late') AS late_flag,
                       LAG(json_extract(sub.raw_json, '$.missing')) OVER w AS previous_missing,
                       LAG(json_extract(sub.raw_json, '$.late')) OVER w AS previous_late
                FROM submissions AS sub
                JOIN scrape_runs AS r ON r.id = sub.scrape_run_id
                JOIN students AS s ON s.id = sub.student_id
                WHERE (:student IS NULL OR lower(s.name) LIKE '%' || lower(:student) || '%')
                WINDOW w AS (
                    PARTITION BY sub.student_id, sub.course_id, sub.assignment_id
                    ORDER BY sub.scrape_run_id
                )
            )
            SELECT ranked.*, s.name AS student, c.name AS course,
                   a.name AS assignment, a.points_possible
            FROM ranked
            JOIN students AS s ON s.id = ranked.student_id
            LEFT JOIN courses AS c ON c.id = ranked.course_id
            LEFT JOIN assignments AS a
              ON a.scrape_run_id = ranked.scrape_run_id
             AND a.student_id = ranked.student_id
             AND a.course_id = ranked.course_id
             AND a.assignment_id = ranked.assignment_id
            WHERE previous_run_id IS NOT NULL
              AND (
                  score IS NOT previous_score
                  OR grade IS NOT previous_grade
                  OR submitted_at IS NOT previous_submitted_at
                  OR graded_at IS NOT previous_graded_at
                  OR json_extract(ranked.raw_json, '$.missing') IS NOT previous_missing
                  OR json_extract(ranked.raw_json, '$.late') IS NOT previous_late
              )
            ORDER BY ranked.scrape_run_id DESC, student, course, assignment
            LIMIT :limit
        """, {"student": student_filter, "limit": limit}).fetchall()
    except sqlite3.Error as exc:
        print(f"Could not query history: {exc}", file=sys.stderr)
        return 1
    finally:
        connection.close()

    if student_filter and not runs:
        print(f"No sync history found for student matching {student_filter!r}.")
        return 0

    print("Recent syncs")
    if not runs:
        print("  No sync runs recorded yet.")
    else:
        run_rows = [(
            f"#{run['id']}", _format_history_time(run["scraped_at"]),
            str(run["students"]), str(run["courses"]),
            str(run["assignments"]), str(run["submissions"]),
        ) for run in runs]
        _print_columns(
            ("RUN", "DATE/TIME", "STUDENTS", "COURSES", "ASSIGNMENTS", "SUBMISSIONS"),
            run_rows,
            (5, 16, 8, 8, 12, 12),
        )

    print("\nRecent grade/submission changes")
    if not changes:
        print("  No grade or submission changes detected between stored syncs.")
        return 0
    change_rows = []
    for change in changes:
        before = change["previous_grade"]
        if change["previous_score"] is not None:
            before = f"{change['previous_score']:g}"
            if change["points_possible"] is not None:
                before += f"/{change['points_possible']:g}"
        before = before or "—"
        after = change["grade"]
        if change["score"] is not None:
            after = f"{change['score']:g}"
            if change["points_possible"] is not None:
                after += f"/{change['points_possible']:g}"
        after = after or "—"
        details = []
        if change["score"] != change["previous_score"] or change["grade"] != change["previous_grade"]:
            details.append(f"grade {before} → {after}")
        if change["submitted_at"] != change["previous_submitted_at"]:
            details.append("submission updated")
        if change["graded_at"] != change["previous_graded_at"]:
            details.append("grading updated")
        if change["missing_flag"] != change["previous_missing"]:
            details.append("missing status changed")
        if change["late_flag"] != change["previous_late"]:
            details.append("late status changed")
        assignment_name = change["assignment"] or f"Assignment {change['assignment_id']}"
        change_rows.append((
            _format_history_time(change["scraped_at"]),
            change["student"] or "",
            change["course"] or "Course",
            assignment_name,
            ", ".join(details),
        ))
    _print_columns(
        ("DATE/TIME", "STUDENT", "COURSE", "ASSIGNMENT", "CHANGE"),
        change_rows,
        (16, 18, 20, 25, 30),
    )
    return 0


def main() -> int:
    args = parse_args()
    try:
        selector = parse_period_selector(args.quarter, args.semester)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.all_periods and selector_requested(selector):
        print("Use either --all-periods or --quarter/--semester, not both.", file=sys.stderr)
        return 2
    if args.view == "student-set":
        if not args.student or args.graduation_year is None:
            print("Set a student's year with: canvas student set --student NAME --graduation-year YYYY", file=sys.stderr)
            return 2
        if args.all_periods or selector_requested(selector):
            print("Period selectors do not apply to student settings.", file=sys.stderr)
            return 2
        if not args.db.is_file():
            print(f"Database not found: {args.db}. Run `canvas sync` first.", file=sys.stderr)
            return 2
        return set_student_graduation_year(args.db, args.student, args.graduation_year)
    if args.view in ("hide", "unhide"):
        if not args.tags:
            print(f"Name the alerts to {args.view} by tag, e.g. canvas {args.view} AA AB.", file=sys.stderr)
            return 2
        if not args.db.is_file():
            print(f"Database not found: {args.db}. Run `canvas sync` first.", file=sys.stderr)
            return 2
        if args.view == "hide":
            return hide_assignments(args.db, args.tags, args.yes)
        return unhide_assignments(args.db, args.tags)
    period_views = {"assignments", "comments", "not-submitted", "alerts", "upcoming"}
    if args.format != "text" and args.view != "alerts":
        print("--format applies only to the alerts view.", file=sys.stderr)
        return 2
    if (args.all_periods or selector_requested(selector)) and args.view not in period_views:
        print("Period selectors apply to assignment, comment, alert, and deadline views.", file=sys.stderr)
        return 2
    if not args.db.is_file():
        print(f"Database not found: {args.db}. Run canvas_scraper.py first.", file=sys.stderr)
        return 2
    try:
        ensure_graduation_year_column(args.db)
    except (sqlite3.Error, OSError) as exc:
        print(f"Could not update student schema: {exc}", file=sys.stderr)
        return 1

    if args.view == "assignments":
        tag = args.tag or (args.tags[0] if args.tags and not args.course else None)
        if args.tags and len(args.tags) > 1:
            print("Show one alert tag at a time, e.g. canvas show BE.", file=sys.stderr)
            return 2
        if tag:
            return show_tagged_assignment(args.db, tag, args.with_comments)
        if not args.student or not args.course:
            print("The assignments view requires both --student and --course, or one alert tag.", file=sys.stderr)
            return 2
        try:
            return show_assignments(args.db, args.student, args.course, args.all_periods,
                                    args.with_comments, selector)
        except sqlite3.Error as exc:
            print(f"Could not open database: {exc}", file=sys.stderr)
            return 1
    if args.view == "not-submitted":
        return show_not_submitted(args.db, args.student, args.all_periods, selector)
    if args.view == "comments":
        return show_comments(args.db, args.student, args.course, args.all_periods, selector)
    if args.view == "alerts":
        hidden_filter = "hidden" if args.show_hidden else "visible"
        return show_alerts(args.db, args.student, args.threshold, args.all_periods, selector,
                            args.format, hidden_filter, args.include_zero_points,
                            args.include_ungraded)
    if args.view == "upcoming":
        return show_upcoming(args.db, args.student, args.days, args.all_periods,
                             args.include_submitted, selector)
    if args.view == "history":
        return show_history(args.db, args.student, args.limit)

    try:
        connection = sqlite3.connect(f"file:{args.db.resolve()}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        print(f"Could not open database: {exc}", file=sys.stderr)
        return 1

    try:
        rows = connection.execute("""
            SELECT s.id AS student_id, s.name AS student_name, s.graduation_year,
                   cs.course_id, cs.raw_course_json, cs.data_status,
                   e.enrollment_state
            FROM course_scrapes AS cs
            JOIN students AS s ON s.id = cs.student_id
            LEFT JOIN enrollments AS e
              ON e.scrape_run_id = cs.scrape_run_id
             AND e.student_id = cs.student_id
             AND e.course_id = cs.course_id
            WHERE cs.scrape_run_id = (
                SELECT MAX(latest.scrape_run_id)
                FROM course_scrapes AS latest
                WHERE latest.student_id = cs.student_id
            )
            ORDER BY s.name, cs.course_id
        """).fetchall()
    except sqlite3.Error as exc:
        print(f"Could not query database: {exc}", file=sys.stderr)
        return 1
    finally:
        connection.close()

    students: dict[int, dict] = {}
    filter_text = (args.student or "").casefold()
    for row in rows:
        name = row["student_name"] or f"Student {row['student_id']}"
        if filter_text and filter_text not in name.casefold():
            continue
        student = students.setdefault(row["student_id"], {
            "name": name, "graduation_year": row["graduation_year"], "current": [], "undated": []
        })
        if row["enrollment_state"] != "active":
            continue
        try:
            course = json.loads(row["raw_course_json"])
        except (TypeError, json.JSONDecodeError):
            course = {}
        term = course.get("term") or {}
        start, end = term_dates(term)
        details = {
            "name": course.get("name") or f"Course {row['course_id']} (name unavailable)",
            "term": term.get("name"),
            "status": row["data_status"],
        }
        if start is not None and end is not None:
            if start <= args.as_of <= end:
                student["current"].append(details)
        else:
            student["undated"].append(details)

    if not students:
        if filter_text:
            print(f"No student matched {args.student!r} in the latest stored scrape.")
        else:
            print("No student records found. Run canvas_scraper.py first.")
        return 0

    if args.view == "students":
        print("Observed students")
        for student in students.values():
            label = student_label(student["name"], student["graduation_year"], args.as_of)
            print(f"  • {label} ({len(student['current'])} current classes)")
        return 0

    print(f"Students and current classes as of {args.as_of.isoformat()}")
    for student in students.values():
        print(f"\n{student_label(student['name'], student['graduation_year'], args.as_of)}")
        if student["current"]:
            for course in sorted(student["current"], key=lambda item: item["name"].casefold()):
                suffix = f" — {course['term']}" if course["term"] else ""
                if course["status"] == "partial":
                    suffix += " [partial Canvas data]"
                print(f"  • {course['name']}{suffix}")
        else:
            print("  (no classes with term dates covering this date)")
        if student["undated"]:
            print("  Active courses without term dates (not classified as current):")
            for course in sorted(student["undated"], key=lambda item: item["name"].casefold()):
                suffix = f" — {course['term']}" if course["term"] else ""
                print(f"    • {course['name']}{suffix}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
