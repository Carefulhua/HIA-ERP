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


def test_stock_lot_notes_column_on_fresh_and_existing_schema(app):
    conn = models.get_connection()
    fresh_cols = {r[1] for r in conn.execute('PRAGMA table_info(stock_lot)')}
    assert 'notes' in fresh_cols
    conn.execute('DROP TABLE stock_lot')
    conn.execute('''
        CREATE TABLE stock_lot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            part_id INTEGER NOT NULL,
            warehouse_id INTEGER NOT NULL,
            lot_no TEXT DEFAULT '',
            qty REAL NOT NULL DEFAULT 0,
            supplier_id INTEGER,
            source_type TEXT DEFAULT '',
            source_id INTEGER,
            received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()

    models.init_db()
    models.init_db()

    conn = models.get_connection()
    migrated_cols = {
        r[1]: r for r in conn.execute('PRAGMA table_info(stock_lot)')
    }
    assert 'notes' in migrated_cols
    assert conn.execute(
        "SELECT COUNT(*) FROM schema_version WHERE version=1"
    ).fetchone()[0] == 1
    conn.close()


def test_insert_materials_stores_null_internal_pn_and_reuses_existing(app):
    project_id = models.create_project('BOM Project')
    models.insert_materials(project_id, [
        {'part_number': 'M-1', 'quantity': 1},
        {'part_number': 'M-2', 'internal_pn': '', 'quantity': 2},
        {'part_number': 'M-3', 'internal_pn': 'IPN-3', 'quantity': 3},
        {'part_number': 'M-3-Copy', 'internal_pn': 'IPN-3', 'quantity': 4},
    ])
    conn = models.get_connection()
    parts = conn.execute(
        'SELECT id, internal_pn FROM part ORDER BY id'
    ).fetchall()
    lines = conn.execute(
        'SELECT bl.part_id, p.internal_pn FROM bom_line bl '
        'JOIN part p ON p.id = bl.part_id WHERE bl.project_id = ? ORDER BY bl.id',
        (project_id,),
    ).fetchall()
    conn.close()
    assert len(parts) == 3
    assert [p['internal_pn'] for p in parts] == [None, None, 'IPN-3']
    assert len(lines) == 4
    assert lines[0]['part_id'] != lines[1]['part_id']
    assert lines[0]['internal_pn'] is None and lines[1]['internal_pn'] is None
    assert lines[2]['part_id'] == lines[3]['part_id'] == parts[2]['id']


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
