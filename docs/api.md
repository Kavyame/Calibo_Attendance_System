# Calibo Attendance API

Run `python -m backend` from the project root with the virtual environment active. Open [Swagger UI](http://127.0.0.1:8000/docs) to try requests or [OpenAPI JSON](http://127.0.0.1:8000/openapi.json) for the request schemas. Use application credentials for **Authorize**. MySQL credentials belong in the server terminal only.

## Login and account management

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Check the database connection without signing in. |
| POST | `/auth/login` | Send form fields `username` (registered email) and `password`. Returns a bearer token. |
| GET | `/auth/me` | Read the account ID, name, email and role for the current session. |
| POST | `/auth/change-password` | Change the signed-in account's password. Requires the current password. |
| POST | `/auth/forgot-password` | Request a recovery code by email. No login required. |
| POST | `/auth/reset-password` | Use a recovery code to set a new password. No login required. |
| POST | `/auth/logout` | Revoke the current session. Returns 204. |

Send the bearer token in the Authorization header. Login sessions last 30 minutes. Restarting the development server ends sessions. Clear the client token on logout, a 401 response or a successful password change.

### Changing a password

The endpoint accepts JSON with three required strings. No user ID is accepted. All three roles can change their own password.

| Field | Meaning |
| --- | --- |
| `current_password` | Current application password |
| `new_password` | A different password of 12 to 256 characters. Blank values and the sample placeholder are rejected. |
| `confirm_password` | Exact copy of the new password |

A successful change returns HTTP 200 and ends all existing sessions for that account.

```json
{
  "message": "Password changed. Sign in again.",
  "sign_in_required": true
}
```

| Status | Client action |
| --- | --- |
| 401 | Sign in again. |
| 403 | Check the current password. |
| 409 | The account changed during the request. Sign in again before retrying. |
| 422 | Correct the request fields, password length or confirmation. |

For a manual check, use a dedicated local test account. Sign in, change its password, then retry GET /auth/me with the previous session. Expect 401. Clear the old authorization and sign in again with the new password. Never share Swagger request bodies, generated curl commands, tokens or screenshots containing credentials.

### Recovering a forgotten password

To enable email, set `RECOVERY_SMTP_HOST`, `RECOVERY_SMTP_USER`, `RECOVERY_SMTP_PASSWORD` and `RECOVERY_FROM` in the local `backend/.env` file and restart the server. Use an authorized sender and an SMTP service with implicit TLS on port 465. Keep credentials out of Git. Missing settings produce HTTP 503 on the request endpoint. The rest of the app works without email.

Run `python -m backend.check_smtp` in the active virtual environment to test the SMTP login without sending email. For Gmail, a timeout or dropped connection during connection or login on port 465 triggers one attempt on port 587 using STARTTLS. The app never retries a rejected login or repeats a submission. A rejected resend preserves the previous unexpired code. If the connection drops during submission, delivery is uncertain. Use the new code if it arrives. If no new email arrives, check spam before requesting another code.

1. Send `{"email":"learner@example.com"}` to `POST /auth/forgot-password`, replacing the example with a registered test mailbox you control. With mail configured, a valid request returns 202. The response does not reveal account eligibility or confirm delivery.
2. Send `email`, `code`, `new_password` and `confirm_password` as JSON to `POST /auth/reset-password`. Send the six digits as a string, such as `"001234"`, to preserve leading zeros. Only the latest active code works. It expires after 15 minutes or five failed attempts, including attempts to reuse the current password. An invalid or expired code returns 400. A malformed code returns 422. If a 422 response asks for a different password, correct it and retry with the same code.
3. On HTTP 200, clear any saved session and sign in with the new password. A reset ends all sessions for the account.

The server limits recovery requests to three per address or account and 20 per client IP in 15 minutes. It returns 429 after 30 reset attempts per IP in that period. The development server keeps sessions, recovery codes and counters in memory. Restarting it clears them. Use shared state before running multiple workers.

For offline recovery, a local database operator can stop the API and run `python -m backend.reset_password` for a trainer or learner. This command excludes administrator accounts.

## Academy administration

Only admins can access these operations. Assignment dates include both endpoints.

| Method | Path | Purpose |
| --- | --- | --- |
| GET, POST | `/admin/courses` | List or create courses. |
| PUT | `/admin/courses/{course_id}` | Edit course details. |
| GET, POST | `/admin/batches` | List or create batches. |
| PUT | `/admin/batches/{batch_id}` | Edit dates, course, name or status. |
| GET, POST | `/admin/trainers` | List or create trainers. |
| PUT | `/admin/trainers/{trainer_id}` | Edit the trainer profile. |
| GET, POST | `/admin/learners` | List or create learners. |
| PUT | `/admin/learners/{learner_id}` | Edit the learner profile. |
| PATCH | `/admin/users/{user_id}/status` | Activate or deactivate a trainer or learner. |
| GET, POST | `/admin/learners/{learner_id}/assignments` | View enrollment history or enroll a learner. |
| POST | `/admin/learners/{learner_id}/transfer` | Move a learner from one batch to another. |
| GET, POST | `/admin/trainers/{trainer_id}/assignments` | Read or create trainer assignments. |
| GET, PUT | `/admin/correction-policy` | Read or set `trainer_correction_days` as a nonnegative integer. The default (0) allows only same-day corrections. A value of 1 also allows yesterday. |
| GET, PUT | `/admin/leave-policy` | Read or set trainer decision authority and backdated applications. |
| POST | `/admin/holidays` | Add a non-working date. |
| PATCH, DELETE | `/admin/holidays/{holiday_date}` | Rename or remove a holiday. |

## Batches, attendance and leave

Staff means admins and trainers. Trainer access is limited to assigned batches. Send dates as YYYY-MM-DD. Current enrollments and trainer correction windows use India Standard Time.

| Method | Path | Access and purpose |
| --- | --- | --- |
| GET | `/batches` | Any role. List visible batches. |
| GET | `/batches/{batch_id}/learners` | Staff. Current learner roster. |
| GET | `/attendance/batches/{batch_id}` | Staff. Read the roster for attendance_date before marking. |
| POST | `/attendance/bulk` | Staff. Submit missing marks for a batch and date. |
| PATCH | `/attendance/{attendance_id}` | Staff. Correct a mark within the applicable correction window. |
| GET | `/attendance/{attendance_id}/audit` | Admin. Read correction history. |
| GET | `/attendance/me` | Learner. Read personal marks. Supply year and month together to filter. |
| POST | `/leaves` | Learner. Apply for a full day, date range or a single half-day. |
| GET | `/leaves` | Staff. Filter by batch_id, learner_id, status or on_date. |
| GET | `/leaves/me` | Learner. Read own applications and decisions. |
| PATCH | `/leaves/{leave_id}/cancel` | Learner. Cancel your own pending request. |
| PATCH | `/leaves/{leave_id}/decision` | Admin or authorized trainer. Approve or reject with optional remarks. |
| POST | `/leaves/{leave_id}/attachment` | Learner. Upload a supporting document for your own pending request. |
| GET | `/leaves/{leave_id}/attachment` | Owner or authorized staff. Download the supporting document. |
| GET | `/holidays` | Any role. View the holiday calendar. |

## Notifications, dashboards and reports

Each notification belongs to its recipient. The [dashboard guide](dashboards.md) explains the headcounts and the [report guide](reports.md) covers JSON, CSV and Excel output.

| Method | Path | Access and purpose |
| --- | --- | --- |
| GET | `/notifications/me` | Read the current inbox and unread count. |
| PATCH | `/notifications/{notification_id}/read` | Mark one message read. |
| PATCH | `/notifications/me/read-all` | Mark all unread messages read. |
| GET | `/dashboard/admin` | Admin. Academy overview. |
| GET | `/dashboard/trainer` | Trainer. Assigned batches. |
| GET | `/dashboard/learner` | Learner. Personal attendance and recent activity. |
| GET | `/reports/daily` | Staff. Daily attendance. |
| GET | `/reports/monthly` | Staff. Learner totals by batch. |
| GET | `/reports/batches` | Staff. Compare batch totals and rates. |
| GET | `/reports/learners/{learner_id}` | Staff or the learner. Individual monthly history. |
