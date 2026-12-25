import json
import sqlite3

import pytest

import models
import models.db as db_module
from models import log_audit, next_document_number, transaction


def test_models_package_reexports_existing_api():
    assert callable(models.get_projects)
    assert callable(models.create_material)
    assert callable(models.get_connection)
    assert callable(models.transaction)


def test_init_db_creates_phase0_schema_idempotently(app):
    models.init_db()
    models.init_db()
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'warehouse', 'stock_lot', 'stock_move', 'audit_log', 'sequence',
            'schema_version'} <= tables
    assert conn.execute("SELECT COUNT(*) FROM warehouse WHERE code='WH-MAIN'").fetchone()[0] == 1
    cols = {r[1] for r in conn.execute('PRAGMA table_info(purchase_order)')}
    assert {'approved_by', 'approved_at', 'source_type', 'source_ref', 'created_by'} <= cols
    assert conn.execute('SELECT COUNT(*) FROM schema_version WHERE version=1').fetchone()[0] == 1
    conn.close()


def test_connection_sets_busy_timeout(app):
    conn = models.get_connection()
    assert conn.execute('PRAGMA busy_timeout').fetchone()[0] == 5000
    conn.close()


def test_transaction_closes_connection_when_begin_fails(monkeypatch):
    class FakeConn:
        def __init__(self):
            self.closed = False
            self.rolled_back = False

        def execute(self, sql):
            raise sqlite3.OperationalError('database is locked')

        def rollback(self):
            self.rolled_back = True

        def close(self):
            self.closed = True

    fake = FakeConn()
    monkeypatch.setattr(db_module, 'get_connection', lambda: fake)
    with pytest.raises(sqlite3.OperationalError, match='database is locked'):
        with db_module.transaction():
            pass
    assert fake.rolled_back
    assert fake.closed


def test_next_document_number_increments_per_type(app):
    with transaction() as conn:
        first = next_document_number(conn, 'po', 'PO')
        second = next_document_number(conn, 'po', 'PO')
        other = next_document_number(conn, 'os', 'OS')
    assert first.startswith('PO-') and first.endswith('-001')
    assert second.endswith('-002') and other.startswith('OS-') and other.endswith('-001')


def test_log_audit_persists_detail(app):
    with transaction() as conn:
        log_audit(conn, 7, 'purchase_order', 3, 'approve', {'status': '已下单'})
    conn = models.get_connection()
    row = conn.execute("SELECT * FROM audit_log WHERE entity_type='purchase_order'").fetchone()
    conn.close()
    assert row['user_id'] == 7 and row['entity_id'] == 3 and row['action'] == 'approve'
    assert json.loads(row['detail_json']) == {'status': '已下单'}
