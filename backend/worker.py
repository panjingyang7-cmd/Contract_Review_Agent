"""Database-backed worker with fenced execution and short write transactions."""
import time
from datetime import timedelta
from threading import Event, Thread
from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .agent import run_review
from .db import SessionLocal
from .schema import require_current_schema
from .config import settings
from .evaluation import run_evaluation
from .execution import Execution, LeaseLost, abandon, clock, utc, owned_job, owned_target, finish
from .models import EvaluationRun, JobAttempt, Review, ReviewRun, WorkJob, now

LEASE_SECONDS = settings().worker_lease_seconds
HEARTBEAT_SECONDS = settings().worker_heartbeat_seconds
MAX_ATTEMPTS = 3


def enqueue(db: Session, kind: str, target_id: str, tenant_id: str) -> None:
    if kind not in ("review", "evaluation"):
        raise ValueError("未知任务类型")
    job = db.scalar(select(WorkJob).where(WorkJob.kind == kind, WorkJob.target_id == target_id)
                    .with_for_update().execution_options(populate_existing=True))
    if job is None:
        db.add(WorkJob(kind=kind, target_id=target_id, tenant_id=tenant_id))
    else:
        job.status, job.attempts, job.lease_until = "queued", 0, None
        job.worker_id, job.execution_id, job.error, job.updated_at = None, None, None, now()


def seed_legacy_jobs() -> None:
    with SessionLocal.begin() as db:
        for model, kind in ((Review, "review"), (EvaluationRun, "evaluation")):
            for row in db.scalars(select(model).where(model.status == "queued")).all():
                if not db.scalar(select(WorkJob.id).where(WorkJob.kind == kind, WorkJob.target_id == row.id)):
                    enqueue(db, kind, row.id, row.tenant_id)


def claim(worker_id: str) -> Execution | None:
    with SessionLocal.begin() as db:
        stamp = clock(db)
        job = db.scalar(select(WorkJob).where(or_(WorkJob.status == "queued",
            (WorkJob.status == "processing") & (WorkJob.lease_until < stamp)))
            .order_by(WorkJob.created_at, WorkJob.id).with_for_update(skip_locked=True).limit(1))
        if job is None:
            return None
        if job.execution_id:
            previous = db.get(JobAttempt, job.execution_id)
            if previous and previous.status == "processing":
                previous.status, previous.completed_at, previous.error = "lost", stamp, "租约过期，被重新领取"
            previous_run = db.get(ReviewRun, job.execution_id)
            if previous_run and previous_run.status == "processing":
                previous_run.status, previous_run.completed_at, previous_run.error = "failed", stamp, "租约过期，被重新领取"
        target = db.get(Review if job.kind == "review" else EvaluationRun, job.target_id)
        if target is None or target.status not in ("queued", "processing"):
            job.status = "completed" if target and target.status in ("pending_legal", "published", "completed") else "failed"
            job.lease_until, job.updated_at = None, stamp
            return None
        if job.attempts >= MAX_ATTEMPTS:
            job.status, job.error, job.updated_at = "failed", "工作进程多次中断", stamp
            target.status, target.error, target.stage = "failed", job.error, "多次中断"
            return None
        queue_wait = max(0, (stamp-utc(job.updated_at)).total_seconds()*1000) if job.status == "queued" else None
        execution_id = str(uuid4())
        job.status, job.worker_id, job.execution_id = "processing", worker_id, execution_id
        job.attempts += 1
        job.lease_until, job.updated_at = stamp + timedelta(seconds=LEASE_SECONDS), stamp
        db.add(JobAttempt(id=execution_id, job_id=job.id, worker_id=worker_id, started_at=stamp,
            telemetry={"schema_version": 1, "queue_wait_ms": round(queue_wait, 3) if queue_wait is not None else None,
                       "stages": [], "model_calls": []}))
        return Execution(job.id, execution_id, job.kind, job.target_id, job.tenant_id)


def heartbeat(execution: Execution, stop: Event) -> None:
    while not stop.wait(HEARTBEAT_SECONDS):
        try:
            with SessionLocal.begin() as db:
                job = owned_job(db, execution)
                job.lease_until, job.updated_at = clock(db) + timedelta(seconds=LEASE_SECONDS), clock(db)
        except Exception:
            # A lost lease or database outage must never resurrect an expired execution.
            return


def run_once(worker_id: str | None = None) -> bool:
    execution = claim(worker_id or str(uuid4()))
    if execution is None:
        return False
    stop = Event()
    pulse = Thread(target=heartbeat, args=(execution, stop), daemon=True)
    pulse.start()
    try:
        if execution.kind == "review":
            run_review(execution)
        else:
            run_evaluation(execution)
    except LeaseLost:
        abandon(execution)
    except Exception as exc:
        try:
            with SessionLocal.begin() as db:
                job, target = owned_target(db, execution)
                target.status, target.stage, target.error = "failed", "失败", str(exc)[:1000]
                finish(db, execution, job, "failed", str(exc)[:1000])
        except LeaseLost:
            abandon(execution)
    finally:
        stop.set()
        pulse.join(timeout=HEARTBEAT_SECONDS + 1)
    return True


def main() -> None:
    require_current_schema()
    seed_legacy_jobs()
    print("合同审阅工作进程已启动。按 Ctrl+C 结束。", flush=True)
    try:
        while True:
            if not run_once():
                time.sleep(2)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
