# Attendance reports

Install the backend requirements and run `python -m backend` from the project root.
In [Swagger UI](http://127.0.0.1:8000/docs), sign in with **Authorize**, then open **Reports and analytics**.

## Choosing a report

All four endpoints use GET. Set `format` to `json` for the screen, `csv` for a spreadsheet import or `xlsx` for an Excel workbook. Use the optional `batch_id` to select one batch.

| Endpoint | Required inputs | Result |
| --- | --- | --- |
| `/reports/daily` | `attendance_date` in YYYY-MM-DD | Roster, individual marks and day totals |
| `/reports/monthly` | `year`, `month` | One row per learner and batch, plus combined totals |
| `/reports/batches` | `year`, `month` | Each batch's headcount, working days, attendance totals and rates |
| `/reports/learners/{learner_id}` | Learner ID in path, `year`, `month` | Totals, batch history, calendar and leave applications |

Admins can report across the academy. Trainers see only currently assigned batches and dates covered by their assignments. Learners can use the individual endpoint with their own ID. The same rules apply to downloads. The leave list omits private reasons and attachments.

## Reading the totals

- Attendance ends today in India or on the last day of the selected month, whichever comes first. The leave list can include upcoming requests for the month.
- Working days follow enrollment and batch dates. Only dates listed on the holiday calendar are excluded. Add any non-working weekends there.
- A blank mark is UNMARKED. It contributes zero to countable days. PENDING also stays outside the calculation until review.
- Present and late days earn attendance credit. Approved leave is excluded. A half-day of approved leave with the other half present gives 0.5 day of attendance credit and 0.5 day of approved leave.
- Attendance percentage equals 100 × (present + late) ÷ (present + late + absent). A missing denominator gives a null percentage.
- In a combined summary, working_days counts learner-days. The batch field calendar_working_days counts each working date once. The summary counts a learner who transfers only once.
- The batch attendance_percentage uses pooled days. The average_attendance_percentage gives equal weight to each learner with a defined rate.

## Quick check

For a learner with one late day, one absence and one half-day present alongside approved leave, expect 1.5 days attended out of 2.5 countable days, or 60%. Other unmarked dates leave the rate unchanged.

For a CSV import, use the section column to separate Summary from detail rows. Avoid adding the summary into the details. Excel puts each section on a separate sheet.

If a request fails, check the sign-in session (401), account role and assignment (403), enrollment or batch dates (404), and input format or future period (422).
