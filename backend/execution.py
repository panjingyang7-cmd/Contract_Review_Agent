"""All business writes by workers must hold the current job row lock."""
from dataclasses import dataclass
from datetime import timezone

from sqlalchemy import func, select

from .db import SessionLocal
from .models import EvaluationRun, JobAttempt, Review, ReviewRun, WorkJob, now


class LeaseLost(RuntimeError):
    pass


@dataclass(frozen=True)
class Execution:
    job_id: str
    execution_id: str
    kind: str
    target_id: str
    tenant_id: str


def clock(db):
    return db.scalar(select(func.clock_timestamp())) if db.bind.dialect.name == "postgresql" else now()


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def owned_job(db, execution):
    job = db.scalar(select(WorkJob).where(WorkJob.id == execution.job_id)
                    .with_for_update().execution_options(populate_existing=True))
    if (job is None or job.status != "processing" or job.execution_id != execution.execution_id
            or job.kind != execution.kind or job.target_id != execution.target_id
            or job.tenant_id != execution.tenant_id or not job.lease_until
            or utc(job.lease_until) <= clock(db)):
        raise LeaseLost("本次执行已失去任务租约，禁止写入")
    return job


def owned_target(db, execution):
    job = owned_job(db, execution)
    model = Review if execution.kind == "review" else EvaluationRun
    target = db.scalar(select(model).where(model.id == execution.target_id,
                         model.tenant_id == execution.tenant_id).with_for_update()
                         .execution_options(populate_existing=True))
    if target is None or target.status not in ("queued", "processing"):
        raise LeaseLost("任务已进入复核或终态，禁止后台覆盖")
    return job, target


def finish(db, execution, job, status, error=None):
    job.status, job.error, job.lease_until, job.updated_at = status, error, None, clock(db)
    attempt = db.get(JobAttempt, execution.execution_id)
    if attempt:
        attempt.status, attempt.error, attempt.completed_at = status, error, clock(db)


def abandon(execution):
    # History only. A stale execution must never change the target or queue status.
    with SessionLocal.begin() as db:
        attempt = db.scalar(select(JobAttempt).where(JobAttempt.id == execution.execution_id)
                            .with_for_update().execution_options(populate_existing=True))
        if attempt and attempt.status == "processing":
            attempt.status, attempt.error, attempt.completed_at = "lost", "执行权已失效", clock(db)
        run = db.get(ReviewRun, execution.execution_id)
        if run and run.status == "processing":
            run.status, run.error, run.completed_at = "failed", "执行权已失效", clock(db)
