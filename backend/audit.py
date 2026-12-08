"""Only explicitly selected metadata is recorded; no request bodies or tokens."""
from .models import AuditEvent


def record(db, user, action, target_id=None, *, tenant_id=None, outcome="success", details=None):
    db.add(AuditEvent(tenant_id=user.tenant_id if user else tenant_id,
        actor_id=user.id if user else None, actor_email=user.email if user else None,
        action=action, target_id=target_id, outcome=outcome, details=details or {}))
