# Open decisions

- Multi-sheet purchase logs: separate scanner uploads can match the same QR
  reference. Decide how to group and order those pages. For now capture the
  sheets together as one document.
- Filed papers: a signed voucher scan can be replaced, and an administrator
  can return an unapproved report receipt to the inbox. Decide whether any
  **filed** paper should be detachable, and how that would affect a completed
  payment, settled signout, immutable originals and historical exports.
- Credentials and recovery: the employee password lives in the host environment
  file and named administrators in `admins.json`. Document any future change to
  their backup coverage, password storage and single-admin recovery procedures
  before changing the installed configuration.
- Access: administrators have equal permissions. A preparer role, named
  employees scoped to recipients, and persistent actor attribution would each
  require a separate decision. Keep password-only sign-in and rollback working.
- The unused `report_runs` table remains for compatibility. Any migration,
  including adding actor attribution, requires explicit database authorization.

## Decisions in effect

Keep Flask, Jinja and build-free JavaScript with JSON commands. The htmx
experiment added 47 HTML endpoints to remove 19 maintained lines. Keep the
ordered document picker, page viewer, row editor, autosave, optimistic revisions
and idempotent financial commands. Use `python3 -B tools/frontend_counts.py` to
compare source size; use workflow tests to check behavior.

The browser uses calculated submission and approval. The older manual commands
and their `balance`, `activity` and `paperwork` response fields still serve
API clients and compatibility tests. Retire them only with an explicit API
transition; the browser uses `entries` and `cash_rows` for history and readiness.
