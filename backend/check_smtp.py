"""Run python -m backend.check_smtp to check SMTP without sending a message."""

from .recovery import configured, failure_reason, smtp_connection


def main():
    if not configured():
        print("SMTP settings are missing. Check backend/.env.")
        return 1
    try:
        with smtp_connection() as (_, port):
            print(f"SMTP login successful on port {port}. No email sent.")
    except (OSError, ValueError, KeyError) as exc:
        print("SMTP check failed.", failure_reason(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
