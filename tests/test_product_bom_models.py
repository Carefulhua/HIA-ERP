import sqlite3

import pytest

import models
import models.products as products_model
from models.products import PRODUCT_ITEM_TYPES


def _seed_category(app, mid_name='域控', big_name='成品', prefix='100018',
                   big_code='90', mid_code='00', sub_code='99', last_seq=0):
    with models.transaction() as conn:
        existing = conn.execute(
            'SELECT id FROM category WHERE mid_name = ? ORDER BY id LIMIT 1',
            (mid_name,),
        ).fetchone()
        if existing:
            conn.execute(
                'UPDATE category SET big_name = ?, prefix = ?, last_seq = ? WHERE id = ?',
                (big_name, prefix, last_seq, existing['id']),
            )
            return
        conn.execute(
            '''INSERT INTO category
               (big_code, big_name, mid_code, mid_name, sub_code, sub_name,
                prefix, example, has_attr, last_seq)
               VALUES (?, ?, ?, ?, ?, ?, ?, '', 0, ?)''',
            (big_code, big_name, mid_code, mid_name, sub_code, mid_name,
             prefix, last_seq),
        )


def _create_raw(part_number, **overrides):
    fields = {'part_number': part_number, 'approval_status': 'approved'}
    fields.update(overrides)
    return models.create_material(None, fields)


def _count(table, where='', params=()):
    conn = models.get_connection()
    try:
        sql = f'SELECT COUNT(*) FROM {table}'
        if where:
            sql += f' WHERE {where}'
        return conn.execute(sql, params).fetchone()[0]
    finally:
        conn.close()


def test_product_item_types_constant():
    assert PRODUCT_ITEM_TYPES == ('成品', '半成品')


def test_create_product_uses_naming_sequence(app):
    _seed_category(app)
    pid = models.create_product('域控', 'AICM 成品', description='', created_by=1)
    p = models.get_product(pid)
    assert p is not None
    assert p['item_type'] == '成品'
    assert p['internal_pn'].startswith('100018')
    assert len(p['internal_pn']) == 10
    assert p['approval_status'] == 'approved'
    assert p['category'] == '域控'
    assert p['part_number'] == 'AICM 成品'
    assert p['description'] == 'AICM 成品'
    assert p['unit'] == 'PCS'
    assert p['created_by'] == 1

    pid2 = models.create_product('域控', 'AICM 成品2', description='已填描述')
    p2 = models.get_product(pid2)
    assert p2['internal_pn'] != p['internal_pn']
    assert p2['description'] == '已填描述'

    conn = models.get_connection()
    row = conn.execute(
        "SELECT * FROM audit_log WHERE entity_type='part' AND action='create' "
        "AND entity_id=? ORDER BY id DESC LIMIT 1", (pid,)
    ).fetchone()
    conn.close()
    assert row is not None
    assert '"item_type": "成品"' in row['detail_json']


def test_create_product_half_product_and_custom_unit_notes(app):
    _seed_category(app, mid_name='PCBA（不带软件）', big_name='半成品',
                   prefix='200018')
    pid = models.create_product(
        'PCBA（不带软件）', ' PCBA w/o SW ', description='',
        unit='SET', notes='备注内容', created_by=2,
    )
    p = models.get_product(pid)
    assert p['item_type'] == '半成品'
    assert p['part_number'] == 'PCBA w/o SW'
    assert p['description'] == 'PCBA w/o SW'
    assert p['unit'] == 'SET'
    assert p['notes'] == '备注内容'
    assert p['internal_pn'].startswith('200018')
    assert len(p['internal_pn']) == 10


def test_create_product_rejects_invalid_input(app):
    _seed_category(app)
    _seed_category(app, mid_name='测试原料类', big_name='电子元器件',
                   prefix='950100', big_code='95', mid_code='01', sub_code='00')

    with pytest.raises(ValueError, match='名称不能为空'):
        models.create_product('域控', '')
    with pytest.raises(ValueError, match='名称不能为空'):
        models.create_product('域控', '   ')
    with pytest.raises(ValueError, match='分类不存在'):
        models.create_product('不存在的分类', 'P1')
    with pytest.raises(ValueError, match='只能创建成品或半成品'):
        models.create_product('测试原料类', 'R-1')
    assert _count('part') == 0


def test_create_product_rejects_empty_internal_pn(app, monkeypatch):
    _seed_category(app)
    monkeypatch.setattr(products_model, 'generate_internal_pn', lambda category: '')
    with pytest.raises(ValueError, match='分类未配置取号规则'):
        models.create_product('域控', 'P1')
    assert _count('part') == 0


def test_create_product_translates_internal_pn_collision(app):
    _seed_category(app, last_seq=1)
    _create_raw('EXISTING', internal_pn='1000180002')
    with pytest.raises(ValueError, match='内部料号冲突，请重试'):
        models.create_product('域控', 'NEW-PRODUCT')
    assert _count('part', 'part_number = ?', ('NEW-PRODUCT',)) == 0


def test_get_products_and_get_product_filtering(app):
    p_finished = models.create_material(
        None, {'part_number': 'AICM-FINISH', 'description': 'matrix board',
               'item_type': '成品', 'approval_status': 'approved'}
    )
    p_semi = models.create_material(
        None, {'part_number': 'PCBA-Semi', 'internal_pn': '2000180001',
               'description': '控制板半成品', 'item_type': '半成品',
               'approval_status': 'approved'}
    )
    p_raw = models.create_material(
        None, {'part_number': 'R-RAW', 'description': 'resistor',
               'item_type': '原材料', 'approval_status': 'approved'}
    )
    p_box = models.create_material(
        None, {'part_number': 'BOX', 'description': 'carton',
               'item_type': '包材', 'approval_status': 'approved'}
    )
    leaf = models.create_material(
        None, {'part_number': 'LEAF', 'item_type': '原材料',
               'approval_status': 'approved'}
    )
    models.add_product_bom_line(p_finished, 'LEAF', qty=2)

    rows = models.get_products()
    ids = [r['id'] for r in rows]
    assert ids == [p_semi, p_finished]
    assert p_raw not in ids and p_box not in ids
    assert ids == sorted(ids, reverse=True)

    finished = next(r for r in rows if r['id'] == p_finished)
    semi = next(r for r in rows if r['id'] == p_semi)
    for key in ('id', 'internal_pn', 'part_number', 'description', 'unit',
                'item_type', 'approval_status', 'category', 'created_at'):
        assert key in finished
    assert finished['bom_source_type'] == 'custom'
    assert finished['bom_line_count'] == 1
    assert semi['bom_source_type'] is None
    assert semi['bom_line_count'] == 0

    only_semi = models.get_products(item_type='半成品')
    assert [r['id'] for r in only_semi] == [p_semi]
    assert models.get_products(item_type='原材料') == []

    assert [r['id'] for r in models.get_products(search='aicm')] == [p_finished]
    assert [r['id'] for r in models.get_products(search='pcba')] == [p_semi]
    assert [r['id'] for r in models.get_products(search='2000180001')] == [p_semi]
    assert [r['id'] for r in models.get_products(search='matrix')] == [p_finished]
    assert [r['id'] for r in models.get_products(
        search='控制板', item_type='半成品')] == [p_semi]
    assert models.get_products(search='控制板', item_type='成品') == []
    assert models.get_products(search='no-such') == []

    assert models.get_product(p_semi)['part_number'] == 'PCBA-Semi'
    assert models.get_product(p_raw) is None
    assert models.get_product(9999) is None
    assert leaf not in ids


def test_resolve_part_identifier(app):
    p1 = models.create_material(
        None, {'part_number': 'DUP', 'internal_pn': '5001000001',
               'item_type': '原材料', 'approval_status': 'approved'}
    )
    assert models.resolve_part_identifier('5001000001')['id'] == p1
    assert models.resolve_part_identifier(' 5001000001 ')['id'] == p1
    assert models.resolve_part_identifier('DUP')['id'] == p1

    p2 = models.create_material(
        None, {'part_number': 'DUP', 'internal_pn': '5001000002',
               'item_type': '原材料', 'approval_status': 'approved'}
    )
    with pytest.raises(ValueError, match='多个物料主档') as exc:
        models.resolve_part_identifier('DUP')
    assert '内部料号' in str(exc.value)
    assert '料号 DUP 匹配到多个物料主档' in str(exc.value)
    assert models.resolve_part_identifier('5001000002')['id'] == p2

    assert models.resolve_part_identifier('') is None
    assert models.resolve_part_identifier('   ') is None
    assert models.resolve_part_identifier(None) is None
    assert models.resolve_part_identifier('NOPE') is None


def test_add_line_creates_custom_header_and_lines_with_audit(app):
    product = _create_raw('PROD-1', item_type='成品')
    x = _create_raw('X-1', description='电阻')
    y = _create_raw('Y-1', internal_pn='5001000010')

    line1 = models.add_product_bom_line(
        product, 'X-1', qty=2, loss_rate=0.1, notes='首行', user_id=7
    )
    line2 = models.add_product_bom_line(
        product, '5001000010', qty='3.5', loss_rate='0.05', user_id=8
    )

    assert models.get_product_bom(product)['source_type'] == 'custom'
    assert models.get_product_bom(product)['project_id'] is None
    assert models.get_product_bom(product)['updated_by'] == 8

    lines = models.get_product_bom_lines(product)
    assert [l['id'] for l in lines] == [line1, line2]
    first, second = lines
    assert first['child_part_id'] == x
    assert first['qty'] == 2.0 and first['loss_rate'] == 0.1
    assert first['notes'] == '首行' and first['sort_order'] == 1
    assert first['source_bom_line_id'] is None
    assert first['part_number'] == 'X-1'
    assert first['description'] == '电阻'
    assert first['unit'] == 'PCS'
    assert first['item_type'] == '原材料'
    assert second['child_part_id'] == y
    assert second['qty'] == 3.5 and second['loss_rate'] == 0.05
    assert second['sort_order'] == 2
    assert second['internal_pn'] == '5001000010'

    conn = models.get_connection()
    row = conn.execute(
        "SELECT * FROM audit_log WHERE entity_type='product_bom' "
        "AND action='add_line' AND entity_id=? ORDER BY id LIMIT 1", (product,)
    ).fetchone()
    conn.close()
    assert row is not None
    assert row['user_id'] == 7
    assert str(line1) in row['detail_json']
    assert str(x) in row['detail_json']


def test_add_line_rejects_bad_numbers_self_duplicate_and_missing(app):
    p_ok = _create_raw('P-OK', item_type='成品')
    p_raw = _create_raw('RAW-ONLY', item_type='原材料')
    leaf = _create_raw('LEAF-1')
    other = _create_raw('LEAF-2')

    with pytest.raises(ValueError):
        models.add_product_bom_line(9999, 'LEAF-1')
    with pytest.raises(ValueError, match='成品/半成品'):
        models.add_product_bom_line(p_raw, 'LEAF-1')
    for identifier in ('', '   ', None, 'NO-SUCH'):
        with pytest.raises(ValueError, match='子件料号不存在'):
            models.add_product_bom_line(p_ok, identifier)
    with pytest.raises(ValueError, match='自身'):
        models.add_product_bom_line(p_ok, 'P-OK')

    models.add_product_bom_line(p_ok, 'LEAF-1')
    with pytest.raises(ValueError, match='该子件已存在'):
        models.add_product_bom_line(p_ok, 'LEAF-1')

    for bad_qty in (0, -1, '0', '-2', 'nan', 'inf', float('nan'),
                    float('inf'), True, False, None, '', 'abc'):
        with pytest.raises(ValueError, match='用量必须是大于 0 的数字'):
            models.add_product_bom_line(p_ok, other, qty=bad_qty)

    for bad_loss in (-0.1, 1.1, 'nan', 'inf', float('nan'), float('inf'),
                     True, None, 'abc', ''):
        with pytest.raises(ValueError, match='损耗率必须是 0 到 1 之间的数字'):
            models.add_product_bom_line(p_ok, other, loss_rate=bad_loss)

    # 非法输入未写入任何数据；p_ok 仅有先前成功的一行
    assert [l['child_part_id'] for l in models.get_product_bom_lines(p_ok)] == [leaf]
    assert _count('product_bom', 'product_part_id = ?', (p_ok,)) == 1
    assert _count('product_bom_line', 'product_part_id = ?', (p_ok,)) == 1


def test_add_line_cycle_self_and_bad_numbers(app):
    a = models.create_material(None, {'part_number': 'PROD-A', 'item_type': '成品', 'approval_status': 'approved'})
    pid_pcba = models.create_material(None, {'part_number': 'PCBA-B', 'item_type': '半成品', 'approval_status': 'approved'})
    models.create_material(None, {'part_number': 'R-LEAF', 'approval_status': 'approved'})
    models.add_product_bom_line(a, 'PCBA-B', qty=2)
    with pytest.raises(ValueError, match='循环'):
        models.add_product_bom_line(pid_pcba, 'PROD-A', qty=1)
    with pytest.raises(ValueError, match='自身'):
        models.add_product_bom_line(a, 'PROD-A')
    with pytest.raises(ValueError, match='大于 0'):
        models.add_product_bom_line(a, 'R-LEAF', qty='nan')
    # 失败添加未给 PCBA 留下表头
    assert models.get_product_bom(pid_pcba) is None
    assert models.get_product_bom_lines(pid_pcba) == []


def test_add_line_deep_cycle_detection(app):
    a = _create_raw('CYC-A', item_type='成品')
    b = _create_raw('CYC-B', item_type='半成品')
    c = _create_raw('CYC-C', item_type='半成品')
    models.add_product_bom_line(a, 'CYC-B')
    models.add_product_bom_line(b, 'CYC-C')
    with pytest.raises(ValueError, match='循环引用'):
        models.add_product_bom_line(c, 'CYC-A')
    assert models.get_product_bom(c) is None
    assert models.get_product_bom_lines(c) == []


def test_add_line_converts_project_header_to_custom_preserving_lines(app):
    product = _create_raw('PROJ-PROD', item_type='成品')
    child_x = _create_raw('PX-1')
    child_y = _create_raw('PX-2')
    child_z = _create_raw('PX-3')
    project_id = models.create_project('AICM', '')

    with models.transaction() as conn:
        conn.execute(
            "INSERT INTO product_bom (product_part_id, source_type, project_id, notes) "
            "VALUES (?, 'project', ?, 'keep-notes')",
            (product, project_id),
        )
        conn.execute(
            'INSERT INTO product_bom_line (product_part_id, child_part_id, qty, '
            'loss_rate, notes, sort_order, source_bom_line_id) '
            'VALUES (?, ?, 5, 0, ?, 1, 101)',
            (product, child_x, 'orig-x'),
        )
        conn.execute(
            'INSERT INTO product_bom_line (product_part_id, child_part_id, qty, '
            'loss_rate, notes, sort_order, source_bom_line_id) '
            'VALUES (?, ?, 6, 0, ?, 2, 102)',
            (product, child_y, 'orig-y'),
        )
        before_ids = [r['id'] for r in conn.execute(
            'SELECT id FROM product_bom_line WHERE product_part_id = ? '
            'ORDER BY sort_order', (product,)
        ).fetchall()]

    new_line_id = models.add_product_bom_line(product, 'PX-3', qty=4, user_id=9)

    header = models.get_product_bom(product)
    assert header['source_type'] == 'custom'
    assert header['project_id'] is None
    assert header['updated_by'] == 9
    assert header['notes'] == 'keep-notes'

    lines = models.get_product_bom_lines(product)
    assert [l['id'] for l in lines] == before_ids + [new_line_id]
    assert [(l['child_part_id'], l['qty'], l['sort_order'],
             l['source_bom_line_id']) for l in lines] == [
        (child_x, 5.0, 1, 101),
        (child_y, 6.0, 2, 102),
        (child_z, 4.0, 3, None),
    ]
    assert lines[0]['notes'] == 'orig-x'
    assert lines[1]['notes'] == 'orig-y'


def test_delete_line_and_clear_header_when_last_line_removed(app):
    product = _create_raw('DEL-PROD', item_type='半成品')
    x = _create_raw('DX-1')
    y = _create_raw('DY-1')
    line1 = models.add_product_bom_line(product, 'DX-1', qty=1, user_id=1)
    line2 = models.add_product_bom_line(product, 'DY-1', qty=2, user_id=1)

    with pytest.raises(ValueError, match='不存在'):
        models.delete_product_bom_line(9999)
    with pytest.raises(ValueError, match='不存在'):
        models.delete_product_bom_line(line1, product_part_id=9999)
    assert len(models.get_product_bom_lines(product)) == 2

    models.delete_product_bom_line(line1, product_part_id=product, user_id=5)
    lines = models.get_product_bom_lines(product)
    assert [l['child_part_id'] for l in lines] == [y]
    assert models.get_product_bom(product) is not None

    models.delete_product_bom_line(line2, user_id=5)
    assert models.get_product_bom_lines(product) == []
    assert models.get_product_bom(product) is None

    conn = models.get_connection()
    rows = conn.execute(
        "SELECT * FROM audit_log WHERE entity_type='product_bom' "
        "AND action='delete_line' AND entity_id=? ORDER BY id", (product,)
    ).fetchall()
    conn.close()
    assert len(rows) == 2
    assert str(line1) in rows[0]['detail_json']
    assert str(x) in rows[0]['detail_json']
    assert str(line2) in rows[1]['detail_json']
    assert str(y) in rows[1]['detail_json']
    assert rows[0]['user_id'] == 5


def test_delete_line_from_project_sourced_bom_marks_custom_and_blocks_restore(app):
    root = _create_raw('DEL-ROOT', item_type='成品')
    pcba = _create_raw('DEL-PCBA', item_type='半成品')
    leaf_a = _create_raw('DEL-A')
    leaf_x = _create_raw('DEL-X')
    leaf_y = _create_raw('DEL-Y')
    project_id = models.create_project('AICM', '')
    with models.transaction() as conn:
        conn.execute(
            "INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) "
            "VALUES (?, ?, '0', 1, 1)", (root, project_id)
        )
        conn.execute(
            "INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) "
            "VALUES (?, ?, '.1', 2, 1)", (leaf_a, project_id)
        )
        conn.execute(
            "INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) "
            "VALUES (?, ?, '..2', 1, 1)", (pcba, project_id)
        )
        conn.execute(
            "INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) "
            "VALUES (?, ?, '...3', 3, 1)", (leaf_x, project_id)
        )
        conn.execute(
            "INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) "
            "VALUES (?, ?, '...3', 4, 1)", (leaf_y, project_id)
        )

    models.apply_project_bom_sync(project_id, root, user_id=1)
    pcba_lines = models.get_product_bom_lines(pcba)
    assert [(l['child_part_id'], l['qty']) for l in pcba_lines] == [
        (leaf_x, 3.0), (leaf_y, 4.0),
    ]
    assert models.get_product_bom(pcba)['source_type'] == 'project'

    models.delete_product_bom_line(pcba_lines[0]['id'], product_part_id=pcba,
                                   user_id=7)
    header = models.get_product_bom(pcba)
    assert header['source_type'] == 'custom'
    assert header['project_id'] is None
    assert header['updated_by'] == 7
    remaining = models.get_product_bom_lines(pcba)
    assert [l['child_part_id'] for l in remaining] == [leaf_y]

    preview = models.preview_project_bom_sync(project_id, root)
    assert preview['target_custom'] is False
    assert [g['product_part_id'] for g in preview['groups']] == [root]
    assert preview['skip_custom'] == [{
        'product_part_id': pcba,
        'part_number': 'DEL-PCBA',
        'description': '',
    }]
    models.apply_project_bom_sync(project_id, root, user_id=2)
    assert [l['child_part_id'] for l in models.get_product_bom_lines(pcba)] == [leaf_y]
    assert models.get_product_bom(pcba)['source_type'] == 'custom'
    assert models.get_product_bom(pcba)['project_id'] is None

    models.delete_product_bom_line(remaining[0]['id'], product_part_id=pcba,
                                   user_id=7)
    assert models.get_product_bom(pcba) is None
    assert models.get_product_bom_lines(pcba) == []


def test_get_product_bom_absent(app):
    product = _create_raw('NO-BOM', item_type='成品')
    assert models.get_product_bom(product) is None
    assert models.get_product_bom_lines(product) == []
    assert models.get_product_bom(9999) is None
