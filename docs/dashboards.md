# Dashboard APIs

Sign in with **Authorize** in [Swagger UI](http://127.0.0.1:8000/docs). Open **Dashboards**, choose the GET endpoint for the signed-in role and click **Try it out** and **Execute**. No request body or ID is needed.

| Endpoint | Content |
| --- | --- |
| `/dashboard/admin` | Academy learner and trainer totals, active batch count, today's attendance and overall attendance percentage |
| `/dashboard/trainer` | Current assigned batches, learner counts, today's attendance and attendance percentage per batch |
| `/dashboard/learner` | Learner name and ID, current batch and course, working days, attendance totals and five most recent records |

Each response includes the date in India, a count of pending leave requests visible to the account and the account's unread notification count. A pending request counts once even when it covers multiple days. A future leave request can be pending before its dates count toward attendance.

## Display rules

- Use `today.headcounts` for people and `today.summary` for attendance credits. A learner who attends half a day and takes approved leave for the other half appears in both headcounts and earns 0.5 day in each category. Do not sum these headcounts to get a roster size.
- Late is a separate status and counts as attended. Pending dates, holidays, unmarked time and approved leave are excluded from the percentage denominator.
- The academy rate uses all eligible attendance through today, weighted by countable days. Trainer rates use dates covered by the trainer's assignments for currently assigned batches.
- Learner totals span past and current enrollments. Working days exclude calendar holidays and gaps between batches. Recent attendance omits future dates and unmarked days.
- Display a null percentage as “No countable attendance yet”. A null current batch means there is no enrollment covering today.
- A request without a valid session returns 401. A valid session for a different role returns 403.

## Check with sample data

One absence, one late day and one half-day present with the rest on approved leave yield 1.5 days attended out of 2.5 countable days, or 60%. On the half-day itself, the daily percentage is 100%. Compare the dashboard with the daily report for the same date and the learner's unfiltered attendance history.
