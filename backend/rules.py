"""Explicit applicability, independent of the model's contract classification."""
from typing import Literal
from sqlalchemy import or_, select
from .models import Contract, Rule

ContractType = Literal["general", "purchase", "sales"]
RuleParty = Literal["any", "buyer", "seller", "party_a", "party_b"]
PARTY_CODES = {"采购方":"buyer", "销售方":"seller", "甲方":"party_a", "乙方":"party_b"}


def applicable_rules(db, tenant_id, contract_id=None):
    contract = db.get(Contract, contract_id) if contract_id else None
    if contract is not None and contract.tenant_id != tenant_id:
        raise ValueError("合同租户不匹配")
    contract_type = contract.contract_type if contract else "general"
    party = PARTY_CODES.get(contract.party, "any") if contract else "any"
    rows = db.scalars(select(Rule).where(Rule.tenant_id == tenant_id, Rule.active.is_(True),
        or_(Rule.contract_type == "general", Rule.contract_type == contract_type),
        or_(Rule.party == "any", Rule.party == party)).order_by(Rule.id)).all()
    return [{"id": row.id, "version": row.version, "category": row.category,
             "instruction": row.instruction, "contract_type": row.contract_type,
             "party": row.party} for row in rows]
