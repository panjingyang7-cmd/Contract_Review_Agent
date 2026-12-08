import hashlib
import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4
from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from .config import settings
from .db import session, SessionLocal
from .schema import require_current_schema
from .models import (User, Contract, Review, Passage, Finding, FindingRevision,
                     FindingFeedback, ReviewRun, EvaluationCase, EvaluationRun,
                     Rule, KnowledgeDocument, KnowledgeChunk, WorkJob, now)
from .auth import hasher, current_user, require
from .parser import parse_document, ParseError
from .agent import DEFAULT_CATEGORIES, provenance
from .evaluation import score_findings, compare_findings, METRIC_VERSION
from .knowledge import index_chunks, retrieve
from .llm import ask_json
from .retrieval import relevant_passages
from .worker import enqueue, seed_legacy_jobs
from .operations import router as operations_router
from .security import router as security_router
from .audit import record
from .rules import ContractType, RuleParty, PARTY_CODES
from .models import JobAttempt, LegalReviewSession
from .telemetry import attempt_summary
from .legal_timing import summary as legal_summary, close_active
from .execution import clock
from typing import Literal
from .report_export import build_report, disposition, MEDIA_TYPE, TEMPLATE_VERSION


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = settings()
    if len(cfg.jwt_secret) < 32:
        raise RuntimeError("JWT_SECRET 至少 32 字符")
    require_current_schema()
    with SessionLocal.begin() as db:
        for interrupted in db.scalars(select(Review).where(Review.status == "processing")).all():
            if not db.scalar(select(WorkJob.id).where(WorkJob.kind == "review", WorkJob.target_id == interrupted.id)):
                interrupted.status, interrupted.stage = "failed", "旧任务中断"
                interrupted.error = "旧版任务在服务重启时中断，请发起人重试。"
        for interrupted in db.scalars(select(EvaluationRun).where(EvaluationRun.status == "processing")).all():
            if not db.scalar(select(WorkJob.id).where(WorkJob.kind == "evaluation", WorkJob.target_id == interrupted.id)):
                interrupted.status, interrupted.stage = "failed", "旧任务中断"
                interrupted.error = "旧版评测在服务重启时中断，请重新运行。"
        for old_run in db.scalars(select(EvaluationRun).where(
                EvaluationRun.status == "completed")).all():
            if old_run.predicted_findings is not None and (
                    not old_run.metrics or old_run.metrics.get("metric_version") != METRIC_VERSION):
                case = db.get(EvaluationCase, old_run.case_id)
                old_run.metrics = score_findings(case.expected_findings,
                                                  old_run.predicted_findings)
        feedback_ids = set(db.scalars(select(FindingFeedback.finding_id)).all())
        for revision in db.scalars(select(FindingRevision)).all():
            if revision.finding_id in feedback_ids or revision.before or "category" not in revision.after:
                continue
            finding = db.get(Finding, revision.finding_id)
            if finding and finding.tenant_id == revision.tenant_id:
                db.add(FindingFeedback(tenant_id=revision.tenant_id,
                    finding_id=finding.id, actor_id=revision.actor_id,
                    labels=["missed"], note="历史人工补充条目"))
                feedback_ids.add(finding.id)
    if cfg.bootstrap_admin_password:
        with SessionLocal() as db:
            existing = db.scalar(select(User).where(User.tenant_id == "default", User.email == cfg.bootstrap_admin_email))
            if not existing:
                db.add(User(tenant_id="default", email=cfg.bootstrap_admin_email,
                            password_hash=hasher.hash(cfg.bootstrap_admin_password), role="admin"))
                db.commit()
    with SessionLocal() as db:
        if not db.scalar(select(Rule.id).where(Rule.tenant_id == "default")):
            db.add_all([Rule(tenant_id="default", category=c, instruction=f"核对{c}条款是否清晰、完整且符合我方立场。")
                        for c in DEFAULT_CATEGORIES])
            db.commit()
    seed_legacy_jobs()
    yield


app = FastAPI(title="商务合同辅助审阅 Agent", lifespan=lifespan)
app.include_router(operations_router)
app.include_router(security_router)
app.add_middleware(CORSMiddleware, allow_origins=settings().cors_origins.split(","),
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


class UserBody(BaseModel):
    email: str
    password: str = Field(min_length=10, max_length=256)
    role: str


class RuleBody(BaseModel):
    category: str = Field(min_length=1, max_length=100)
    instruction: str = Field(min_length=1, max_length=6000)
    contract_type: ContractType = "general"
    party: RuleParty = "any"
    version: int | None = Field(default=None, ge=1)
    active: bool = True

    @field_validator("category", "instruction", mode="before")
    @classmethod
    def strip_rule_text(cls, value):
        return value.strip() if isinstance(value, str) else value


class ReviewBody(BaseModel):
    severity: str
    status: str
    reason: str
    suggestion: str
    reviewer_note: str = ""


class FeedbackBody(BaseModel):
    labels: list[str]
    note: str = Field(default="", max_length=1000)


class EvaluationCaseBody(BaseModel):
    review_id: str
    title: str | None = Field(default=None, max_length=255)


class ManualFindingBody(BaseModel):
    category: str
    severity: str
    passage_id: str | None = None
    quote: str | None = None
    reason: str
    suggestion: str
    reviewer_note: str = ""


class ChatBody(BaseModel):
    question: str = Field(min_length=2, max_length=2000)
    contract_id: str | None = None


def contract_for(db: Session, user: User, contract_id: str) -> Contract:
    contract = db.scalar(select(Contract).where(Contract.id == contract_id, Contract.tenant_id == user.tenant_id))
    if not contract or (user.role != "admin" and user.id not in (contract.owner_id, contract.reviewer_id)):
        raise HTTPException(404, "合同不存在")
    return contract


def review_for(db: Session, user: User, review_id: str) -> tuple[Review, Contract]:
    review = db.scalar(select(Review).where(Review.id == review_id, Review.tenant_id == user.tenant_id))
    if not review:
        raise HTTPException(404, "任务不存在")
    return review, contract_for(db, user, review.contract_id)


def review_json(db: Session, review: Review, contract: Contract):
    passages = {p.id: p for p in db.scalars(select(Passage).where(
        Passage.tenant_id == review.tenant_id, Passage.contract_id == contract.id)).all()}
    findings = db.scalars(select(Finding).where(Finding.tenant_id == review.tenant_id,
                                               Finding.review_id == review.id)).all()
    feedback = {row.finding_id: row for row in db.scalars(select(FindingFeedback).where(
        FindingFeedback.tenant_id == review.tenant_id,
        FindingFeedback.finding_id.in_([f.id for f in findings]))).all()} if findings else {}
    last_run = db.scalar(select(ReviewRun).where(ReviewRun.tenant_id == review.tenant_id,
                    ReviewRun.review_id == review.id).order_by(ReviewRun.created_at.desc()))
    def finding_json(f: Finding):
        return {"id": f.id, "category": f.category, "severity": f.severity,
                "locator": passages[f.passage_id].locator if f.passage_id in passages else None,
                "passage_id": f.passage_id, "quote": f.quote, "reason": f.reason,
                "suggestion": f.suggestion, "evidence": f.evidence,
                "rule_refs": f.rule_refs,
                "status": f.status, "reviewer_note": f.reviewer_note,
                "needs_verification": f.needs_verification,
                "feedback_labels": feedback[f.id].labels if f.id in feedback else [],
                "feedback_note": feedback[f.id].note if f.id in feedback else ""}
    effective = [f for f in findings if f.status in ("confirmed", "modified")]
    rejected = [f for f in findings if f.status == "rejected"]
    published = review.status == "published"
    counts = {level: sum(f.severity == level for f in effective)
              for level in ("high", "medium", "low")}
    return {"id": review.id, "contract_id": contract.id, "title": contract.title, "party": contract.party,
            "contract_type": contract.contract_type,
            "status": review.status, "stage": review.stage, "error": review.error,
            "summary": (f"法务确认 {len(effective)} 项风险，驳回 {len(rejected)} 项。" if published else review.summary),
            "facts": review.facts, "rule_snapshot": review.rule_snapshot,
            "provenance": last_run.provenance if last_run else None,
            "telemetry": attempt_summary(db, last_run.id) if last_run else None,
            "legal_timing": legal_summary(db, review),
            "published_at": review.published_at,
            "risk_counts": counts if published else None,
            "findings": [finding_json(f) for f in (effective if published else findings)],
            "rejected_findings": [finding_json(f) for f in rejected] if published else []}


@app.get("/api/health")
def health(): return {"ok": True}


@app.middleware("http")
async def audit_denials(request: Request, call_next):
    response = await call_next(request)
    actor = getattr(request.state, "audit_user", None)
    if actor and response.status_code in (403, 404):
        with SessionLocal.begin() as db:
            record(db, actor, "access.denied", outcome="denied", details={
                "route": getattr(request.scope.get("route"), "path", "unknown"),
                "method": request.method, "status": response.status_code})
    return response


@app.get("/api/users")
def users(user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "business", "legal", "admin")
    query = select(User).where(User.tenant_id == user.tenant_id, User.active.is_(True))
    if user.role == "business": query = query.where(User.role == "legal")
    rows = db.scalars(query).all()
    return [{"id": u.id, "email": u.email, "role": u.role} for u in rows]


@app.post("/api/users")
def create_user(body: UserBody, user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    if body.role not in ("business", "legal", "admin"):
        raise HTTPException(422, "角色无效")
    if db.scalar(select(User.id).where(User.tenant_id == user.tenant_id, User.email == body.email)):
        raise HTTPException(409, "邮箱已存在")
    row = User(tenant_id=user.tenant_id, email=body.email, password_hash=hasher.hash(body.password), role=body.role)
    db.add(row); db.flush()
    record(db, user, "user.created", row.id, details={"role": row.role})
    db.commit()
    return {"id": row.id}


@app.post("/api/contracts")
async def upload_contract(title: str = Form(...), party: str = Form(...),
                          contract_type: ContractType = Form("general"),
                          reviewer_id: str = Form(...), file: UploadFile = File(...),
                          user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "business", "admin")
    if not title.strip() or not party.strip(): raise HTTPException(422, "合同名称和我方立场必填")
    if party not in PARTY_CODES: raise HTTPException(422, "请选择采购方、销售方、甲方或乙方")
    reviewer = db.scalar(select(User).where(User.id == reviewer_id, User.tenant_id == user.tenant_id,
                                           User.role == "legal", User.active.is_(True)))
    if not reviewer: raise HTTPException(422, "请选择本租户法务审核人")
    name = Path(file.filename or "").name
    if Path(name).suffix.lower() not in (".pdf", ".docx"): raise HTTPException(422, "仅支持 PDF 和 DOCX")
    data = await file.read(15 * 1024 * 1024 + 1)
    if len(data) > 15 * 1024 * 1024: raise HTTPException(413, "文件不能超过 15 MB")
    try: parse_document(data, name)
    except ParseError as exc: raise HTTPException(422, str(exc))
    path = settings().storage_path / user.tenant_id / f"{uuid4()}{Path(name).suffix.lower()}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    contract = Contract(tenant_id=user.tenant_id, owner_id=user.id, reviewer_id=reviewer_id,
                        contract_type=contract_type,
                        title=title.strip(), party=party.strip(), filename=name,
                        file_path=str(path), sha256=hashlib.sha256(data).hexdigest())
    db.add(contract); db.flush()
    review = Review(tenant_id=user.tenant_id, contract_id=contract.id)
    db.add(review); db.flush()
    enqueue(db, "review", review.id, user.tenant_id)
    record(db, user, "contract.uploaded", contract.id)
    db.commit()
    return {"contract_id": contract.id, "review_id": review.id}


@app.get("/api/contracts")
def contracts(user: User = Depends(current_user), db: Session = Depends(session)):
    query = select(Contract).where(Contract.tenant_id == user.tenant_id)
    if user.role != "admin": query = query.where((Contract.owner_id == user.id) | (Contract.reviewer_id == user.id))
    rows = db.scalars(query.order_by(Contract.created_at.desc())).all()
    return [{"id": c.id, "title": c.title, "party": c.party, "filename": c.filename,
             "owner_id": c.owner_id, "reviewer_id": c.reviewer_id} for c in rows]


@app.get("/api/contracts/{contract_id}/file")
def download_contract(contract_id: str, user: User = Depends(current_user), db: Session = Depends(session)):
    c = contract_for(db, user, contract_id)
    record(db, user, "contract.downloaded", c.id)
    db.commit()
    return FileResponse(c.file_path, filename=c.filename)


@app.get("/api/reviews")
def reviews(user: User = Depends(current_user), db: Session = Depends(session)):
    query = select(Review, Contract).join(Contract, Review.contract_id == Contract.id).where(
        Review.tenant_id == user.tenant_id, Contract.tenant_id == user.tenant_id)
    if user.role != "admin": query = query.where((Contract.owner_id == user.id) | (Contract.reviewer_id == user.id))
    return [{"id": r.id, "contract_id": c.id, "title": c.title, "status": r.status,
             "stage": r.stage, "created_at": r.created_at} for r, c in db.execute(query.order_by(Review.created_at.desc())).all()]


@app.get("/api/reviews/{review_id}")
def get_review(review_id: str, user: User = Depends(current_user), db: Session = Depends(session)):
    r, c = review_for(db, user, review_id)
    result = review_json(db, r, c)
    if user.role == "business" and r.status != "published":
        result["findings"] = []
        result["rejected_findings"] = []
        result["facts"] = None
        result["summary"] = None
        result["provenance"] = None
        result["rule_snapshot"] = None
        result["telemetry"] = None
        result["legal_timing"] = None
    return result


@app.get("/api/reviews/{review_id}/export.docx")
def export_report(review_id: str, user: User = Depends(current_user), db: Session = Depends(session)):
    r, c = review_for(db, user, review_id)
    if r.status != "published":
        raise HTTPException(409, "仅可导出法务已发布的最终报告")
    report = review_json(db, r, c)
    reviewer = db.scalar(select(User).where(User.id == c.reviewer_id, User.tenant_id == user.tenant_id))
    data = build_report(report, reviewer_email=reviewer.email if reviewer else None, contract_sha256=c.sha256)
    record(db, user, "report.exported", r.id, details={"format": "docx", "template_version": TEMPLATE_VERSION,
        "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
        "confirmed_findings": len(report["findings"]), "rejected_findings": len(report["rejected_findings"])})
    db.commit()
    return Response(data, media_type=MEDIA_TYPE, headers={"Content-Disposition": disposition(c.title),
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@app.post("/api/reviews/{review_id}/retry")
def retry_review(review_id: str, user: User = Depends(current_user), db: Session = Depends(session)):
    r, c = review_for(db, user, review_id)
    if user.id != c.owner_id and user.role != "admin": raise HTTPException(403, "无权重试")
    if r.status != "failed": raise HTTPException(409, "仅失败任务可重试")
    r.status, r.stage, r.error = "queued", "排队中", None
    enqueue(db, "review", r.id, user.tenant_id)
    record(db, user, "review.retried", r.id)
    db.commit()
    return {"status": r.status}


@app.put("/api/reviews/{review_id}/findings/{finding_id}")
def revise_finding(review_id: str, finding_id: str, body: ReviewBody,
                   user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "legal")
    r, c = review_for(db, user, review_id)
    if c.reviewer_id != user.id: raise HTTPException(403, "非指定审核人")
    if r.status != "pending_legal": raise HTTPException(409, "当前不可复核")
    f = db.scalar(select(Finding).where(Finding.id == finding_id, Finding.review_id == r.id,
                                        Finding.tenant_id == user.tenant_id))
    if not f: raise HTTPException(404, "发现不存在")
    if body.severity not in ("high", "medium", "low") or body.status not in ("confirmed", "modified", "rejected"):
        raise HTTPException(422, "复核选项无效")
    before = {k: getattr(f, k) for k in ("severity", "status", "reason", "suggestion", "reviewer_note")}
    after = body.model_dump()
    for k, v in after.items(): setattr(f, k, v)
    db.add(FindingRevision(tenant_id=user.tenant_id, finding_id=f.id, actor_id=user.id,
                           before=before, after=after))
    record(db, user, "finding.reviewed", f.id, details={"status": f.status, "severity": f.severity})
    db.commit()
    return {"id": f.id, "status": f.status}


@app.post("/api/reviews/{review_id}/findings")
def add_finding(review_id: str, body: ManualFindingBody,
                user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "legal")
    r, c = review_for(db, user, review_id)
    if c.reviewer_id != user.id: raise HTTPException(403, "非指定审核人")
    if r.status != "pending_legal": raise HTTPException(409, "当前不可复核")
    if body.severity not in ("high", "medium", "low"):
        raise HTTPException(422, "风险等级无效")
    if body.passage_id:
        passage = db.scalar(select(Passage).where(Passage.id == body.passage_id,
                            Passage.contract_id == c.id, Passage.tenant_id == user.tenant_id))
        if not passage or not body.quote or body.quote not in passage.text:
            raise HTTPException(422, "原文定位无效")
    row = Finding(tenant_id=user.tenant_id, review_id=r.id, category=body.category,
                  severity=body.severity, passage_id=body.passage_id, quote=body.quote,
                  reason=body.reason, suggestion=body.suggestion, reviewer_note=body.reviewer_note,
                  status="confirmed", evidence=[], needs_verification=not bool(body.passage_id))
    db.add(row); db.flush()
    db.add(FindingRevision(tenant_id=user.tenant_id, finding_id=row.id, actor_id=user.id,
                           before={}, after={"category": body.category, "severity": body.severity,
                                             "reason": body.reason, "suggestion": body.suggestion,
                                             "reviewer_note": body.reviewer_note}))
    db.add(FindingFeedback(tenant_id=user.tenant_id, finding_id=row.id,
                           actor_id=user.id, labels=["missed"], note="法务补充的 AI 漏报"))
    record(db, user, "finding.added", row.id)
    db.commit(); return {"id": row.id}


@app.put("/api/reviews/{review_id}/findings/{finding_id}/feedback")
def save_finding_feedback(review_id: str, finding_id: str, body: FeedbackBody,
                          user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "legal")
    review, contract = review_for(db, user, review_id)
    if contract.reviewer_id != user.id: raise HTTPException(403, "非指定审核人")
    if review.status not in ("pending_legal", "published"):
        raise HTTPException(409, "当前不可记录反馈")
    finding = db.scalar(select(Finding).where(Finding.id == finding_id,
                    Finding.review_id == review.id, Finding.tenant_id == user.tenant_id))
    if not finding: raise HTTPException(404, "发现不存在")
    allowed = {"correct", "false_positive", "severity_error", "locator_error", "evidence_error"}
    if not body.labels or len(body.labels) != len(set(body.labels)) or set(body.labels) - allowed:
        raise HTTPException(422, "反馈类型无效")
    if "correct" in body.labels and len(body.labels) > 1:
        raise HTTPException(422, "正确不能与错误类型同时选择")
    if "false_positive" in body.labels and len(body.labels) > 1:
        raise HTTPException(422, "误报不能与其他类型同时选择")
    existing = db.scalar(select(FindingFeedback).where(FindingFeedback.finding_id == finding_id,
                         FindingFeedback.tenant_id == user.tenant_id))
    if existing and "missed" in existing.labels:
        raise HTTPException(422, "人工补充条目自动标记为漏报")
    before = {"feedback_labels": existing.labels, "feedback_note": existing.note} if existing else {}
    if existing:
        existing.labels, existing.note, existing.actor_id, existing.updated_at = (
            body.labels, body.note, user.id, now())
    else:
        db.add(FindingFeedback(tenant_id=user.tenant_id, finding_id=finding_id,
                               actor_id=user.id, labels=body.labels, note=body.note))
    db.add(FindingRevision(tenant_id=user.tenant_id, finding_id=finding_id, actor_id=user.id,
                           before=before, after={"feedback_labels": body.labels,
                                                 "feedback_note": body.note}))
    record(db, user, "finding.feedback", finding_id, details={"labels": body.labels})
    db.commit()
    return {"labels": body.labels, "note": body.note}


@app.get("/api/reviews/{review_id}/legal-timing")
def get_legal_timing(review_id: str, user: User = Depends(current_user), db: Session = Depends(session)):
    r, c = review_for(db, user, review_id)
    if user.role == "business" and r.status != "published":
        raise HTTPException(403, "报告发布前不可查看复核计时")
    return legal_summary(db, r)


@app.post("/api/reviews/{review_id}/legal-timing/{action}")
def legal_timer(review_id: str, action: Literal["start", "pause", "complete"],
                user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "legal")
    r, c = review_for(db, user, review_id)
    if c.reviewer_id != user.id: raise HTTPException(403, "非指定审核人")
    r = db.scalar(select(Review).where(Review.id == r.id).with_for_update().execution_options(populate_existing=True))
    if r.status != "pending_legal": raise HTTPException(409, "仅待法务复核任务可计时")
    active = db.scalar(select(LegalReviewSession).where(LegalReviewSession.review_id == r.id,
        LegalReviewSession.ended_at.is_(None)))
    changed = False
    if action == "start":
        if not active:
            db.add(LegalReviewSession(tenant_id=r.tenant_id, review_id=r.id, actor_id=user.id, started_at=clock(db)))
            changed = True
    elif active:
        close_active(db, r, "completed" if action == "complete" else "paused")
        changed = True
    else:
        last = db.scalar(select(LegalReviewSession).where(LegalReviewSession.review_id == r.id)
                         .order_by(LegalReviewSession.started_at.desc(), LegalReviewSession.id.desc()).limit(1))
        if last is None: raise HTTPException(409, "尚未开始计时")
        if action == "complete" and last.close_reason != "completed":
            last.close_reason = "completed"
            changed = True
    if changed:
        record(db, user, f"legal_timer.{action}", r.id)
    db.commit()
    return legal_summary(db, r)


@app.post("/api/reviews/{review_id}/publish")
def publish(review_id: str, user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "legal")
    r, c = review_for(db, user, review_id)
    if c.reviewer_id != user.id: raise HTTPException(403, "非指定审核人")
    r = db.scalar(select(Review).where(Review.id == r.id).with_for_update().execution_options(populate_existing=True))
    if r.status != "pending_legal": raise HTTPException(409, "当前不可发布")
    pending = db.scalar(select(func.count(Finding.id)).where(Finding.review_id == r.id,
                         Finding.tenant_id == user.tenant_id, Finding.status == "pending"))
    if pending: raise HTTPException(409, "仍有未复核条目")
    if close_active(db, r, "published"):
        record(db, user, "legal_timer.published", r.id)
    r.status, r.stage, r.published_at = "published", "已发布", now()
    record(db, user, "report.published", r.id)
    db.commit()
    return {"status": r.status}


@app.get("/api/evaluations/cases")
def evaluation_cases(user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    rows = db.scalars(select(EvaluationCase).where(
        EvaluationCase.tenant_id == user.tenant_id).order_by(EvaluationCase.created_at.desc())).all()
    return [{"id": c.id, "title": c.title, "source_review_id": c.source_review_id,
             "expected_count": len(c.expected_findings), "created_at": c.created_at}
            for c in rows]


@app.get("/api/evaluations/feedback-summary")
def feedback_summary(user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    rows = db.execute(select(Finding, FindingFeedback).join(
        Review, Finding.review_id == Review.id).outerjoin(
        FindingFeedback, FindingFeedback.finding_id == Finding.id).where(
        Review.tenant_id == user.tenant_id, Review.status == "published",
        Finding.tenant_id == user.tenant_id)).all()
    counts = {key: 0 for key in ("correct", "false_positive", "severity_error",
                                 "locator_error", "evidence_error", "missed")}
    unlabeled = 0
    for _, feedback in rows:
        if not feedback:
            unlabeled += 1
        else:
            for label in feedback.labels:
                if label in counts:
                    counts[label] += 1
    return {"published_findings": len(rows), "unlabeled": unlabeled,
            "labels": counts}


@app.post("/api/evaluations/cases")
def create_evaluation_case(body: EvaluationCaseBody, user: User = Depends(current_user),
                           db: Session = Depends(session)):
    require(user, "admin")
    review, contract = review_for(db, user, body.review_id)
    if review.status != "published": raise HTTPException(409, "仅已发布报告可加入评测集")
    if db.scalar(select(EvaluationCase.id).where(EvaluationCase.tenant_id == user.tenant_id,
                 EvaluationCase.source_review_id == review.id)):
        raise HTTPException(409, "该报告已加入评测集")
    passages = {p.id: p for p in db.scalars(select(Passage).where(
        Passage.tenant_id == user.tenant_id, Passage.contract_id == contract.id)).all()}
    findings = db.scalars(select(Finding).where(Finding.tenant_id == user.tenant_id,
        Finding.review_id == review.id, Finding.status.in_(["confirmed", "modified"]))).all()
    feedback = {f.finding_id: f for f in db.scalars(select(FindingFeedback).where(
        FindingFeedback.tenant_id == user.tenant_id,
        FindingFeedback.finding_id.in_([finding.id for finding in findings]))).all()} if findings else {}
    expected = [{"category": f.category, "severity": f.severity, "quote": f.quote,
                 "reason": f.reason, "suggestion": f.suggestion,
                 "locator": passages[f.passage_id].locator if f.passage_id in passages else None,
                 "evidence_refs": [{"document_id": e["document_id"], "version": e["version"],
                                    "locator": e["locator"]} for e in f.evidence]
                 if f.id in feedback and feedback[f.id].labels == ["correct"] else []}
                for f in findings]
    case = EvaluationCase(tenant_id=user.tenant_id, contract_id=contract.id,
                          source_review_id=review.id, title=(body.title or contract.title).strip(),
                          expected_findings=expected, created_by=user.id)
    db.add(case); db.commit()
    return {"id": case.id, "expected_count": len(expected)}


@app.get("/api/evaluations/runs")
def evaluation_runs(user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    rows = db.execute(select(EvaluationRun, EvaluationCase).join(
        EvaluationCase, EvaluationRun.case_id == EvaluationCase.id).where(
        EvaluationRun.tenant_id == user.tenant_id,
        EvaluationCase.tenant_id == user.tenant_id).order_by(
        EvaluationRun.created_at.desc())).all()
    return [{"id": run.id, "case_id": case.id, "title": case.title,
             "status": run.status, "stage": run.stage, "metrics": run.metrics,
             "provenance": run.provenance, "error": run.error,
             "created_at": run.created_at} for run, case in rows]


@app.post("/api/evaluations/cases/{case_id}/runs")
def create_evaluation_run(case_id: str,
                          user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    case = db.scalar(select(EvaluationCase).where(EvaluationCase.id == case_id,
                     EvaluationCase.tenant_id == user.tenant_id))
    if not case: raise HTTPException(404, "评测样例不存在")
    active = db.scalar(select(EvaluationRun.id).where(EvaluationRun.case_id == case.id,
                       EvaluationRun.tenant_id == user.tenant_id,
                       EvaluationRun.status.in_(["queued", "processing"])))
    if active: raise HTTPException(409, "该样例已有运行中的评测")
    run = EvaluationRun(tenant_id=user.tenant_id, case_id=case.id,
                        provenance=provenance(db, user.tenant_id, case.contract_id))
    db.add(run); db.flush()
    enqueue(db, "evaluation", run.id, user.tenant_id)
    db.commit()
    return {"id": run.id, "status": run.status}


@app.get("/api/evaluations/runs/{run_id}")
def get_evaluation_run(run_id: str, user: User = Depends(current_user),
                       db: Session = Depends(session)):
    require(user, "admin")
    run = db.scalar(select(EvaluationRun).where(EvaluationRun.id == run_id,
                    EvaluationRun.tenant_id == user.tenant_id))
    if not run: raise HTTPException(404, "评测运行不存在")
    case = db.scalar(select(EvaluationCase).where(EvaluationCase.id == run.case_id,
                     EvaluationCase.tenant_id == user.tenant_id))
    job = db.scalar(select(WorkJob).where(WorkJob.kind == "evaluation", WorkJob.target_id == run.id,
                    WorkJob.tenant_id == user.tenant_id))
    return {"id": run.id, "case_id": case.id, "title": case.title,
            "status": run.status, "stage": run.stage, "error": run.error,
            "metrics": run.metrics, "provenance": run.provenance,
            "telemetry": attempt_summary(db, job.execution_id) if job else None,
            "expected_findings": case.expected_findings,
            "predicted_findings": run.predicted_findings,
            "created_at": run.created_at, "completed_at": run.completed_at}


@app.get("/api/evaluations/cases/{case_id}/compare")
def compare_evaluations(case_id: str, baseline: str, candidate: str,
                        user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    if baseline == candidate: raise HTTPException(422, "请选择两次不同的运行")
    case = db.scalar(select(EvaluationCase).where(EvaluationCase.id == case_id, EvaluationCase.tenant_id == user.tenant_id))
    if not case: raise HTTPException(404, "评测样例不存在")
    runs = [db.scalar(select(EvaluationRun).where(EvaluationRun.id == run_id,
                EvaluationRun.case_id == case.id, EvaluationRun.tenant_id == user.tenant_id)) for run_id in (baseline, candidate)]
    if any(run is None for run in runs): raise HTTPException(404, "评测运行不存在或不属于该样例")
    if any(run.status != "completed" for run in runs): raise HTTPException(409, "只能比较已完成的运行")
    before, after = runs
    comparable = bool(before.metrics and after.metrics and before.metrics.get("metric_version") is not None
                      and before.metrics.get("metric_version") == after.metrics.get("metric_version"))
    keys = ["matched", "extra_findings", "missed", "severity_mismatch", "quote_mismatch", "locator_mismatch"]
    deltas = {key: after.metrics[key]-before.metrics[key] for key in keys
              if isinstance(before.metrics.get(key), (int,float)) and isinstance(after.metrics.get(key), (int,float))} if comparable else {}
    configuration_changed = {key: before.provenance.get(key) != after.provenance.get(key)
        for key in ("model", "model_base_url", "prompt_sha256", "rules", "knowledge", "embedding_model")}
    return {"case_id": case.id, "title": case.title, "baseline": get_evaluation_run(before.id, user, db),
            "candidate": get_evaluation_run(after.id, user, db), "metrics_comparable": comparable,
            "deltas": deltas, "configuration_changed": configuration_changed,
            "findings_diff": compare_findings(before.predicted_findings or [], after.predicted_findings or [])}


@app.get("/api/rules")
def rules(user: User = Depends(current_user), db: Session = Depends(session)):
    rows = db.scalars(select(Rule).where(Rule.tenant_id == user.tenant_id)).all()
    return [{"id": x.id, "category": x.category, "instruction": x.instruction,
             "contract_type": x.contract_type, "party": x.party,
             "active": x.active, "version": x.version} for x in rows]


@app.post("/api/rules")
def create_rule(body: RuleBody, user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    row = Rule(tenant_id=user.tenant_id, **body.model_dump(exclude={"version"})); db.add(row); db.flush()
    record(db, user, "rule.created", row.id)
    db.commit()
    return {"id": row.id}


@app.put("/api/rules/{rule_id}")
def update_rule(rule_id: str, body: RuleBody, user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    row = db.scalar(select(Rule).where(Rule.id == rule_id, Rule.tenant_id == user.tenant_id)
                    .with_for_update().execution_options(populate_existing=True))
    if not row: raise HTTPException(404, "检查项不存在")
    if body.version is not None and body.version != row.version:
        raise HTTPException(409, "检查项已被修改，请刷新后再保存")
    row.category, row.instruction, row.active, row.version = body.category, body.instruction, body.active, row.version + 1
    row.contract_type, row.party = body.contract_type, body.party
    record(db, user, "rule.changed", row.id, details={"version": row.version, "active": row.active})
    db.commit(); return {"version": row.version}


@app.get("/api/knowledge")
def knowledge(user: User = Depends(current_user), db: Session = Depends(session)):
    rows = db.scalars(select(KnowledgeDocument).where(KnowledgeDocument.tenant_id == user.tenant_id)).all()
    return [{"id": d.id, "title": d.title, "kind": d.kind, "version": d.version,
             "active": d.active} for d in rows]


@app.post("/api/knowledge")
async def upload_knowledge(title: str = Form(...), kind: str = Form(...), version: str = Form(...),
                           file: UploadFile = File(...), user: User = Depends(current_user),
                           db: Session = Depends(session)):
    require(user, "admin")
    if kind not in ("policy", "template"): raise HTTPException(422, "材料类型无效")
    name = Path(file.filename or "").name
    if Path(name).suffix.lower() not in (".pdf", ".docx"): raise HTTPException(422, "仅支持 PDF 和 DOCX")
    data = await file.read(15 * 1024 * 1024 + 1)
    if len(data) > 15 * 1024 * 1024: raise HTTPException(413, "文件不能超过 15 MB")
    try: parts = parse_document(data, name)
    except ParseError as exc: raise HTTPException(422, str(exc))
    if db.scalar(select(KnowledgeDocument.id).where(KnowledgeDocument.tenant_id == user.tenant_id,
                        KnowledgeDocument.title == title, KnowledgeDocument.version == version)):
        raise HTTPException(409, "同名版本已存在")
    doc = KnowledgeDocument(tenant_id=user.tenant_id, title=title, kind=kind, version=version)
    db.add(doc); db.flush()
    chunks = [KnowledgeChunk(tenant_id=user.tenant_id, document_id=doc.id, ordinal=i,
                             locator=p["locator"], text=p["text"][:4000]) for i, p in enumerate(parts)]
    db.add_all(chunks); db.flush()
    # Model loading and embedding are synchronous and must not block the event loop.
    try: await run_in_threadpool(index_chunks, chunks)
    except Exception as exc:
        db.rollback(); raise HTTPException(503, f"知识库索引失败：{exc}")
    record(db, user, "knowledge.uploaded", doc.id, details={"chunks": len(chunks)})
    db.commit(); return {"id": doc.id, "chunks": len(chunks)}


@app.post("/api/knowledge/{document_id}/deactivate")
def deactivate(document_id: str, user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    doc = db.scalar(select(KnowledgeDocument).where(KnowledgeDocument.id == document_id,
                    KnowledgeDocument.tenant_id == user.tenant_id))
    if not doc: raise HTTPException(404, "材料不存在")
    doc.active = False
    record(db, user, "knowledge.deactivated", doc.id)
    db.commit(); return {"active": False}


@app.post("/api/chat")
def chat(body: ChatBody, user: User = Depends(current_user), db: Session = Depends(session)):
    sources = retrieve(db, user.tenant_id, body.question)
    if body.contract_id:
        contract_for(db, user, body.contract_id)
        parts = db.scalars(select(Passage).where(Passage.contract_id == body.contract_id,
                          Passage.tenant_id == user.tenant_id).order_by(Passage.ordinal)).all()
        selected = relevant_passages([{"id": p.id, "locator": p.locator, "text": p.text}
                                      for p in parts], body.question)
        sources += [{"chunk_id": p["id"], "document_id": body.contract_id, "title": "当前合同",
                     "version": "当前", "locator": p["locator"], "text": p["text"]} for p in selected]
    if not sources: return {"answer": "未找到可引用的授权材料，无法给出可靠回答。", "sources": []}
    labeled = {f"S{i}": source for i, source in enumerate(sources, 1)}
    prompt_sources = [{"source_id": label, "title": source["title"],
                       "version": source["version"], "locator": source["locator"],
                       "text": source["text"]} for label, source in labeled.items()]
    response = ask_json(
        "仅依据 sources 中的 text 回答问题。每条来源都有 source_id，例如 S1。"
        "返回 JSON 对象，格式为 {\"answer\":\"回答\",\"cited_ids\":[\"S1\"]}。"
        "cited_ids 只能填写实际支持回答的 source_id，不得编造。"
        "若材料不足，answer 明确说无法判断，cited_ids 返回空数组。",
        __import__("json").dumps({"question": body.question, "sources": prompt_sources}, ensure_ascii=False))
    cited_ids = response.get("cited_ids", [])
    if isinstance(cited_ids, str):
        cited_ids = [cited_ids]
    cited = [source for label, source in labeled.items()
             if isinstance(cited_ids, list) and label in cited_ids]
    if not cited: return {"answer": "已检索到材料，但模型未给出可核查的来源编号。请提出更具体的问题，或由法务核对。", "sources": []}
    return {"answer": str(response.get("answer", "")), "sources": cited}
