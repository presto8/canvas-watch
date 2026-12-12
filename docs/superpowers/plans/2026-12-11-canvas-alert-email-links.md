# Canvas Alert Email Links Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make assignment names in the daily Canvas alert email clickable links to their Canvas assignment pages.

**Architecture:** Add an HTML output mode to the existing `canvas alerts` query, preserving its default text report. The scheduled email action will send both HTML and plain-text alternatives through the existing mailer.

**Tech Stack:** Python 3, SQLite JSON functions, `unittest`, existing `send-from-ava` CLI, OpenCode automation.

**Spec:** `docs/superpowers/specs/2026-12-11-canvas-alert-email-links-design.md`

## Global Constraints

- Keep alert selection criteria and current-period behavior unchanged.
- Keep default `canvas alerts` text output unchanged.
- Link to the Canvas-provided assignment `html_url`; only emit links for valid HTTPS URLs.
- Escape assignment names and URLs before inserting them into HTML.
- Keep the daily alert recipient, sender, and 5:00 PM America/Los_Angeles schedule unchanged.

## Review Focus

- Malformed or non-HTTPS assignment URLs must not become links — test a `javascript:` URL and a missing URL in HTML output.
- Assignment names containing HTML must render as text, not markup — test HTML escaping.
- Existing terminal use must not change — assert default output remains plain text and preserves its current alert content.
- Alerts with no matches must produce a valid, useful HTML document — test the empty result case.
- Email clients without HTML support must still receive the alert details — configure and verify the mailer’s plain-text alternative.

---

### Task 1: Add HTML output for Canvas alerts

**Files:**
- Modify: `canvas_query.py`
- Modify: `queries/below_threshold_or_missing.sql`
- Modify: `README.md`
- Test: `tests/test_query.py`

**Interfaces:**
- Add `--format {text,html}` to the CLI, defaulting to `text`; reject `html` for views other than `alerts`.
- Extend `show_alerts(db_path, student_filter=None, threshold=90.0, all_periods=False, period_selector=None, output_format="text") -> int`.
- Include `html_url` from each assignment's stored `assignment_json` in the alerts query result.

- [ ] **Step 1: Write failing alert HTML tests**

Add tests that call `show_alerts(..., output_format="html")` and assert:
- An HTTPS `html_url` wraps the full assignment name in an anchor.
- An assignment name such as `<script>alert(1)</script>` is escaped in the body.
- A `javascript:` or absent URL renders an unlinked assignment name.
- An empty alert result emits a complete HTML document and a no-alerts message.
- Calling `show_alerts` without `output_format` still emits the current plain-text report.

- [ ] **Step 2: Run the focused tests and verify they fail**

Run: `python3 -m unittest discover -s tests -p 'test_query.py' -v`
Expected: FAIL because the HTML format parameter and URL output are not implemented.

- [ ] **Step 3: Implement alert HTML rendering and CLI format selection**

Select `json_extract(assignment_json, '$.html_url')` in `below_threshold_or_missing.sql`. In `canvas_query.py`, render a complete UTF-8 HTML document with a table containing student, course, linked assignment name, score, percentage, due date, and flag. Escape text and href values with `html.escape`; create an anchor only when `urlparse(url)` reports scheme `https` and a non-empty netloc. Keep the existing text renderer as the default. Add `--format {text,html}` and allow HTML only for the alerts view.

- [ ] **Step 4: Document and verify the CLI output mode**

Document `canvas alerts --format html` in the README. Run: `python3 -m unittest discover -s tests -p 'test_query.py' -v`
Expected: PASS, including unchanged text-output assertions.

- [ ] **Step 5: Run the full test suite**

Run: `python3 -m unittest discover -s tests -v`
Expected: all tests PASS.

- [ ] **Step 6: Commit the CLI and test changes**

```bash
git add canvas_query.py queries/below_threshold_or_missing.sql README.md tests/test_query.py
git commit -m "feat: add linked HTML canvas alerts"
```

### Task 2: Send the linked HTML report in the daily email

**Files:**
- Update: active `Daily Canvas alert email` automation (no repository file)

**Interfaces:**
- Consume: `canvas alerts --format html` and default `canvas alerts` text output.
- Preserve: `send-from-ava --to me@prestonhunt.com --subject 'Daily Canvas alerts'`, sending from `/home/avo/src/smtp`.
- Produce: one multipart email with HTML links and a plain-text alert fallback, on the existing daily 5:00 PM Pacific schedule.

- [ ] **Step 1: Prepare both report formats in the scheduled command**

Run each Canvas report from `/home/avo/src/canvas`; capture HTML with `./bin/canvas alerts --format html` and plain text with `./bin/canvas alerts`. Abort before sending if either report command fails.

- [ ] **Step 2: Replace the scheduled action**

Recreate the active daily email automation with the same name and cron (`0 17 * * *`, `America/Los_Angeles`). Pipe the HTML report to `/home/avo/src/smtp/send-from-ava` from `/home/avo/src/smtp`, passing `--html --text "$plain_report"` and preserving the existing recipient and subject. Remove the prior automation after the replacement is active.

- [ ] **Step 3: Verify the scheduled action without sending a test email**

Run both report formats locally and confirm HTML contains linked assignment names and text output remains intact. Inspect the automation list and verify the active job has the correct command, recipient, daily 5:00 PM Pacific trigger, and multipart mail flags. Do not send an extra email as part of verification.

- [ ] **Step 4: Commit any remaining repository changes**

```bash
git status --short
git add docs/superpowers/specs/2026-12-11-canvas-alert-email-links-design.md docs/superpowers/plans/2026-12-11-canvas-alert-email-links.md
git commit -m "docs: plan linked canvas alert emails"
```
