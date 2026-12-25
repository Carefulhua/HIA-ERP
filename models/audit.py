import json

from .db import transaction


def log_audit(conn, user_id, entity_type, entity_id, action, detail=None) -> None:
    """Insert an audit_log row inside the caller's transaction."""
    detail_json = '{}' if detail is None else json.dumps(detail, ensure_ascii=False)
    conn.execute(
        'INSERT INTO audit_log (user_id, entity_type, entity_id, action, detail_json) '
        'VALUES (?, ?, ?, ?, ?)',
        (user_id, entity_type, entity_id, action, detail_json),
    )


def record_audit(user_id, entity_type, entity_id, action, detail=None) -> None:
    """Insert an audit_log row in its own transaction."""
    with transaction() as conn:
        log_audit(conn, user_id, entity_type, entity_id, action, detail)
