# Canvas Alert Report: Tags, Links, and Hiding — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give each Canvas alert a short tag, make assignment names clickable in the daily email, and hide alerts by tag.

**Architecture:** Extend the existing `canvas alerts` query and view with a per-sync tag map stored in SQLite, an HTML renderer that links each assignment, and a `hidden_assignments` table that the alerts query filters on. The scheduled email sends the HTML report with the plain-text report as its fallback.

**Tech Stack:** Python 3 standard library, SQLite (json_extract, case expressions), `unittest`, existing `send-from-ava` CLI, OpenCode automations.

**Specs:**
- `docs/superpowers/specs/2026-12-11-canvas-alert-email-links-design.md`
- `docs/superpowers/specs/2026-12-11-canvas-alert-hiding-design.md`

This plan supersedes `docs/superpowers/plans/2026-12-11-canvas-alert-email-links.md`; delete that file when committing.

## Global Constraints

- Keep alert selection criteria and current-period behavior unchanged.
- Keep the summary line, score/percentage/due/flag columns, and the percentages footer in the text report.
- Link only to Canvas-provided `html_url` values whose scheme is `https` and whose host is non-empty.
- HTML-escape both the displayed assignment name and the href.
- Tags are minted per sync over all qualifying alert rows, hidden ones included, in the alerts query's row order; filters never renumber.
- Hiding is by tag, previewed, reversible, and survives syncs.
- Refuse to hide when the latest sync has no stored tag map.
- Keep the alert recipient `me@prestonhunt.com`, sender Ava, subject `Daily Canvas alerts`, and the daily 5:00 PM `America/Los_Angeles` schedule.

## Review Focus

- A tag minted under one sync must never hide a different assignment under the next sync — test that hiding refuses after a sync with no render.
- Assignment names and URLs containing HTML must not inject markup — test escaping of a `<script>` name and a quote-bearing URL.
- `javascript:` or missing `html_url` values must stay unlinked — test both.
- Hiding must not remove rows permanently or break unhiding — test hide, resync, then unhide.
- An empty alert set must still produce a complete, useful HTML document and a no-alerts text line — test the empty case.
- Filters must not shift tags — test that `--student` output keeps the tags the unfiltered report gave those rows.

---

### Task 1: Tag encoding and per-sync tag map

**Files:**
- Modify: `canvas_query.py`
- Modify: `queries/below_threshold_or_missing.sql`
- Test: `tests/test_query.py`

**Interfaces:**
- Produces: `alert_tag(index: int) -> str` — 0→`AA`, 25→`AZ`, 26→`BA`, 675→`ZZ`, 676→`AAA`, 17676→`AAAA`.
- Produces: `ensure_annotation_tables(db_path: Path) -> None` — creates `hidden_assignments` and `alert_tags` when missing.
- Produces: `latest_run_id(db_path: Path) -> int | None` — `MAX(id)` from `scrape_runs`.
- Produces: `stored_tag_map(db_path: Path) -> dict[str, sqlite3.Row]` — tag → row (`tag`, `student_id`, `course_id`, `assignment_id`, `student`, `course`, `assignment`) for `latest_run_id`; empty when the table has no rows for that run.
- Produces: `mint_tags(db_path, threshold, all_periods, period_selector) -> dict[str, sqlite3.Row]` — renders the unfiltered alert rows with `hidden_filter="all"` and stores the map under the latest run, idempotently; returns it.
- The alerts SQL selects `cs.course_id AS course_id`, `s.id AS student_id`, `h.assignment_id IS NOT NULL AS is_hidden`, `json_extract(a.raw_json, '$.html_url') AS html_url`, LEFT JOINs `hidden_assignments` as `h` on student/course/assignment, and takes `:hidden_filter` (`'visible'`, `'hidden'`, or `'all'`) applied as a `CASE` in the outer `WHERE`.

- [ ] **Step 1: Write failing tests**

```python
def test_alert_tags_encode_two_letters_then_longer(self):
    from canvas_query import alert_tag
    self.assertEqual([alert_tag(i) for i in (0, 25, 26, 675, 676)], ["AA", "AZ", "BA", "ZZ", "AAA"])

def test_alert_tags_are_minted_per_sync_and_survive_filters(self):
    # seed one alert, mint, assert {"AA": ...}; with sqlite3 update the assignment name;
    # mint again and assert the old tag is replaced for the same run
```

Also seed a second assignment and assert the unfiltered mint gives `AA`, `AB` while the filtered `show_alerts --student` output still shows `AA` for the same row.

- [ ] **Step 2: Run and verify failure**

Run: `python3 -m unittest discover -s tests -p 'test_query.py' -v`
Expected: FAIL — `alert_tag` is not defined.

- [ ] **Step 3: Implement encoding, tables, and minting**

Add to `canvas_query.py`: `alert_tag`, `ensure_annotation_tables`, `latest_run_id`, `stored_tag_map`, `mint_tags`. Create tables with `CREATE TABLE IF NOT EXISTS` and `os.chmod(db_path, 0o600)` after writes, following `ensure_graduation_year_column`. Tag order is the SQL's existing `ORDER BY student, course, due_at, assignment`.

- [ ] **Step 4: Run tests**

Run: `python3 -m unittest discover -s tests -p 'test_query.py' -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add canvas_query.py queries/below_threshold_or_missing.sql tests/test_query.py
git commit -m "feat: mint per-sync alert tags"
```

### Task 2: Tag column in the text alerts report

**Files:**
- Modify: `canvas_query.py`
- Test: `tests/test_query.py`

**Interfaces:**
- `show_alerts(db_path, student_filter=None, threshold=90.0, all_periods=False, period_selector=None, output_format="text", hidden_filter="visible") -> int`.
- Consumes: `mint_tags`, `alert_tag`.
- Text rows print `[AA] ` before the student column; the assignment name keeps its current truncation.

- [ ] **Step 1: Write failing test**

```python
def test_text_alerts_show_tags(self):
    # seed the two-assignment alert fixture; call show_alerts with default arguments
    self.assertIn("[AA]", output.getvalue())
    self.assertIn("[AB]", output.getvalue())
```

Also assert `"[AA]"` still prefixes the row whose assignment is `Low Score` after `student_filter="Test"`.

- [ ] **Step 2: Run and verify failure**

Run: `python3 -m unittest discover -s tests -p 'test_query.py' -v`
Expected: FAIL — no `[AA]` in output.

- [ ] **Step 3: Implement the text change**

Mint tags once per call, resolve each displayed row's tag by `(student_id, course_id, assignment_id)`, and keep the existing header, summary, and footer.

- [ ] **Step 4: Run tests and the full suite**

Run: `python3 -m unittest discover -s tests -v`
Expected: PASS, including the existing `test_alert_query_finds_low_scores_and_missing_work`.

- [ ] **Step 5: Commit**

```bash
git add canvas_query.py tests/test_query.py
git commit -m "feat: show alert tags in text report"
```

### Task 3: HTML alerts report with assignment links

**Files:**
- Modify: `canvas_query.py`
- Modify: `README.md`
- Test: `tests/test_query.py`

**Interfaces:**
- Produces: `alert_html(rows, tags) -> str` — complete UTF-8 document: heading with count and scope, table with Tag, Student, Course, Assignment, Score, Percent, Due, Flag, then the percentages note.
- Anchor only when `urlparse(html_url)` has scheme `https` and a netloc; text and href escaped with `html.escape`.
- CLI adds `--format {text,html}` (default `text`) and rejects `html` for views other than `alerts`.

- [ ] **Step 1: Write failing tests**

```python
def test_html_alerts_link_https_assignment_urls(self):
    # seed an alert whose assignment has html_url "https://example.instructure.com/courses/11/assignments/101"
    self.assertIn('<a href="https://example.instructure.com/courses/11/assignments/101">Low Score</a>', output)

def test_html_alerts_escape_text_and_skip_unsafe_urls(self):
    # assignment name "<script>alert(1)</script>" and html_url "javascript:alert(1)"; a second assignment with no html_url
    self.assertIn("&lt;script&gt;", output)
    self.assertNotIn("javascript:", output)
    self.assertNotIn('href=""', output)

def test_html_alerts_empty_result_is_complete_document(self):
    self.assertTrue(output.startswith("<!DOCTYPE html>"))
    self.assertIn("No assignments below 90%", output)
```

- [ ] **Step 2: Run and verify failure**

Run: `python3 -m unittest discover -s tests -p 'test_query.py' -v`
Expected: FAIL — `alert_html` is not defined.

- [ ] **Step 3: Implement the HTML renderer and `--format`**

Render with `html.escape(..., quote=True)`; keep the existing text renderer as the default path. Select `--format` in `main()` and reject `html` outside the alerts view with exit code 2. Document `canvas alerts --format html` in the README's alerts section.

- [ ] **Step 4: Run tests**

Run: `python3 -m unittest discover -s tests -p 'test_query.py' -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add canvas_query.py README.md tests/test_query.py
git commit -m "feat: add linked html alerts report"
```

### Task 4: Hide and unhide alerts by tag

**Files:**
- Modify: `canvas_query.py`
- Modify: `bin/canvas`
- Modify: `README.md`
- Test: `tests/test_query.py`

**Interfaces:**
- Produces: `expand_tag_specs(specs: list[str]) -> list[str]` — `["AA-AC", "AZ"]` → `["AA", "AB", "AC", "AZ"]`, preserving order and rejecting reversed ranges with `ValueError`.
- Produces: `hide_assignments(db_path: Path, specs: list[str], assume_yes: bool = False) -> int`.
- Produces: `unhide_assignments(db_path: Path, specs: list[str]) -> int`.
- `show_alerts` gains `hidden_filter="hidden"` support; `--show-hidden` selects it.
- CLI views `hide` and `unhide`: positional tags, `hide --yes`; `bin/canvas` dispatches both to `canvas_query.py`.

- [ ] **Step 1: Write failing tests**

```python
def test_hide_by_tag_removes_rows_and_unhide_restores_them(self):
    # render alerts; hide ["AA"] with assume_yes=True; show_alerts shows only the other row;
    # store_observed_data again; still hidden; unhide ["AA"]; both rows return

def test_hide_refuses_when_latest_sync_has_no_tag_map(self):
    # mktemp db, store_observed_data, then hide without ever calling show_alerts
    self.assertEqual(hide_assignments(database, ["AA"], assume_yes=True), 2)
    self.assertIn("Run `canvas alerts`", output)

def test_show_hidden_lists_hidden_rows_with_tags(self):
    # after hiding, show_alerts(..., hidden_filter="hidden") contains the row and "[AA]"
```

- [ ] **Step 2: Run and verify failure**

Run: `python3 -m unittest discover -s tests -p 'test_query.py' -v`
Expected: FAIL — `hide_assignments` is not defined.

- [ ] **Step 3: Implement hiding**

Apply `:hidden_filter` in the SQL. `hide_assignments` reads `stored_tag_map`; when empty, print `Tags refresh with each sync and the latest sync has no tagged alert report yet. Run \`canvas alerts\` and hide by the tags it shows.` and return 2. Otherwise resolve specs, print one line per row (`[AA] Abbott  Algebra 1 2-P1-Mack  2-18 Representing…  Missing`), prompt `Hide these N assignments? [y/N]` unless `assume_yes`, and `INSERT OR REPLACE` into `hidden_assignments` with `hidden_at` as UTC ISO. `unhide_assignments` deletes matching `(student_id, course_id, assignment_id)` and reports what it removed. Wire `hide`/`unhide` in `bin/canvas` and in `parse_args` choices; document both plus `--show-hidden` in the README.

- [ ] **Step 4: Run tests and the full suite**

Run: `python3 -m unittest discover -s tests -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add canvas_query.py bin/canvas README.md tests/test_query.py
git commit -m "feat: hide and unhide canvas alerts by tag"
```

### Task 5: Send the tagged, linked report in the daily email

**Files:**
- Update: active `Daily Canvas alert email` automation (no repository file)
- Modify: `README.md` (only if Task 3/4 left the email command undocumented)

**Interfaces:**
- Consumes: `./bin/canvas alerts --format html` and `./bin/canvas alerts`.
- Preserves: recipient, subject, sender, and the `0 17 * * *` `America/Los_Angeles` trigger.

- [ ] **Step 1: Verify both reports locally**

From `/home/avo/src/canvas`, run `./bin/canvas alerts --format html > /tmp/alerts.html` and `./bin/canvas alerts`. Confirm the HTML contains `[AA]` tags, `<a href="https://…">` links, and a complete document; confirm the text report is unchanged apart from the tag column. Do not send a test email.

- [ ] **Step 2: Replace the scheduled action**

```bash
set -e
cd /home/avo/src/canvas
html="$(./bin/canvas alerts --format html)"
text="$(./bin/canvas alerts)"
cd /home/avo/src/smtp
printf '%s\n' "$html" | ./send-from-ava --to me@prestonhunt.com --subject 'Daily Canvas alerts' --html --text "$text"
```

Recreate the automation with the same name, cron, and timezone, then delete the previous one.

- [ ] **Step 3: Verify the automation**

Inspect the automation list: one active job named `Daily Canvas alert email`, trigger `0 17 * * *` `America/Los_Angeles`, whose command contains both `--format html` and `--html --text`.

- [ ] **Step 4: Commit documentation**

```bash
git add docs/superpowers/specs docs/superpowers/plans README.md
git rm docs/superpowers/plans/2026-12-11-canvas-alert-email-links.md
git commit -m "docs: specify tag, link, and hide behavior"
```
