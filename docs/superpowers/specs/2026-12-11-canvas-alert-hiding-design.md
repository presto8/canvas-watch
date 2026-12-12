# Canvas Alert Tags and Hiding — Design

## Intent

Give every alert a short tag (`[AA]`, `[AB]`, …) so a specific assignment can be
named from the daily email or terminal, and let those assignments be hidden from
alerts once the work no longer matters.

## Goals

- Show a stable, short tag next to each alert in the terminal report and the
  daily email.
- Hide any alert by tag, reversibly, with a preview before anything is saved.
- Keep hidden assignments out of the default alerts view and email.
- List hidden alerts and their tags for auditing and unhiding.

## Non-goals

- Filtering `canvas missing` or `canvas upcoming`; this change covers alerts.
- Automatic aging rules ("hide anything overdue by 30 days").
- Excluding 0-point or ungraded assignments from alerts; that is tracked as a
  separate change.
- Changing which assignments qualify as alerts, sync behavior, the alert email
  recipient, or its 5:00 PM America/Los_Angeles schedule.

## Anti-goals

- A tag silently pointing at a different assignment than the one the user read.
- Hiding that an unhide cannot reverse.
- Hidden assignments silently reappearing after the next sync.

## Constraints

- Tags must be deterministic for a given database state.
- Tags are only promised until the next sync; hides must outlive syncs.
- Tag meaning must not depend on `--student`, `--quarter`, `--semester`, or
  `--show-hidden`, so filters never renumber the rows.
- Canvas credentials and exported grades stay private; the database stays
  owner-only.

## Approaches considered

1. **Per-report tags, computed at display time and never stored.** Tags shift
   when the alert set changes and there is no way to tell a tag minted under an
   older sync from a current one. Rejected: cannot meet the anti-goals.
2. **Permanent tags stored on first sight.** Stable forever, but the user asked
   only for stability until the next sync; a growing permanent tag space adds
   bookkeeping with no benefit. Rejected.
3. **Tags minted per sync run and stored with that run.** Stable within a sync,
   refresh on each sync, and a tag whose sync is not the latest can be detected
   because the latest run has no stored tag map yet. **Selected.**

## Design

- Tags are assigned over every qualifying alert row for the latest sync,
  including rows that are currently hidden and rows worth zero points, ordered
  as the alerts query orders them. Encoding is A–Z two letters (`AA`…`ZZ`), then three letters, then more.
  Hiding never renumbers the remaining tags.
- The tag map is stored in a new `alert_tags` table keyed by `scrape_run_id`.
  It is written whenever the alerts view renders, idempotently.
- `canvas hide AA AB AC` and `canvas unhide AA` accept tags and `AA-AG` ranges.
  `hide` resolves tags from the latest sync's stored map, prints the exact rows
  it will hide, and waits for confirmation (`--yes` skips the prompt).
- If the latest sync has no stored tag map, the report the user is reading
  predates that sync: hiding refuses with a message to run `canvas alerts` and
  re-read the current tags, rather than guessing at a shifted tag.
- Hides live in a separate `hidden_assignments` table keyed by student, course,
  and Canvas assignment ID, with the names captured at hide time so they can be
  listed even after they leave the alert set.
- `canvas alerts --show-hidden` prints only hidden alerts, with their tags.

## What is left to the builder

- Column order and exact spacing of the tag in the text report, subject to the
  example `[AA] Abbott  Algebra 1 2-P1-Mack  2-18 Representing…  —  Missing`.
- The wording of the preview and confirmation prompt.
- Whether tag encoding beyond `ZZ` continues to `AAA` or longer; the plan fixes
  three letters before four.
