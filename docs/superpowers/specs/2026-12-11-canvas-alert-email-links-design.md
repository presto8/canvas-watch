# Canvas Alert Email Links — Design

## Intent

Make it easy to open an assignment directly from the daily Canvas alert email.
The alert email should present each assignment name as a clickable link to its
Canvas `html_url`.

## Current state and constraints

- `canvas alerts` currently prints a plain-text table; the daily email sends that
  output as plain text.
- Saved assignment records already contain Canvas-provided `html_url` values.
- The alert email runs daily at 5:00 PM Pacific, after the 4:45 PM sync, and is
  sent through `send-from-ava`.
- The default terminal output, alert criteria, recipient, and schedule should
  remain unchanged.

## Approaches considered

1. Append raw URLs to the plain-text output. This is the smallest change, but
   makes the report longer and less readable.
2. Add an HTML output mode for `canvas alerts` and use it for the scheduled
   email. This keeps the terminal output intact and gives the email clean,
   clickable assignment names. **Selected.**
3. Generate HTML inside the scheduled shell command. This duplicates query and
   formatting logic outside the Canvas CLI, so it is less maintainable.

## Design

- Add an HTML format option for the alerts view. Render a readable table with
  the existing student, course, assignment, score, percentage, due-date, and
  flag information; make the assignment name link to its Canvas `html_url`.
- Escape displayed text and URL attributes; only emit a link for a valid HTTPS
  URL. If no valid URL is available, show the assignment name without a link.
- Leave the default text output untouched. Update the scheduled email command
  to use HTML mode and the mailer’s HTML option; keep its recipient and timing.

## Non-goals

- Changing which assignments qualify as alerts or how current periods are
  selected.
- Changing the Canvas sync, database schema, alert schedule, or email recipient.
- Adding links to unrelated CLI views or emails.

## Verification

- Unit-test HTML link rendering, URL/text escaping, and missing/invalid URLs.
- Confirm the default text alert output remains unchanged.
- Run the existing test suite and verify the scheduled command points to the
  HTML output and sends it via the existing mailer.
