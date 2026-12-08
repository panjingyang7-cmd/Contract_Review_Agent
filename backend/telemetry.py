"""Execution-scoped metadata only: durations, outcomes and reported token counts."""
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import perf_counter

from sqlalchemy import select

from .db import SessionLocal
from .execution import LeaseLost, utc
from .models import JobAttempt

log = logging.getLogger(__name__)


@dataclass
class Trace:
    stage: str
    calls: list = field(default_factory=list)
    validation_failures: int = 0


active_trace: ContextVar[Trace | None] = ContextVar("active_trace", default=None)


def token_counts(usage):
    usage = usage if isinstance(usage, dict) else {}
    return {key: usage[key] if type(usage.get(key)) is int and usage[key] >= 0 else None
            for key in ("prompt_tokens", "completion_tokens", "total_tokens")}


def validation_failed():
    trace = active_trace.get()
    if trace:
        trace.validation_failures += 1


def add_call(model, elapsed_ms, status, usage, error_type=None):
    trace = active_trace.get()
    if trace:
        trace.calls.append({"stage": trace.stage, "model": model, "elapsed_ms": round(elapsed_ms, 3),
            "status": status, "error_type": error_type, **token_counts(usage)})


@contextmanager
def measure(execution, name):
    trace = Trace(name)
    context_token = active_trace.set(trace)
    started, status = perf_counter(), "completed"
    try:
        yield
    except BaseException as exc:
        status = "lost" if isinstance(exc, LeaseLost) else "failed"
        raise
    finally:
        duration = round((perf_counter()-started)*1000, 3)
        active_trace.reset(context_token)
        # This writes only the history belonging to this execution ID, including
        # costs incurred by an execution which subsequently loses its lease.
        try:
            with SessionLocal.begin() as db:
                attempt = db.scalar(select(JobAttempt).where(JobAttempt.id == execution.execution_id,
                    JobAttempt.job_id == execution.job_id).with_for_update().execution_options(populate_existing=True))
                if attempt:
                    data = dict(attempt.telemetry or {"schema_version": 1, "queue_wait_ms": None})
                    data["stages"] = [*data.get("stages", []), {"name": name, "status": status,
                        "duration_ms": duration, "validation_failures": trace.validation_failures}]
                    data["model_calls"] = [*data.get("model_calls", []), *trace.calls]
                    attempt.telemetry = data
        except Exception:
            log.warning("执行计时记录保存失败 execution_id=%s", execution.execution_id)


def instrument(name, function):
    def wrapped(state):
        with measure(state["execution"], name):
            return function(state)
    return wrapped


def attempt_summary(db, execution_id):
    attempt = db.get(JobAttempt, execution_id) if execution_id else None
    if not attempt or attempt.telemetry is None:
        return None
    data = attempt.telemetry
    calls = data.get("model_calls", [])
    known = [call["total_tokens"] for call in calls if call.get("total_tokens") is not None]
    return {"execution_id": attempt.id, "status": attempt.status,
        "queue_wait_ms": data.get("queue_wait_ms"), "stages": data.get("stages", []),
        "execution_ms": max(0, round((utc(attempt.completed_at)-utc(attempt.started_at)).total_seconds()*1000, 3))
            if attempt.completed_at else None,
        "model_calls": calls, "model_call_count": len(calls),
        "model_failures": sum(call["status"] == "failed" for call in calls),
        "known_total_tokens": sum(known) if known else None,
        "calls_missing_usage": len(calls)-len(known),
        "validation_failures": sum(stage.get("validation_failures", 0) for stage in data.get("stages", []))}
