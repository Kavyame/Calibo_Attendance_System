"""Personal inbox for the messages created by leave decisions."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text

from .admin import DB, lock_row, write
from .auth import User, current_user

router = APIRouter(prefix="/notifications", tags=["Notifications"])
SignedIn = Annotated[User, Depends(current_user)]


@router.get("/me")
def my_notifications(db: DB, user: SignedIn, unread_only: bool = False,
                     limit: int = Query(50, ge=1, le=100),
                     before_id: int | None = Query(None, gt=0)):
    """Newest first. Use next_before_id as before_id to load the next page."""
    params = {"uid": user.user_id, "size": limit + 1}
    unread = db.scalar(text("""
        SELECT COUNT(*) FROM notifications WHERE recipient_id=:uid AND read_at IS NULL
    """), params)
    query = """
        SELECT notification_id, leave_id, message, created_at, read_at
        FROM notifications WHERE recipient_id=:uid
    """
    if unread_only:
        query += " AND read_at IS NULL"
    if before_id is not None:
        query += " AND notification_id < :before"
        params["before"] = before_id
    rows = db.execute(text(query + " ORDER BY notification_id DESC LIMIT :size"),
                      params).mappings().all()
    return {"unread_count": unread, "notifications": rows[:limit],
            "next_before_id": rows[limit - 1]["notification_id"] if len(rows) > limit else None}


@router.patch("/{notification_id}/read")
def mark_read(notification_id: int, db: DB, user: SignedIn):
    """Mark a personal message read once, preserving the original read time on retry."""
    params = {"id": notification_id, "uid": user.user_id}
    target = " WHERE notification_id=:id AND recipient_id=:uid"
    query = "SELECT notification_id, read_at FROM notifications" + target
    with write(db):
        row = lock_row(db, query, params, "Notification")
        if row["read_at"] is None:
            db.execute(text("UPDATE notifications SET read_at=CURRENT_TIMESTAMP" + target), params)
            row = db.execute(text(query), params).mappings().one()
    return row


@router.patch("/me/read-all")
def mark_all_read(db: DB, user: SignedIn):
    """Mark only this user's unread messages as read."""
    with write(db):
        result = db.execute(text("""
            UPDATE notifications SET read_at=CURRENT_TIMESTAMP
            WHERE recipient_id=:uid AND read_at IS NULL
        """), {"uid": user.user_id})
    return {"marked_read": result.rowcount}
