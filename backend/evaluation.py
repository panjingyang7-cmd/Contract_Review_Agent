"""Run fixed, legally reviewed contracts against the current review pipeline."""

import re
from sqlalchemy import select

from .agent import graph, provenance
from .db import SessionLocal
from .models import Contract, EvaluationCase, EvaluationRun, now
from .execution import Execution, LeaseLost, owned_target, finish
from .telemetry import measure

METRIC_VERSION = 3
PDF_PAGE_LOCATOR = re.compile(r"第\d+页")


def _clean(value: str | None) -> str:
    return re.sub(r"\s+", "", value or "")


def _quote_mismatch(expected: str | None, actual: str | None) -> bool:
    target, excerpt = _clean(expected), _clean(actual)
    return bool(target and (not excerpt or (target not in excerpt and excerpt not in target)))


def match_findings(expected: list[dict], predicted: list[dict]):
    """Match findings by category and source; never let a category alone hide a miss."""
    pairs = []
    for ei, target in enumerate(expected):
        target_quote = _clean(target.get("quote"))
        locator = target.get("locator")
        page_level = bool(locator and PDF_PAGE_LOCATOR.fullmatch(locator))
        for pi, actual in enumerate(predicted):
            if target["category"] != actual["category"]:
                continue
            actual_quote = _clean(actual.get("quote"))
            same_quote = bool(target_quote and target_quote == actual_quote)
            matching_locator = bool(locator and locator == actual.get("locator"))
            if matching_locator and page_level:
                # A PDF page can contain multiple clauses of the same category.
                matching_locator = bool(target_quote and actual_quote and
                                        (target_quote in actual_quote or actual_quote in target_quote))
            both_unlocated = (not locator and not actual.get("locator")
                              and _clean(target.get("reason")) == _clean(actual.get("reason")))
            if same_quote or matching_locator or both_unlocated:
                pairs.append((int(same_quote) * 2 + int(matching_locator), ei, pi))
    used_expected, used_predicted, matched = set(), set(), []
    for _, ei, pi in sorted(pairs, reverse=True):
        if ei not in used_expected and pi not in used_predicted:
            used_expected.add(ei)
            used_predicted.add(pi)
            matched.append((expected[ei], predicted[pi]))
    return used_expected, used_predicted, matched


def score_findings(expected: list[dict], predicted: list[dict]) -> dict:
    used_expected, used_predicted, matched = match_findings(expected, predicted)
    correct_level = sum(e.get("severity") == p.get("severity") for e, p in matched)
    quote_mismatch = sum(_quote_mismatch(e.get("quote"), p.get("quote"))
                         for e, p in matched)
    locator_mismatch = sum(bool(e.get("locator") and
                                e.get("locator") != p.get("locator"))
                           for e, p in matched)
    citation_pairs = [(e, p) for e, p in matched if e.get("evidence_refs")]
    citation_matches = sum(bool({(s["document_id"], s["version"], s["locator"])
                                 for s in e["evidence_refs"]} &
                                {(s["document_id"], s["version"], s["locator"])
                                 for s in p.get("evidence", [])})
                           for e, p in citation_pairs)
    return {
        "metric_version": METRIC_VERSION,
        "expected": len(expected), "predicted": len(predicted), "matched": len(matched),
        "extra_findings": len(predicted) - len(used_predicted),
        "missed": len(expected) - len(used_expected),
        "severity_mismatch": len(matched) - correct_level,
        "quote_mismatch": quote_mismatch,
        "locator_mismatch": locator_mismatch,
        "cited_findings": sum(bool(item.get("evidence")) for item in predicted),
        "citation_reference_cases": len(citation_pairs),
        "citation_reference_matches": citation_matches,
        "citation_match_rate": round(citation_matches / len(citation_pairs), 3)
        if citation_pairs else None,
        "precision": round(len(matched) / len(predicted), 3) if predicted else None,
        "recall": round(len(matched) / len(expected), 3) if expected else None,
    }


def compare_findings(baseline, candidate):
    used_before, used_after, matched = match_findings(baseline, candidate)
    new = [item for i, item in enumerate(candidate) if i not in used_after]
    missing = [item for i, item in enumerate(baseline) if i not in used_before]
    changed = [{"before": before, "after": after} for before, after in matched
               if any(before.get(key) != after.get(key) for key in
                      ("severity", "quote", "locator", "reason", "suggestion", "rule_refs", "evidence"))]
    return {"new": new[:50], "not_reproduced": missing[:50], "changed": changed[:50],
            "counts": {"new": len(new), "not_reproduced": len(missing), "changed": len(changed)}}


def run_evaluation(execution: Execution) -> None:
    run_id = execution.target_id
    with SessionLocal.begin() as db:
        _, run = owned_target(db, execution)
        case = db.get(EvaluationCase, run.case_id)
        contract = db.get(Contract, case.contract_id)
        run.provenance = provenance(db, run.tenant_id, contract.id)
        rules = run.provenance["rules"]
        run.status, run.stage = "processing", "开始"
        tenant_id, contract_id = run.tenant_id, contract.id
        expected = case.expected_findings
    try:
        result = graph().invoke({"execution": execution, "rules": rules, "evaluation_run_id": run_id,
                                 "tenant_id": tenant_id, "contract_id": contract_id})
        locators = {p["id"]: p["locator"] for p in result["passages"]}
        predicted = [{**finding, "locator": locators.get(finding.get("passage_id"))}
                     for finding in result["findings"]]
        metrics = score_findings(expected, predicted)
        with measure(execution, "persist"), SessionLocal.begin() as db:
            job, run = owned_target(db, execution)
            run.status, run.stage, run.completed_at = "completed", "完成", now()
            run.metrics, run.predicted_findings = metrics, predicted
            run.provenance = {**run.provenance, "rules": result["rules"],
                              "knowledge": result["knowledge_snapshot"]}
            finish(db, execution, job, "completed")
    except LeaseLost:
        raise
    except Exception as exc:
        with SessionLocal.begin() as db:
            job, run = owned_target(db, execution)
            run.status, run.stage, run.error = "failed", "失败", str(exc)[:1000]
            run.completed_at = now()
            finish(db, execution, job, "failed", str(exc)[:1000])
