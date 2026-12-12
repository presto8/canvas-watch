# Zero-Point Alerts Exclusion — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Drop assignments worth zero points from the alerts report and email by default, with a flag to bring them back.

**Architecture:** One query parameter, defaulting to exclusion, threaded through the existing `show_alerts` view and tag minting. No storage changes.

**Tech Stack:** Python 3, SQLite, `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-11-canvas-zero-point-alerts-design.md`

**Depends on:** `docs/superpowers/plans/2026-12-11-canvas-alert-report.md` (tags, links, hiding). This plan extends that plan's `show_alerts` signature and `mint_tags`, so it lands after it. If that plan has not been executed, apply this plan's `mint_tags` change to the `show_alerts` call path instead.

## Global Constraints

- Exclude only `points_possible = 0`; rows with NULL `points_possible` stay in the report.
- Default report excludes zero-point rows; `canvas alerts --include-zero-points` includes them.
- Tags for visible rows are identical with and without the flag.
- `canvas missing`, `canvas upcoming`, alert criteria, and the email schedule are unchanged.

## Review Focus

- A NULL-points assignment must never be dropped — test one alongside a zero-point one.
- Toggling the flag must not renumber tags — test that the remaining row keeps its tag.
- A report that is empty only because of this filter must explain itself — test the excluded-count line.
- Scores on zero-point rows must not cause a crash or a fake percentage — test a zero-point row that carries a score.

---

### Task 1: Exclude zero-point assignments from alerts

**Files:**
- Modify: `queries/below_threshold_or_missing.sql`
- Modify: `canvas_query.py`
- Modify: `README.md`
- Test: `tests/test_query.py`

**Interfaces:**
- Consumes: `show_alerts(db_path, student_filter=None, threshold=90.0, all_periods=False, period_selector=None, output_format="text", hidden_filter="visible") -> int` (from the alert-report plan; without that plan, the same function without the last two parameters).
- Produces: `show_alerts(..., include_zero_points: bool = False) -> int`.
- Produces: SQL parameter `:include_zero_points` (`0` = exclude), applied in the `records` CTE as `AND (:include_zero_points = 1 OR COALESCE(a.points_possible, 1) <> 0)`.
- `mint_tags(...)` passes `include_zero_points=True` so the stored tag map covers zero-point rows.
- CLI adds `--include-zero-points` (store_true).

- [ ] **Step 1: Write failing tests**

```python
def test_alerts_exclude_zero_point_assignments_by_default(self):
    # seed "Zero Points" with points_possible 0, "Real Work" with points_possible 20,
    # both overdue and unsubmitted; default call shows only "Real Work"
    self.assertIn("Real Work", output.getvalue())
    self.assertNotIn("Zero Points", output.getvalue())
    self.assertIn("Excluded 1 assignment worth 0 points", output.getvalue())

def test_include_zero_points_flag_restores_them_and_keeps_tags(self):
    # same fixture; show_alerts(..., include_zero_points=True)
    self.assertIn("Zero Points", output.getvalue())
    self.assertNotIn("Excluded", output.getvalue())

def test_null_point_assignments_are_still_reported(self):
    # seed points_possible None, overdue and unsubmitted; default call shows it
```

- [ ] **Step 2: Run and verify failure**

Run: `python3 -m unittest discover -s tests -p 'test_query.py' -v`
Expected: FAIL — `show_alerts` has no `include_zero_points` parameter.

- [ ] **Step 3: Implement the filter, the flag, and the excluded-count line**

Add the SQL parameter and pass it from `show_alerts`; pass `True` when minting tags. When `include_zero_points` is false, count rows the filter removed by re-running the same query with the parameter set to 1, and print `Excluded N assignment(s) worth 0 points; use --include-zero-points to see them.` only when N is nonzero, above the summary line. Add the CLI flag and dispatch value, and document it in the README's alerts section.

- [ ] **Step 4: Run tests and the full suite**

Run: `python3 -m unittest discover -s tests -v`
Expected: PASS, including the tag, hiding, and link tests from the alert-report plan.

- [ ] **Step 5: Confirm the real report**

From `/home/avo/src/canvas`, run `./bin/canvas alerts`. Expected: the seven `2-18`…`2-24` Algebra rows are gone without hiding them, the `not_graded` English reading rows remain, and the excluded-count line reports 29.

- [ ] **Step 6: Commit**

```bash
git add queries/below_threshold_or_missing.sql canvas_query.py README.md tests/test_query.py \
        docs/superpowers/specs/2026-12-11-canvas-zero-point-alerts-design.md \
        docs/superpowers/plans/2026-12-11-canvas-zero-point-alerts.md
git commit -m "feat: exclude zero-point assignments from alerts"
```
