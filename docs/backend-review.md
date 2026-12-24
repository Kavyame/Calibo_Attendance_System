# Attendance backend review

The academy needs one record of attendance across batches. Trainers mark learners in their assigned batches. Learners can review their history and request leave. Administrators manage assignments, policies and exceptions. Reports and dashboards should give the same result for the same dates and learners.

## Functional coverage

The table maps section 7 of the business requirements to the [API guide](api.md) and automated tests. It describes backend coverage. Screen design and end-to-end acceptance need separate checks.

| Requirements | Backend behavior | Evidence in testing/ |
| --- | --- | --- |
| FR-01 and FR-02 | Login, session checks and permissions for admin, trainer and learner | test_auth.py, test_password_change.py |
| FR-03 | Admin dashboard, including daily attendance and pending leave | test_dashboards.py |
| FR-04 to FR-08 | Batch, trainer and learner management, assignment dates and transfers | test_admin.py, test_policy.py, test_reports.py |
| FR-09 and FR-10 | Daily marks, repeat submissions, correction window and audit history | test_attendance.py, test_policy.py |
| FR-11 to FR-13 | Leave applications, approval, rejection, cancellation, history and attachments | test_leaves.py |
| FR-14 to FR-18 | Daily, monthly, learner and batch reports with attendance percentages | test_reports.py, test_attendance.py |
| FR-19 | Private notifications and read receipts | test_holidays_notifications.py |
| FR-20 | Excel and CSV report exports with role restrictions | test_reports.py |

For a calculation check, one late day, one absence and half a day present with half a day of approved leave yield 1.5 attended days out of 2.5 countable days, or 60%. A day with no mark stays unmarked. See [reports](reports.md) and [dashboards](dashboards.md).

## Checks before the demo

- Run `python -m unittest discover -s testing -v` from the repository root. These tests use an isolated SQLite database. Verify the routes with MySQL as well.
- As admin, read `GET /admin/correction-policy`. Confirm the intended value and check trainer access using a test batch.
- The Forgot Password flow from section 11 uses a simulated mail service in `test_recovery.py`. Follow the [recovery setup](api.md#recovering-a-forgotten-password) and verify delivery to a controlled mailbox before a live email demo.
- Test each role through the frontend. Keep screen designs, use cases, data flow and ER diagrams, setup instructions and the final demonstration with sample data on the submission checklist.
