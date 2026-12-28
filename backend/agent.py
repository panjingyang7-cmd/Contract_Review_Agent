import json
import hashlib
import re
from itertools import takewhile
from typing import TypedDict
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator
from uuid import uuid4
from langgraph.graph import StateGraph, START, END
from sqlalchemy import select, delete
from .db import SessionLocal
from .models import Review, Contract, Passage, Finding, Rule, KnowledgeDocument, ReviewRun, EvaluationRun, now
from .parser import parse_document
from .knowledge import retrieve_many
from .llm import ask_json
from .retrieval import HEADING, clause_sections, clause_query
from .config import settings
from .execution import Execution, LeaseLost, owned_target, finish
from .rules import applicable_rules
from .telemetry import instrument, measure, validation_failed


class ReviewState(TypedDict, total=False):
    execution: Execution
    review_id: str
    evaluation_run_id: str
    contract_id: str
    tenant_id: str
    passages: list[dict]
    facts: dict
    rules: list[dict]
    knowledge_snapshot: list[dict]
    knowledge_by_passage: dict[str, list[dict]]
    findings: list[dict]
    summary: str


DEFAULT_CATEGORIES = ["主体与标的", "付款", "交付", "验收", "保密", "违约责任", "争议解决"]
DISPUTE_HEADING = re.compile(r"^[ \t]*(?:争议处理|纠纷解决|纠纷处理)[ \t]*(?:[:：]|\n|$)", re.MULTILINE)
DISPUTE_PROCEDURE = re.compile(
    r"协商(?:解决|处理|不成|未果)|(?:先行?|友好)协商|申请(?:调解|仲裁)|"
    r"提交[^\n。；]{0,40}仲裁|提起诉讼|向[^\n。；]{0,40}法院起诉"
)
FACT_PROMPT = (
    "你是合同信息提取助手。仅依据输入提取，返回 JSON 对象，字段 parties, subject, amount, term, contract_type。"
    "所有字段都填写字符串，不确定时填写空字符串。多个合同主体在 parties 字符串中用分号分隔。"
)
ASSESS_PROMPT = (
    "你是商务合同辅助审阅助手。仅依据给定合同片段、检查项和知识材料分析。"
    "返回 JSON 对象 findings 数组。每项字段 category,severity(high/medium/low),"
    "passage_id,quote,reason,suggestion,evidence_chunk_ids。quote 必须是相应片段的原文子串。"
    "每项还需 rule_ids 数组，只能填写输入 rules 中适用于此发现的 id；category 与所引用规则的 category 一致。"
    "不适用的规则不得据此生成风险；仅依据原文发现但未关联检查项时 rule_ids 返回空数组。"
    "修改建议应符合我方立场。没有提供可支持法律效力判断的知识依据时，不得断言条款违法、无效或不可执行，应提交法务核实。"
    "每条发现只能引用其 passage_id 对应的 knowledge_by_passage 中的 chunk_id。"
    "不得编造法规、条款或编号。"
)


class ContractFacts(BaseModel):
    model_config = ConfigDict(strict=True)
    parties: str = ""
    subject: str = ""
    amount: str = ""
    term: str = ""
    contract_type: str = ""

    @field_validator("parties", mode="before")
    @classmethod
    def join_party_names(cls, value):
        if isinstance(value, list) and all(isinstance(name, str) for name in value):
            return "；".join(name.strip() for name in value if name.strip())
        return value


class RiskDraft(BaseModel):
    model_config = ConfigDict(strict=True)
    category: str = Field(min_length=1, max_length=100)
    severity: Literal["high", "medium", "low"]
    passage_id: str | None = None
    quote: str | None = None
    reason: str = Field(min_length=1)
    suggestion: str = Field(min_length=1)
    evidence_chunk_ids: list[str] = Field(default_factory=list)
    rule_ids: list[str] = Field(default_factory=list)


class RiskBatch(BaseModel):
    model_config = ConfigDict(strict=True)
    findings: list[RiskDraft]


def structured(system, message, schema):
    for attempt in range(2):
        try:
            return schema.model_validate(ask_json(system, message)).model_dump()
        except ValueError as exc:
            validation_failed()
            if attempt:
                raise ValueError("模型输出不符合审阅数据结构，两次尝试均失败") from exc
    raise AssertionError("unreachable")


def provenance(db, tenant_id: str, contract_id: str | None = None) -> dict:
    cfg = settings()
    rules = applicable_rules(db, tenant_id, contract_id)
    documents = db.scalars(select(KnowledgeDocument).where(
        KnowledgeDocument.tenant_id == tenant_id, KnowledgeDocument.active.is_(True))).all()
    return {
        "model": cfg.model_name,
        "model_base_url": cfg.model_base_url,
        "embedding_model": cfg.embedding_model,
        "generation": {"temperature": 0, "response_format": "json_object"},
        "prompts": {"facts": FACT_PROMPT, "assess": ASSESS_PROMPT},
        "prompt_sha256": {
            "facts": hashlib.sha256(FACT_PROMPT.encode()).hexdigest(),
            "assess": hashlib.sha256(ASSESS_PROMPT.encode()).hexdigest(),
        },
        "rules": rules,
        "knowledge": [{"id": d.id, "title": d.title, "version": d.version,
                       "kind": d.kind} for d in documents],
    }


def stage(state: ReviewState, name: str) -> None:
    with SessionLocal.begin() as db:
        _, target = owned_target(db, state["execution"])
        target.stage = name


def extract(state: ReviewState):
    stage(state, "解析合同")
    with SessionLocal.begin() as db:
        owned_target(db, state["execution"])
        contract = db.get(Contract, state["contract_id"])
        if state.get("review_id"):
            existing = db.scalars(select(Passage).where(
                Passage.contract_id == contract.id, Passage.tenant_id == state["tenant_id"]
            ).order_by(Passage.ordinal)).all()
            if existing:
                return {"passages": [{"id": p.id, "locator": p.locator, "text": p.text}
                                     for p in existing]}
        with open(contract.file_path, "rb") as file:
            parsed = parse_document(file.read(), contract.filename)
        if not state.get("review_id"):
            return {"passages": [{"id": str(uuid4()), **p} for p in parsed]}
        rows = [Passage(tenant_id=contract.tenant_id, contract_id=contract.id,
                        ordinal=i, locator=p["locator"], text=p["text"])
                for i, p in enumerate(parsed)]
        db.add_all(rows)
        db.flush()
        return {"passages": [{"id": p.id, "locator": p.locator, "text": p.text} for p in rows]}


def facts(state: ReviewState):
    stage(state, "提取合同要素")
    text = "\n".join(p["text"] for p in state["passages"])[:24000]
    result = structured(FACT_PROMPT, text, ContractFacts)
    return {"facts": {k: str(result.get(k, ""))[:500] for k in
                      ["parties", "subject", "amount", "term", "contract_type"]}}


def context(state: ReviewState):
    stage(state, "匹配规则与知识库")
    with SessionLocal() as db:
        rules = state["rules"] if "rules" in state else applicable_rules(db, state["tenant_id"], state.get("contract_id"))
        documents = db.scalars(select(KnowledgeDocument).where(
            KnowledgeDocument.tenant_id == state["tenant_id"],
            KnowledgeDocument.active.is_(True))).all()
        knowledge_snapshot = [{"id": d.id, "title": d.title, "version": d.version,
                               "kind": d.kind} for d in documents]
        sections = clause_sections(state["passages"])
        evidence_groups = retrieve_many(db, state["tenant_id"],
                                        [clause_query(section) for section in sections])
        knowledge_by_passage = {p["id"]: evidence
                                for section, evidence in zip(sections, evidence_groups)
                                for p in section}
        return {"rules": rules, "knowledge_snapshot": knowledge_snapshot,
                "knowledge_by_passage": knowledge_by_passage}


def assess(state: ReviewState):
    stage(state, "分析条款风险")
    with SessionLocal() as db:
        contract = db.get(Contract, state["contract_id"])
        party, contract_type = contract.party, contract.contract_type
    passages = state["passages"]
    found = []
    # Batching avoids silently dropping the end of a long contract.
    for offset in range(0, len(passages), 20):
        stage(state, "分析条款风险")
        batch = passages[offset:offset + 20]
        payload = {"party": party, "contract_type": contract_type, "facts": state["facts"], "passages": batch,
                   "rules": state["rules"],
                   "knowledge_by_passage": {p["id"]: state["knowledge_by_passage"].get(p["id"], [])
                                            for p in batch}}
        output = structured(ASSESS_PROMPT, json.dumps(payload, ensure_ascii=False), RiskBatch)
        if not isinstance(output.get("findings"), list):
            raise ValueError("模型未返回 findings 数组")
        found.extend(output["findings"])
    return {"findings": found}


def _has_alternate_dispute_clause(passages: list[dict]) -> bool:
    for section in clause_sections(passages):
        text = HEADING.sub("", "\n".join(p["text"] for p in section), count=1)
        heading = DISPUTE_HEADING.search(text)
        if not heading:
            continue
        body_lines = text[heading.end():].splitlines()
        body = "\n".join(takewhile(lambda line: not HEADING.match(line), body_lines))
        if DISPUTE_PROCEDURE.search(body):
            return True
    return False


def validate(state: ReviewState):
    stage(state, "校验依据并生成草稿")
    passage_map = {p["id"]: p for p in state["passages"]}
    output = []
    rule_map = {rule["id"]: rule for rule in state.get("rules", [])}
    for item in state["findings"]:
        if not isinstance(item, dict):
            continue
        pid, quote = item.get("passage_id"), str(item.get("quote") or "").strip()
        valid_passage = isinstance(pid, str) and pid in passage_map
        valid_quote = bool(valid_passage and quote and quote in passage_map[pid]["text"])
        chunk_map = {c["chunk_id"]: c for c in state["knowledge_by_passage"].get(pid, [])} if valid_passage else {}
        ids = item.get("evidence_chunk_ids", [])
        evidence = [chunk_map[i] for i in ids if isinstance(i, str) and i in chunk_map] if isinstance(ids, list) else []
        requested = item.get("rule_ids", [])
        valid_ids = isinstance(requested, list) and all(isinstance(rid, str) for rid in requested)
        refs = [rule_map[rid] for rid in dict.fromkeys(requested)
                if rid in rule_map and rule_map[rid]["category"] == item.get("category")] if valid_ids else []
        invalid_rule = not valid_ids or len(refs) != len(set(requested))
        output.append({"category": str(item.get("category") or "其他")[:100],
                       "severity": item.get("severity") if item.get("severity") in ("high", "medium", "low") else "medium",
                       "passage_id": pid if valid_quote else None, "quote": quote if valid_quote else None,
                       "reason": str(item.get("reason") or "需人工确认"),
                       "suggestion": str(item.get("suggestion") or "请法务复核"),
                       "evidence": [{k: e[k] for k in ("chunk_id", "document_id", "title", "version", "locator", "text")}
                                    for e in evidence], "rule_refs": refs,
                       "needs_verification": (not valid_quote and not evidence) or invalid_rule})
    # Missing categories are prompts to check, never presented as established legal defects.
    passages = state["passages"]
    text = "\n".join(p["text"] for p in passages)
    for category in DEFAULT_CATEGORIES:
        if category in text or any(category in f["category"] for f in output):
            continue
        if category == "争议解决" and _has_alternate_dispute_clause(passages):
            continue
        output.append({"category": category, "severity": "low", "passage_id": None,
                       "quote": None, "reason": "未明确定位到相关条款，请人工核实是否缺漏。",
                       "suggestion": "请核对合同是否已有对应约定。", "evidence": [],
                       "needs_verification": True})
    summary = f"生成 {len(output)} 项审阅发现；全部待法务复核。"
    return {"findings": output, "summary": summary}


def graph():
    builder = StateGraph(ReviewState)
    for name, fn in [("extract", extract), ("facts", facts), ("context", context),
                     ("assess", assess), ("validate", validate)]:
        builder.add_node(name, instrument(name, fn))
    builder.add_edge(START, "extract")
    builder.add_edge("extract", "facts")
    builder.add_edge("facts", "context")
    builder.add_edge("context", "assess")
    builder.add_edge("assess", "validate")
    builder.add_edge("validate", END)
    return builder.compile()


def run_review(execution: Execution) -> None:
    review_id = execution.target_id
    with SessionLocal.begin() as db:
        _, review = owned_target(db, execution)
        review.status, review.stage, review.error = "processing", "开始", None
        for interrupted in db.scalars(select(ReviewRun).where(
                ReviewRun.review_id == review_id, ReviewRun.status == "processing")).all():
            interrupted.status, interrupted.error, interrupted.completed_at = (
                "failed", "工作进程中断，任务已重新领取", now())
        contract = db.get(Contract, review.contract_id)
        run = ReviewRun(id=execution.execution_id, tenant_id=review.tenant_id, review_id=review_id,
                        provenance=provenance(db, review.tenant_id, contract.id))
        db.add(run)
        db.flush()
        run_id, contract_id, tenant_id = run.id, contract.id, review.tenant_id
        rule_snapshot = run.provenance["rules"]
    try:
        result = graph().invoke({"execution": execution, "rules": rule_snapshot, "review_id": review_id, "contract_id": contract_id,
                                 "tenant_id": tenant_id})
        with measure(execution, "persist"), SessionLocal.begin() as db:
            job, review = owned_target(db, execution)
            db.execute(delete(Finding).where(Finding.review_id == review_id))
            db.add_all([Finding(tenant_id=review.tenant_id, review_id=review_id, **f)
                        for f in result["findings"]])
            review.facts, review.rule_snapshot = result["facts"], result["rules"]
            review.summary, review.status, review.stage = result["summary"], "pending_legal", "待法务复核"
            run = db.get(ReviewRun, run_id)
            run.status, run.completed_at = "completed", now()
            run.draft_findings = result["findings"]
            run.provenance = {**run.provenance, "rules": result["rules"],
                              "knowledge": result["knowledge_snapshot"]}
            finish(db, execution, job, "completed")
    except LeaseLost:
        raise
    except Exception as exc:
        with SessionLocal.begin() as db:
            job, review = owned_target(db, execution)
            review.status, review.stage, review.error = "failed", "失败", str(exc)[:1000]
            run = db.get(ReviewRun, run_id)
            run.status, run.error, run.completed_at = "failed", str(exc)[:1000], now()
            finish(db, execution, job, "failed", str(exc)[:1000])
