"""Read-only, tenant-scoped task monitoring for administrators."""

from datetime import timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .auth import current_user, require
from .db import session
from .models import Contract, EvaluationCase, EvaluationRun, JobAttempt, Review, User, WorkJob, now

router = APIRouter(prefix="/api/operations", tags=["任务监控"])


@router.get("/jobs/{job_id}/attempts")
def attempts(job_id: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
             user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    job = db.scalar(select(WorkJob).where(WorkJob.id == job_id, WorkJob.tenant_id == user.tenant_id))
    if job is None:
        raise HTTPException(404, "任务不存在")
    total = db.scalar(select(func.count()).select_from(JobAttempt).where(JobAttempt.job_id == job.id))
    rows = db.scalars(select(JobAttempt).where(JobAttempt.job_id == job.id)
                      .order_by(JobAttempt.started_at.desc(), JobAttempt.id).offset(offset).limit(limit)).all()
    return {"total": total, "items": [{"id": row.id, "worker_id": row.worker_id,
        "status": row.status, "started_at": row.started_at, "completed_at": row.completed_at,
        "message": "执行权过期或已被接手" if row.status == "lost" else
                   "执行失败，请查看任务详情" if row.status == "failed" else None} for row in rows]}


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


@router.get("/jobs")
def jobs(status: Literal["queued", "processing", "failed", "completed"] | None = None,
         kind: Literal["review", "evaluation"] | None = None,
         offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
         user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    clock = now()
    scope = WorkJob.tenant_id == user.tenant_id
    summary = {key: 0 for key in ("queued", "processing", "failed", "completed")}
    summary.update(dict(db.execute(select(WorkJob.status, func.count()).where(scope)
                                  .group_by(WorkJob.status)).all()))
    summary["expired"] = db.scalar(select(func.count()).select_from(WorkJob).where(
        scope, WorkJob.status == "processing", WorkJob.lease_until < clock))
    summary["long_waiting"] = db.scalar(select(func.count()).select_from(WorkJob).where(
        scope, WorkJob.status == "queued", WorkJob.updated_at < clock - timedelta(minutes=2)))
    filters = [scope]
    if status:
        filters.append(WorkJob.status == status)
    if kind:
        filters.append(WorkJob.kind == kind)
    total = db.scalar(select(func.count()).select_from(WorkJob).where(*filters))
    rows = db.scalars(select(WorkJob).where(*filters).order_by(
        WorkJob.created_at.desc(), WorkJob.id).offset(offset).limit(limit)).all()
    review_ids = [row.target_id for row in rows if row.kind == "review"]
    evaluation_ids = [row.target_id for row in rows if row.kind == "evaluation"]
    targets = {}
    for review, contract in db.execute(select(Review, Contract).join(
            Contract, Review.contract_id == Contract.id).where(
            Review.tenant_id == user.tenant_id, Contract.tenant_id == user.tenant_id,
            Review.id.in_(review_ids))):
        targets[("review", review.id)] = (contract.title, review.stage)
    for run, case in db.execute(select(EvaluationRun, EvaluationCase).join(
            EvaluationCase, EvaluationRun.case_id == EvaluationCase.id).where(
            EvaluationRun.tenant_id == user.tenant_id, EvaluationCase.tenant_id == user.tenant_id,
            EvaluationRun.id.in_(evaluation_ids))):
        targets[("evaluation", run.id)] = (case.title, run.stage)
    items = []
    for row in rows:
        title, stage = targets.get((row.kind, row.target_id), ("任务目标不可用", "未知"))
        expired = bool(row.status == "processing" and row.lease_until and utc(row.lease_until) < clock)
        waiting = max(0, int((clock - utc(row.updated_at)).total_seconds())) if row.status == "queued" else None
        items.append({"id": row.id, "kind": row.kind, "target_id": row.target_id,
                      "title": title, "stage": stage, "status": row.status,
                      "attempts": row.attempts, "created_at": row.created_at,
                      "updated_at": row.updated_at, "lease_until": row.lease_until,
                      "lease_expired": expired, "waiting_seconds": waiting,
                      "error": "执行失败，请在任务详情核对错误后重试。" if row.error else None})
    return {"summary": summary, "items": items, "total": total,
            "offset": offset, "limit": limit, "checked_at": clock}
