# Zero-Point Alerts Exclusion — Design

## Intent

Stop the daily alert report from nagging about assignments that are worth zero
points, which can never be graded as below threshold and currently make up most
of the report.

## Goals

- Exclude assignments with `points_possible = 0` from the alerts report and the
  daily email by default.
- Let the full report be requested when it is actually wanted.

## Non-goals

- Excluding assignments with `points_possible` NULL (the `not_graded` reading
  assignments); those stay in the report for now.
- Changing `canvas missing` or `canvas upcoming`.
- Changing whether an assignment is overdue, or the existing "Missing" rule for
  assignments that do have points.
- Replacing the tag/hide feature; zero-point items are excluded, not hidden.

## Constraints

- The percentage calculation already guards division by zero; this change only
  removes rows from the result.
- Tags stay meaningful: minting covers zero-point rows too, so toggling the flag
  never renumbers the report.
- The alert email recipient, sender, and 5:00 PM schedule are unchanged.

## Approaches considered

1. Exclude in the query with a parameter, defaulting to excluded. One place to
   change, and tag minting reuses the same path. **Selected.**
2. Filter in Python after fetching rows. Works, but leaves the query and the
   report disagreeing about what an alert is, and needs separate handling when
   minting tags.
3. Hide zero-point rows with the tag/hide feature. Requires manual curation for
   something that is determinable, and conflicts with minting stable tags.

## Design

- Add a query parameter `:include_zero_points` (0 by default) that keeps a row
  only when `COALESCE(a.points_possible, 1) <> 0`.
- Add `canvas alerts --include-zero-points` to restore the previous report.
- Mint tags over rows with hidden and zero-point rows included, so tags for
  visible rows are identical with and without the flag.
- Report the count of excluded rows in one line, so an empty report is
  explainable: e.g. `Excluded 29 assignments worth 0 points; use
  --include-zero-points to see them.`

## What is left to the builder

- The exact wording of the excluded-count line and whether it prints when the
  count is zero (the plan says: only when the count is nonzero).
