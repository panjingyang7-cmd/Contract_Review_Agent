"""Manual review timing: explicit intervals, not inferred reading time."""
from sqlalchemy import select
from .execution import clock, utc
from .models import LegalReviewSession


def summary(db, review):
    rows = db.scalars(select(LegalReviewSession).where(
        LegalReviewSession.review_id == review.id, LegalReviewSession.tenant_id == review.tenant_id)
        .order_by(LegalReviewSession.started_at, LegalReviewSession.id)).all()
    if not rows:
        return {"status": "not_recorded", "total_seconds": None, "sessions": 0}
    stamp = clock(db)
    total = sum(max(0, ((utc(row.ended_at) if row.ended_at else stamp)-utc(row.started_at)).total_seconds())
                for row in rows)
    last = rows[-1]
    status = "running" if any(row.ended_at is None for row in rows) else "completed" if last.close_reason in ("completed", "published") else "paused"
    return {"status": status, "total_seconds": round(total, 3), "sessions": len(rows)}


def close_active(db, review, reason):
    row = db.scalar(select(LegalReviewSession).where(LegalReviewSession.review_id == review.id,
        LegalReviewSession.tenant_id == review.tenant_id, LegalReviewSession.ended_at.is_(None)).with_for_update())
    if row:
        row.ended_at, row.close_reason = clock(db), reason
    return row
