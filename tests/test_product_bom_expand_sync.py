import json

import pytest

import models


def _create_raw(part_number, **overrides):
    fields = {'part_number': part_number, 'approval_status': 'approved'}
    fields.update(overrides)
    return models.create_material(None, fields)


def _seed_aicm():
    """AICM 形状：root 成品 level 0；2 个 .1 原料；无 .1 父行的 ..2 PCBA 半成品；
    PCBA 下 ...3 原料含 2 行重复子件。"""
    root = _create_raw(
        'AICM-NT4K1T', item_type='成品', internal_pn='1000180026',
        description='AICM Base Model', unit='SET',
    )
    pcba = _create_raw(
        'PCBA w/o SW', item_type='半成品', internal_pn='2000220001',
        description='PCBA 板', unit='PCS',
    )
    leaf_a = _create_raw(
        'CAP-100', item_type='原材料', internal_pn='5001000001',
        description='电容 100uF', unit='PCS',
    )
    leaf_b = _create_raw(
        'RES-10K', item_type='原材料', internal_pn='5001000002',
        description='电阻 10K', unit='PCS',
    )
    leaf_x = _create_raw(
        'IC-CHIP', item_type='原材料', internal_pn='5001000003',
        description='主控芯片', unit='PCS',
    )
    leaf_y = _create_raw(
        'CONN-USB', item_type='原材料', internal_pn='5001000004',
        description='USB 连接器', unit='PCS',
    )
    project_id = models.create_project('AICM', '')

    bom_ids = {}
    with models.transaction() as conn:
        def add(key, part_id, level, qty):
            cursor = conn.execute(
                'INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) '
                'VALUES (?, ?, ?, ?, 1)',
                (part_id, project_id, level, qty),
            )
            bom_ids[key] = int(cursor.lastrowid)

        add('root', root, '0', 1)
        add('leaf_a', leaf_a, '.1', 2)
        add('leaf_b', leaf_b, '.1', 4)
        add('pcba', pcba, '..2', 1)
        add('leaf_x_1', leaf_x, '...3', 3)
        add('leaf_x_2', leaf_x, '...3', 5)
        add('leaf_y', leaf_y, '...3', 10)

    return {
        'project_id': project_id,
        'root': root,
        'pcba': pcba,
        'leaf_a': leaf_a,
        'leaf_b': leaf_b,
        'leaf_x': leaf_x,
        'leaf_y': leaf_y,
        'bom_ids': bom_ids,
    }


def _audit_rows(entity_id, action=None):
    conn = models.get_connection()
    try:
        sql = "SELECT * FROM audit_log WHERE entity_type = 'product_bom' AND entity_id = ?"
        params = [entity_id]
        if action is not None:
            sql += ' AND action = ?'
            params.append(action)
        sql += ' ORDER BY id'
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def test_preview_aicm_shape_merges_duplicates_and_reports_indent_jump(app):
    data = _seed_aicm()
    preview = models.preview_project_bom_sync(data['project_id'], data['root'])

    assert preview['project_id'] == data['project_id']
    assert preview['project_name'] == 'AICM'
    assert preview['product_part_id'] == data['root']
    assert preview['target_custom'] is False
    assert preview['target_blocked_reason'] == ''
    assert preview['skip_custom'] == []

    groups = preview['groups']
    assert [g['product_part_id'] for g in groups] == [data['root'], data['pcba']]
    root_group, pcba_group = groups
    assert root_group['part_number'] == 'AICM-NT4K1T'
    assert root_group['internal_pn'] == '1000180026'
    assert root_group['description'] == 'AICM Base Model'
    assert root_group['item_type'] == '成品'
    assert pcba_group['part_number'] == 'PCBA w/o SW'
    assert pcba_group['internal_pn'] == '2000220001'
    assert pcba_group['item_type'] == '半成品'

    root_lines = root_group['lines']
    assert [l['child_part_id'] for l in root_lines] == [
        data['leaf_a'], data['leaf_b'], data['pcba']
    ]
    assert [(l['qty'], l['merged_count'], l['sort_order']) for l in root_lines] == [
        (2.0, 1, 1), (4.0, 1, 2), (1.0, 1, 3)
    ]
    assert [l['source_bom_line_id'] for l in root_lines] == [
        data['bom_ids']['leaf_a'], data['bom_ids']['leaf_b'], data['bom_ids']['pcba']
    ]
    assert root_lines[0]['part_number'] == 'CAP-100'
    assert root_lines[0]['unit'] == 'PCS'
    assert root_lines[0]['item_type'] == '原材料'

    pcba_lines = pcba_group['lines']
    assert [l['child_part_id'] for l in pcba_lines] == [data['leaf_x'], data['leaf_y']]
    assert [(l['qty'], l['merged_count'], l['sort_order']) for l in pcba_lines] == [
        (8.0, 2, 1), (10.0, 1, 2)
    ]
    assert pcba_lines[0]['source_bom_line_id'] == data['bom_ids']['leaf_x_1']
    assert pcba_lines[1]['source_bom_line_id'] == data['bom_ids']['leaf_y']

    jumps = preview['indent_jumps']
    assert len(jumps) == 1
    assert jumps[0]['bom_line_id'] == data['bom_ids']['pcba']
    assert jumps[0]['part_number'] == 'PCBA w/o SW'
    assert jumps[0]['parent_part_number'] == 'AICM-NT4K1T'
    assert jumps[0]['level'] == '..2'
    assert '缩进跳跃' in jumps[0]['message']


def test_apply_sync_writes_product_boms_audit_and_is_idempotent(app):
    data = _seed_aicm()
    project_id, root, pcba = data['project_id'], data['root'], data['pcba']

    result = models.apply_project_bom_sync(project_id, root, user_id=42)
    assert result['group_count'] == 2
    assert result['line_count'] == 5
    assert result['product_part_ids'] == [root, pcba]
    assert result['project_id'] == project_id
    assert [g['product_part_id'] for g in result['groups']] == [root, pcba]
    assert result['indent_jumps'] == models.preview_project_bom_sync(project_id, root)['indent_jumps']

    for gid in (root, pcba):
        header = models.get_product_bom(gid)
        assert header['source_type'] == 'project'
        assert header['project_id'] == project_id
        assert header['updated_by'] == 42

    root_lines = models.get_product_bom_lines(root)
    assert [(l['child_part_id'], l['qty'], l['loss_rate'], l['sort_order'],
             l['source_bom_line_id']) for l in root_lines] == [
        (data['leaf_a'], 2.0, 0.0, 1, data['bom_ids']['leaf_a']),
        (data['leaf_b'], 4.0, 0.0, 2, data['bom_ids']['leaf_b']),
        (pcba, 1.0, 0.0, 3, data['bom_ids']['pcba']),
    ]
    assert all(l['notes'] == '' for l in root_lines)

    pcba_lines = models.get_product_bom_lines(pcba)
    assert [(l['child_part_id'], l['qty'], l['loss_rate'], l['sort_order'],
             l['source_bom_line_id']) for l in pcba_lines] == [
        (data['leaf_x'], 8.0, 0.0, 1, data['bom_ids']['leaf_x_1']),
        (data['leaf_y'], 10.0, 0.0, 2, data['bom_ids']['leaf_y']),
    ]

    audits = _audit_rows(root, 'sync_project')
    assert len(audits) == 1
    assert audits[0]['user_id'] == 42
    detail = json.loads(audits[0]['detail_json'])
    assert detail == {
        'project_id': project_id,
        'product_part_ids': [root, pcba],
        'group_count': 2,
        'line_count': 5,
    }

    # 重复 apply 幂等：行数/数量不变
    result2 = models.apply_project_bom_sync(project_id, root, user_id=43)
    assert result2['group_count'] == 2
    assert result2['line_count'] == 5
    assert [(l['child_part_id'], l['qty']) for l in models.get_product_bom_lines(root)] == [
        (data['leaf_a'], 2.0), (data['leaf_b'], 4.0), (pcba, 1.0)
    ]
    assert [(l['child_part_id'], l['qty']) for l in models.get_product_bom_lines(pcba)] == [
        (data['leaf_x'], 8.0), (data['leaf_y'], 10.0)
    ]
    assert len(_audit_rows(root, 'sync_project')) == 2


def test_apply_resync_after_project_quantity_change_overwrites_project_bom(app):
    data = _seed_aicm()
    project_id, root, pcba = data['project_id'], data['root'], data['pcba']
    models.apply_project_bom_sync(project_id, root, user_id=1)

    with models.transaction() as conn:
        conn.execute(
            'UPDATE bom_line SET quantity = 7 WHERE id = ?', (data['bom_ids']['leaf_a'],)
        )
    result = models.apply_project_bom_sync(project_id, root, user_id=1)
    assert result['group_count'] == 2
    assert result['line_count'] == 5

    root_lines = models.get_product_bom_lines(root)
    assert [(l['child_part_id'], l['qty']) for l in root_lines] == [
        (data['leaf_a'], 7.0), (data['leaf_b'], 4.0), (pcba, 1.0)
    ]
    pcba_lines = models.get_product_bom_lines(pcba)
    assert [(l['child_part_id'], l['qty']) for l in pcba_lines] == [
        (data['leaf_x'], 8.0), (data['leaf_y'], 10.0)
    ]
    assert models.get_product_bom(root)['source_type'] == 'project'


def test_custom_pcba_skipped_and_preserved_on_apply(app):
    data = _seed_aicm()
    project_id, root, pcba = data['project_id'], data['root'], data['pcba']
    leaf_z = _create_raw('LED-GREEN', item_type='原材料', description='绿灯')
    models.add_product_bom_line(pcba, 'LED-GREEN', qty=2, loss_rate=0.05, user_id=3)

    preview = models.preview_project_bom_sync(project_id, root)
    assert preview['target_custom'] is False
    assert [g['product_part_id'] for g in preview['groups']] == [root]
    root_group = preview['groups'][0]
    assert [l['child_part_id'] for l in root_group['lines']] == [
        data['leaf_a'], data['leaf_b'], pcba
    ]
    # 自定义 PCBA 的深层子件不能错挂到 root
    assert data['leaf_x'] not in [l['child_part_id'] for l in root_group['lines']]
    assert data['leaf_y'] not in [l['child_part_id'] for l in root_group['lines']]
    assert preview['skip_custom'] == [{
        'product_part_id': pcba,
        'part_number': 'PCBA w/o SW',
        'description': 'PCBA 板',
    }]

    result = models.apply_project_bom_sync(project_id, root, user_id=5)
    assert result['group_count'] == 1
    assert result['line_count'] == 3
    assert result['product_part_ids'] == [root]
    assert result['skip_custom'] == preview['skip_custom']

    assert models.get_product_bom(root)['source_type'] == 'project'
    assert models.get_product_bom(pcba)['source_type'] == 'custom'
    assert models.get_product_bom(pcba)['project_id'] is None
    pcba_lines = models.get_product_bom_lines(pcba)
    assert [(l['child_part_id'], l['qty'], l['loss_rate']) for l in pcba_lines] == [
        (leaf_z, 2.0, 0.05)
    ]
    assert len(_audit_rows(root, 'sync_project')) == 1
    assert _audit_rows(pcba, 'sync_project') == []


def test_target_custom_blocks_preview_and_apply(app):
    data = _seed_aicm()
    project_id, root, pcba = data['project_id'], data['root'], data['pcba']
    models.add_product_bom_line(root, 'CAP-100', qty=9, user_id=1)
    before_root_lines = models.get_product_bom_lines(root)

    preview = models.preview_project_bom_sync(project_id, root)
    assert preview['project_id'] == project_id
    assert preview['project_name'] == 'AICM'
    assert preview['product_part_id'] == root
    assert preview['target_custom'] is True
    assert preview['target_blocked_reason'] == '该生产 BOM 为自定义来源，不能从工程 BOM 同步'
    assert preview['groups'] == []
    assert preview['indent_jumps'] == []
    assert preview['skip_custom'] == []

    with pytest.raises(ValueError, match='该生产 BOM 为自定义来源，不能从工程 BOM 同步'):
        models.apply_project_bom_sync(project_id, root, user_id=1)

    root_lines = models.get_product_bom_lines(root)
    assert [(l['child_part_id'], l['qty']) for l in root_lines] == [
        (l['child_part_id'], l['qty']) for l in before_root_lines
    ]
    assert models.get_product_bom(root)['source_type'] == 'custom'
    assert models.get_product_bom(pcba) is None
    assert models.get_product_bom_lines(pcba) == []
    assert _audit_rows(root, 'sync_project') == []


def test_root_level_zero_points_to_other_part_raises(app):
    data = _seed_aicm()
    project_id, root = data['project_id'], data['root']
    other = _create_raw('OTHER-ROOT', item_type='成品')
    with models.transaction() as conn:
        conn.execute(
            'UPDATE bom_line SET part_id = ? WHERE id = ?',
            (other, data['bom_ids']['root']),
        )

    with pytest.raises(ValueError, match='根物料'):
        models.preview_project_bom_sync(project_id, root)
    with pytest.raises(ValueError, match='工程 BOM 根物料与产品不一致'):
        models.apply_project_bom_sync(project_id, root, user_id=1)

    assert models.get_product_bom(root) is None
    assert models.get_product_bom(other) is None
    assert models.get_product_bom(data['pcba']) is None
    assert models.get_product_bom_lines(root) == []
    assert _audit_rows(root, 'sync_project') == []


def test_preview_validation_errors(app):
    data = _seed_aicm()
    raw = _create_raw('RAW-ONLY', item_type='原材料')
    with pytest.raises(ValueError, match='项目不存在'):
        models.preview_project_bom_sync(9999, data['root'])
    with pytest.raises(ValueError, match='产品不存在或不是成品/半成品'):
        models.preview_project_bom_sync(data['project_id'], 9999)
    with pytest.raises(ValueError, match='产品不存在或不是成品/半成品'):
        models.preview_project_bom_sync(data['project_id'], raw)
    with pytest.raises(ValueError, match='项目不存在'):
        models.apply_project_bom_sync(9999, data['root'])
    with pytest.raises(ValueError, match='产品不存在或不是成品/半成品'):
        models.apply_project_bom_sync(data['project_id'], raw)


def test_no_level_zero_uses_target_product_as_root_and_ignores_inactive(app):
    root = _create_raw('NO-ROOT-PROD', item_type='成品')
    leaf = _create_raw('NO-ROOT-LEAF', item_type='原材料')
    project_id = models.create_project('NO-ROOT', '')
    with models.transaction() as conn:
        conn.execute(
            'INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) '
            "VALUES (?, ?, '.1', 5, 1)", (leaf, project_id)
        )
        conn.execute(
            'INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) '
            "VALUES (?, ?, '.1', 99, 0)", (leaf, project_id)
        )

    preview = models.preview_project_bom_sync(project_id, root)
    assert preview['indent_jumps'] == []
    assert len(preview['groups']) == 1
    group = preview['groups'][0]
    assert group['product_part_id'] == root
    assert len(group['lines']) == 1
    assert group['lines'][0]['child_part_id'] == leaf
    assert group['lines'][0]['qty'] == 5.0
    assert group['lines'][0]['merged_count'] == 1

    result = models.apply_project_bom_sync(project_id, root, user_id=2)
    assert result['group_count'] == 1
    assert result['line_count'] == 1
    lines = models.get_product_bom_lines(root)
    assert [(l['child_part_id'], l['qty']) for l in lines] == [(leaf, 5.0)]


def test_apply_without_syncable_lines_raises(app):
    root = _create_raw('EMPTY-PROD', item_type='成品')
    project_id = models.create_project('EMPTY', '')
    with models.transaction() as conn:
        conn.execute(
            'INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) '
            "VALUES (?, ?, '0', 1, 1)", (root, project_id)
        )

    preview = models.preview_project_bom_sync(project_id, root)
    assert preview['groups'] == []
    assert preview['target_custom'] is False
    with pytest.raises(ValueError, match='没有可同步的 BOM 行'):
        models.apply_project_bom_sync(project_id, root, user_id=1)
    assert models.get_product_bom(root) is None
    assert _audit_rows(root, 'sync_project') == []

    empty_project = models.create_project('EMPTY2', '')
    assert models.preview_project_bom_sync(empty_project, root)['groups'] == []
    with pytest.raises(ValueError, match='没有可同步的 BOM 行'):
        models.apply_project_bom_sync(empty_project, root)


def test_expand_aggregates_leaves_with_loss_and_sorts_by_part_id(app):
    leaf_y = _create_raw(
        'EXP-Y', item_type='原材料', internal_pn='6001000009',
        description='叶子 Y', unit='SET',
    )
    semi = _create_raw('EXP-A', item_type='半成品', description='半成品 A')
    leaf_x = _create_raw(
        'EXP-X', item_type='原材料', internal_pn='6001000001',
        description='叶子 X', unit='PCS',
    )
    root = _create_raw('EXP-ROOT', item_type='成品', description='成品')

    models.add_product_bom_line(root, 'EXP-A', qty=2)
    models.add_product_bom_line(semi, 'EXP-X', qty=3, loss_rate=0.1)
    models.add_product_bom_line(root, 'EXP-X', qty=1)
    models.add_product_bom_line(root, 'EXP-Y', qty=1.5)

    result = models.expand_product_bom(root)
    # 按 part_id 升序：Y 先创建 id 较小
    assert [r['part_id'] for r in result] == sorted(r['part_id'] for r in result)
    assert [r['part_id'] for r in result] == [leaf_y, leaf_x]
    by_id = {r['part_id']: r for r in result}
    assert set(result[0].keys()) == {
        'part_id', 'internal_pn', 'part_number', 'description', 'unit',
        'item_type', 'qty',
    }
    expected_x = 1 * 2 * 3 * (1 + 0.1) + 1
    assert by_id[leaf_x]['qty'] == pytest.approx(expected_x)  # 7.6
    assert by_id[leaf_x]['qty'] == pytest.approx(7.6)
    assert by_id[leaf_x]['internal_pn'] == '6001000001'
    assert by_id[leaf_x]['part_number'] == 'EXP-X'
    assert by_id[leaf_x]['description'] == '叶子 X'
    assert by_id[leaf_x]['unit'] == 'PCS'
    assert by_id[leaf_x]['item_type'] == '原材料'
    assert by_id[leaf_y]['qty'] == pytest.approx(1.5)
    assert by_id[leaf_y]['unit'] == 'SET'

    # 非 1 初始数量
    scaled = models.expand_product_bom(root, qty=2)
    assert {r['part_id']: r['qty'] for r in scaled}[leaf_x] == pytest.approx(15.2)
    # 初始数量可为数字字符串
    scaled_str = models.expand_product_bom(root, qty='0.5')
    assert {r['part_id']: r['qty'] for r in scaled_str}[leaf_x] == pytest.approx(3.8)


def test_expand_component_line_loss_applies_to_children(app):
    root = _create_raw('LOSS-ROOT', item_type='成品')
    semi = _create_raw('LOSS-A', item_type='半成品')
    leaf = _create_raw('LOSS-X', item_type='原材料')
    models.add_product_bom_line(root, 'LOSS-A', qty=2, loss_rate=0.1)
    models.add_product_bom_line(semi, 'LOSS-X', qty=3)
    result = models.expand_product_bom(root)
    assert len(result) == 1
    assert result[0]['part_id'] == leaf
    assert result[0]['qty'] == pytest.approx(1 * 2 * 1.1 * 3)


def test_expand_without_bom_returns_empty_list(app):
    product = _create_raw('NO-BOM-PROD', item_type='成品')
    assert models.expand_product_bom(product) == []

    # 仅有表头没有行也返回空列表
    with models.transaction() as conn:
        conn.execute(
            "INSERT INTO product_bom (product_part_id, source_type) VALUES (?, 'custom')",
            (product,),
        )
    assert models.expand_product_bom(product) == []


def test_expand_validates_product_and_qty(app):
    product = _create_raw('VALID-PROD', item_type='成品')
    raw = _create_raw('RAW-P', item_type='原材料')
    with pytest.raises(ValueError, match='产品不存在或不是成品/半成品'):
        models.expand_product_bom(9999)
    with pytest.raises(ValueError, match='产品不存在或不是成品/半成品'):
        models.expand_product_bom(raw)
    for bad_qty in (0, -1, '0', '-2', 'nan', 'inf', float('nan'),
                    float('inf'), True, False, None, '', 'abc'):
        with pytest.raises(ValueError, match='大于 0'):
            models.expand_product_bom(product, qty=bad_qty)


def test_expand_detects_raw_sql_cycle(app):
    a = _create_raw('RAW-CYC-A', item_type='成品')
    b = _create_raw('RAW-CYC-B', item_type='半成品')
    c = _create_raw('RAW-CYC-C', item_type='半成品')
    with models.transaction() as conn:
        for pid in (a, b, c):
            conn.execute(
                "INSERT INTO product_bom (product_part_id, source_type) VALUES (?, 'custom')",
                (pid,),
            )
        conn.execute(
            'INSERT INTO product_bom_line (product_part_id, child_part_id, qty) '
            'VALUES (?, ?, 1)', (a, b)
        )
        conn.execute(
            'INSERT INTO product_bom_line (product_part_id, child_part_id, qty) '
            'VALUES (?, ?, 1)', (b, c)
        )
        conn.execute(
            'INSERT INTO product_bom_line (product_part_id, child_part_id, qty) '
            'VALUES (?, ?, 1)', (c, a)
        )
    with pytest.raises(ValueError, match='BOM 存在循环引用'):
        models.expand_product_bom(a)
    with pytest.raises(ValueError, match='循环引用'):
        models.expand_product_bom(b)

    # 自引用环
    self_prod = _create_raw('RAW-CYC-SELF', item_type='成品')
    with models.transaction() as conn:
        conn.execute(
            "INSERT INTO product_bom (product_part_id, source_type) VALUES (?, 'custom')",
            (self_prod,),
        )
        conn.execute(
            'INSERT INTO product_bom_line (product_part_id, child_part_id, qty) '
            'VALUES (?, ?, 1)', (self_prod, self_prod)
        )
    with pytest.raises(ValueError, match='BOM 存在循环引用'):
        models.expand_product_bom(self_prod)


def test_expand_depth_limit_20_and_chain_of_22(app):
    # 21 个产品链（root 第 0 层，最深叶子第 20 层）允许展开
    ok_parts = [
        _create_raw(f'OK-CHAIN-{i}', item_type='成品' if i == 0 else '半成品')
        for i in range(21)
    ]
    for i in range(20):
        models.add_product_bom_line(ok_parts[i], f'OK-CHAIN-{i + 1}', qty=1)
    ok_result = models.expand_product_bom(ok_parts[0])
    assert len(ok_result) == 1
    assert ok_result[0]['part_id'] == ok_parts[-1]
    assert ok_result[0]['qty'] == 1.0

    # 22 个产品链：最深第 21 层 → 报错
    parts = [
        _create_raw(f'CHAIN-{i}', item_type='成品' if i == 0 else '半成品')
        for i in range(22)
    ]
    for i in range(21):
        models.add_product_bom_line(parts[i], f'CHAIN-{i + 1}', qty=1)
    with pytest.raises(ValueError, match='BOM 层级超过 20 层'):
        models.expand_product_bom(parts[0])


def test_preview_stack_unwinds_between_product_type_siblings(app):
    root = _create_raw('STACK-ROOT', item_type='成品')
    leaf_1 = _create_raw('STACK-L1', item_type='原材料')
    sub_a = _create_raw('STACK-SUBA', item_type='半成品')
    leaf_a = _create_raw('STACK-LEAFA', item_type='原材料')
    sub_b = _create_raw('STACK-SUBB', item_type='半成品')
    leaf_b = _create_raw('STACK-LEAFB', item_type='原材料')
    shallow = _create_raw('STACK-SHALLOW', item_type='原材料')
    project_id = models.create_project('AICM', '')
    with models.transaction() as conn:
        def add(part_id, level, qty):
            conn.execute(
                'INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) '
                'VALUES (?, ?, ?, ?, 1)',
                (part_id, project_id, level, qty),
            )

        add(root, '0', 1)
        add(leaf_1, '.1', 2)
        add(sub_a, '..2', 1)
        add(leaf_a, '...3', 5)
        add(sub_b, '..2', 1)
        add(leaf_b, '...3', 7)
        add(shallow, '.1', 3)

    preview = models.preview_project_bom_sync(project_id, root)
    groups = {g['product_part_id']: g for g in preview['groups']}
    assert set(groups) == {root, sub_a, sub_b}
    assert [(l['child_part_id'], l['qty']) for l in groups[root]['lines']] == [
        (leaf_1, 2.0), (sub_a, 1.0), (sub_b, 1.0), (shallow, 3.0),
    ]
    assert [(l['child_part_id'], l['qty']) for l in groups[sub_a]['lines']] == [
        (leaf_a, 5.0),
    ]
    assert [(l['child_part_id'], l['qty']) for l in groups[sub_b]['lines']] == [
        (leaf_b, 7.0),
    ]
    sub_a_children = {l['child_part_id'] for l in groups[sub_a]['lines']}
    assert leaf_b not in sub_a_children
    root_children = {l['child_part_id'] for l in groups[root]['lines']}
    assert leaf_b not in root_children


def test_expand_treats_product_type_without_bom_lines_as_leaf(app):
    root = _create_raw('LEAFSEMI-ROOT', item_type='成品')
    semi = _create_raw(
        'LEAFSEMI-SUB', item_type='半成品',
        internal_pn='7001000001', description='无 BOM 半成品',
    )
    raw = _create_raw('LEAFSEMI-RAW', item_type='原材料')
    models.add_product_bom_line(root, 'LEAFSEMI-SUB', qty=2, loss_rate=0.1)
    models.add_product_bom_line(root, 'LEAFSEMI-RAW', qty=3)
    assert models.get_product_bom_lines(semi) == []

    result = models.expand_product_bom(root)
    by_id = {r['part_id']: r for r in result}
    assert set(by_id) == {semi, raw}
    assert by_id[semi]['item_type'] == '半成品'
    assert by_id[semi]['internal_pn'] == '7001000001'
    assert by_id[semi]['description'] == '无 BOM 半成品'
    assert by_id[semi]['qty'] == pytest.approx(2.2)
    assert by_id[raw]['qty'] == pytest.approx(3.0)
