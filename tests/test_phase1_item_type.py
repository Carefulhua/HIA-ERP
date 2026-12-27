from types import SimpleNamespace
import pytest
import models
import naming_rules


def _rules():
    return [
        SimpleNamespace(category='域控', mid_name='域控', big_name='成品'),
        SimpleNamespace(category='PCBA（不带软件）', mid_name='PCBA（不带软件）', big_name='半成品'),
        SimpleNamespace(category='标签', mid_name='标签', big_name='辅材类'),
        SimpleNamespace(category='电容', mid_name='电容', big_name='电子元器件'),
    ]


def test_item_type_mapping():
    r = _rules()
    assert naming_rules.item_type_for_category('域控', r) == '成品'
    assert naming_rules.item_type_for_category('PCBA（不带软件）', r) == '半成品'
    assert naming_rules.item_type_for_category('标签', r) == '包材'
    assert naming_rules.item_type_for_category('电容', r) == '原材料'
    assert naming_rules.item_type_for_category('不存在', r) == '原材料'
    assert naming_rules.item_type_for_category(None, r) == '原材料'


def test_create_material_derives_and_validates_item_type(app, monkeypatch):
    monkeypatch.setattr(naming_rules, 'item_type_for_category',
                        lambda category: '成品' if category == '域控' else '原材料')
    pid = models.create_material(None, {'part_number': 'P1', 'category': '域控'})
    assert models.get_material(pid)['item_type'] == '成品'
    pid2 = models.create_material(None, {'part_number': 'P2', 'category': '电阻'})
    assert models.get_material(pid2)['item_type'] == '原材料'
    pid3 = models.create_material(None, {'part_number': 'P3', 'item_type': '包材'})
    assert models.get_material(pid3)['item_type'] == '包材'
    with pytest.raises(ValueError, match='无效的物料类型'):
        models.create_material(None, {'part_number': 'P4', 'item_type': '乱七八糟'})


def test_phase1_schema_tables_and_version(app):
    conn = models.get_connection()
    cols = {row[1] for row in conn.execute('PRAGMA table_info(part)')}
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert 'item_type' in cols
    assert {'product_bom', 'product_bom_line'} <= tables
    assert conn.execute('SELECT version FROM schema_version').fetchall()
    versions = {row[0] for row in conn.execute('SELECT version FROM schema_version')}
    assert 1 in versions and 2 in versions
    conn.close()


def test_aicm_item_type_migration_idempotent(app):
    root = models.create_material(None, {'part_number': 'AICM-NT4K1T'})
    pcba = models.create_material(None, {'part_number': 'PCBA w/o SW'})
    other = models.create_material(None, {'part_number': 'OTHER'})
    project_id = models.create_project('AICM', '')
    with models.transaction() as conn:
        conn.execute("INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) VALUES (?, ?, '0', 1, 1)", (root, project_id))
        conn.execute("INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) VALUES (?, ?, '..2', 1, 1)", (pcba, project_id))
        models.init_phase1_schema(conn)
        models.init_phase1_schema(conn)
    assert models.get_material(root)['item_type'] == '成品'
    assert models.get_material(pcba)['item_type'] == '半成品'
    assert models.get_material(other)['item_type'] == '原材料'


def test_init_db_migrates_phase0_database_with_aicm_data(app):
    conn = models.get_connection()
    try:
        for table in ('statement_line', 'statement', 'shipment_line', 'shipment',
                      'outsourcing_receipt', 'outsourcing_material', 'outsourcing_order'):
            conn.execute(f'DROP TABLE IF EXISTS {table}')
        for table in ('reservation', 'demand', 'sales_order_line', 'sales_order', 'customer'):
            conn.execute(f'DROP TABLE IF EXISTS {table}')
        conn.execute('DROP TABLE IF EXISTS product_bom_line')
        conn.execute('DROP TABLE IF EXISTS product_bom')
        conn.execute('ALTER TABLE part DROP COLUMN item_type')
        conn.execute('DELETE FROM schema_version WHERE version IN (2, 3, 4, 5)')
        conn.execute('DELETE FROM bom_line')
        conn.execute('DELETE FROM part')
        conn.execute('DELETE FROM project')
        conn.execute("INSERT INTO project (name) VALUES ('AICM')")
        project_id = conn.execute(
            "SELECT id FROM project WHERE name = 'AICM'"
        ).fetchone()[0]

        def insert_part(part_number):
            cursor = conn.execute(
                'INSERT INTO part (part_number, description, approval_status) '
                "VALUES (?, 'legacy', 'approved')",
                (part_number,),
            )
            return int(cursor.lastrowid)

        root = insert_part('AICM-NT4K1T')
        pcba = insert_part('PCBA w/o SW')
        leaf = insert_part('CAP-100')
        other = insert_part('LEGACY-OTHER')
        conn.execute(
            "INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) "
            "VALUES (?, ?, '0', 1, 1)", (root, project_id)
        )
        conn.execute(
            "INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) "
            "VALUES (?, ?, '.1', 2, 1)", (leaf, project_id)
        )
        conn.execute(
            "INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) "
            "VALUES (?, ?, '..2', 1, 1)", (pcba, project_id)
        )
        conn.commit()

        versions_before = {r[0] for r in conn.execute(
            'SELECT version FROM schema_version'
        )}
        assert versions_before == {1}
        assert 'item_type' not in {
            r[1] for r in conn.execute('PRAGMA table_info(part)')
        }
        users_before = [tuple(r) for r in conn.execute(
            'SELECT id, username, role, is_active FROM users ORDER BY id'
        )]
        assert users_before
    finally:
        conn.close()

    models.init_db()

    conn = models.get_connection()
    try:
        assert 'item_type' in {r[1] for r in conn.execute('PRAGMA table_info(part)')}
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )}
        assert {'product_bom', 'product_bom_line'} <= tables
        assert [tuple(r) for r in conn.execute(
            'SELECT id, username, role, is_active FROM users ORDER BY id'
        )] == users_before

        def item_type(part_id):
            return conn.execute(
                'SELECT item_type FROM part WHERE id = ?', (part_id,)
            ).fetchone()[0]

        assert item_type(root) == '成品'
        assert item_type(pcba) == '半成品'
        assert item_type(leaf) == '原材料'
        assert item_type(other) == '原材料'

        cursor = conn.execute(
            "INSERT INTO part (part_number) VALUES ('DEFAULT-NEW')"
        )
        default_new = int(cursor.lastrowid)
        conn.commit()
        assert item_type(default_new) == '原材料'
        assert {r[0] for r in conn.execute(
            'SELECT version FROM schema_version'
        )} == {1, 2, 3, 4, 5}

        conn.execute(
            "INSERT INTO product_bom (product_part_id, source_type) "
            "VALUES (?, 'custom')", (root,)
        )
        conn.execute(
            'INSERT INTO product_bom_line (product_part_id, child_part_id, qty) '
            'VALUES (?, ?, 2)', (root, leaf)
        )
        conn.commit()
        parts_before = [tuple(r) for r in conn.execute(
            'SELECT id, part_number, item_type FROM part ORDER BY id'
        )]
        projects_before = [tuple(r) for r in conn.execute(
            'SELECT id, name FROM project ORDER BY id'
        )]
        bom_lines_before = [tuple(r) for r in conn.execute(
            'SELECT id, part_id, project_id, level, quantity FROM bom_line ORDER BY id'
        )]
        product_bom_before = [tuple(r) for r in conn.execute(
            'SELECT product_part_id, source_type, project_id FROM product_bom ORDER BY id'
        )]
        product_lines_before = [tuple(r) for r in conn.execute(
            'SELECT product_part_id, child_part_id, qty FROM product_bom_line ORDER BY id'
        )]
    finally:
        conn.close()

    models.init_db()

    conn = models.get_connection()
    try:
        assert [tuple(r) for r in conn.execute(
            'SELECT id, username, role, is_active FROM users ORDER BY id'
        )] == users_before
        assert [tuple(r) for r in conn.execute(
            'SELECT id, part_number, item_type FROM part ORDER BY id'
        )] == parts_before
        assert [tuple(r) for r in conn.execute(
            'SELECT id, name FROM project ORDER BY id'
        )] == projects_before
        assert [tuple(r) for r in conn.execute(
            'SELECT id, part_id, project_id, level, quantity FROM bom_line ORDER BY id'
        )] == bom_lines_before
        assert [tuple(r) for r in conn.execute(
            'SELECT product_part_id, source_type, project_id FROM product_bom ORDER BY id'
        )] == product_bom_before
        assert [tuple(r) for r in conn.execute(
            'SELECT product_part_id, child_part_id, qty FROM product_bom_line ORDER BY id'
        )] == product_lines_before
        assert {r[0] for r in conn.execute(
            'SELECT version FROM schema_version'
        )} == {1, 2, 3, 4, 5}
    finally:
        conn.close()
