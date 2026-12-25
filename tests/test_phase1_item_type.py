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
