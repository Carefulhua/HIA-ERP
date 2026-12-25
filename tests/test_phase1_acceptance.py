"""Phase 1 AICM 形状端到端验收测试。"""

import models


def _seed_category(app, mid_name, big_name, prefix, big_code, mid_code, sub_code):
    with models.transaction() as conn:
        existing = conn.execute(
            'SELECT id FROM category WHERE mid_name = ? ORDER BY id LIMIT 1',
            (mid_name,),
        ).fetchone()
        if existing:
            conn.execute(
                'UPDATE category SET big_name = ?, prefix = ?, last_seq = 0 WHERE id = ?',
                (big_name, prefix, existing['id']),
            )
            return
        conn.execute(
            '''INSERT INTO category
               (big_code, big_name, mid_code, mid_name, sub_code, sub_name,
                prefix, example, has_attr, last_seq)
               VALUES (?, ?, ?, ?, ?, ?, ?, '', 0, 0)''',
            (big_code, big_name, mid_code, mid_name, sub_code, mid_name, prefix),
        )


def _create_raw(part_number, internal_pn, item_type='原材料'):
    return models.create_material(None, {
        'part_number': part_number,
        'internal_pn': internal_pn,
        'description': f'描述 {part_number}',
        'unit': 'PCS',
        'approval_status': 'approved',
        'item_type': item_type,
    })


def _seed_aicm_shape(app):
    _seed_category(app, '域控', '成品', '100018', '10', '00', '18')
    _seed_category(app, 'PCBA（不带软件）', '半成品', '200018', '20', '00', '18')

    root = models.create_product(
        '域控', 'AICM-NT4K1T', description='AICM Base Model', unit='SET'
    )
    pcba = models.create_product(
        'PCBA（不带软件）', 'PCBA w/o SW', description='PCBA 板'
    )
    leaf_a = _create_raw('leaf_a', '5001000001')
    leaf_b = _create_raw('leaf_b', '5001000002')
    leaf_x = _create_raw('leaf_x', '5001000003')
    leaf_y = _create_raw('leaf_y', '5001000004')
    project_id = models.create_project('AICM', '')

    with models.transaction() as conn:
        def add(part_id, level, qty):
            conn.execute(
                'INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) '
                'VALUES (?, ?, ?, ?, 1)',
                (part_id, project_id, level, qty),
            )

        add(root, '0', 1)
        add(leaf_a, '.1', 2)
        add(leaf_b, '.1', 4)
        add(pcba, '..2', 1)
        add(leaf_x, '...3', 3)
        add(leaf_x, '...3', 5)
        add(leaf_y, '...3', 10)

    return {
        'project_id': project_id,
        'root': root,
        'pcba': pcba,
        'leaf_a': leaf_a,
        'leaf_b': leaf_b,
        'leaf_x': leaf_x,
        'leaf_y': leaf_y,
    }


def _login_admin(make_user, login):
    make_user('boss', 'pw123456', 'admin')
    resp = login('boss', 'pw123456')
    assert resp.status_code == 302


def _line_summary(product_id):
    return [
        (line['child_part_id'], line['qty'], line['loss_rate'])
        for line in models.get_product_bom_lines(product_id)
    ]


def _expand_totals(product_id):
    return {
        item['part_number']: item['qty']
        for item in models.expand_product_bom(product_id)
    }


def test_aicm_shaped_phase1_end_to_end(app, client, make_user, login):
    # 构造 AICM 形状
    data = _seed_aicm_shape(app)
    project_id = data['project_id']
    root = data['root']
    pcba = data['pcba']
    leaf_a = data['leaf_a']
    leaf_b = data['leaf_b']
    leaf_x = data['leaf_x']
    leaf_y = data['leaf_y']
    leaf_z = _create_raw('leaf_z', '5001000005')
    root_product = models.get_product(root)
    pcba_product = models.get_product(pcba)
    assert root_product['internal_pn'].startswith('100018')
    assert pcba_product['internal_pn'].startswith('200018')

    # 1) admin 登录，GET 同步预览 200，含 PCBA 料号与“缩进跳跃”
    _login_admin(make_user, login)
    resp = client.get(f'/products/{root}/sync?project_id={project_id}')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert pcba_product['internal_pn'] in html
    assert 'PCBA w/o SW' in html
    assert '缩进跳跃' in html

    # 2) POST 同步后数据库内容
    resp = client.post(
        f'/products/{root}/sync',
        data={'project_id': str(project_id)},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    root_bom = models.get_product_bom(root)
    pcba_bom = models.get_product_bom(pcba)
    assert root_bom['source_type'] == 'project'
    assert pcba_bom['source_type'] == 'project'
    assert _line_summary(root) == [
        (leaf_a, 2.0, 0.0),
        (leaf_b, 4.0, 0.0),
        (pcba, 1.0, 0.0),
    ]
    assert _line_summary(pcba) == [
        (leaf_x, 8.0, 0.0),
        (leaf_y, 10.0, 0.0),
    ]

    # 3) 展开聚合叶子：共 4 叶
    expanded = models.expand_product_bom(root)
    assert len(expanded) == 4
    assert {
        item['part_number']: item['qty'] for item in expanded
    } == {
        'leaf_a': 2.0,
        'leaf_b': 4.0,
        'leaf_x': 8.0,
        'leaf_y': 10.0,
    }

    # 4) 再次同步幂等：行数/数量不变
    root_lines_before = _line_summary(root)
    pcba_lines_before = _line_summary(pcba)
    resp = client.post(
        f'/products/{root}/sync',
        data={'project_id': str(project_id)},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert _line_summary(root) == root_lines_before
    assert _line_summary(pcba) == pcba_lines_before

    # 5) 管理员给 PCBA 手工加 leaf_z → custom；root 预览跳过自定义；重同步保留
    resp = client.post(
        f'/products/{pcba}',
        data={
            'action': 'add_line',
            'child_identifier': 'leaf_z',
            'qty': '2',
            'loss_rate': '0',
            'notes': '手工新增',
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert 'BOM 行已添加' in resp.get_data(as_text=True)
    assert models.get_product_bom(pcba)['source_type'] == 'custom'
    assert _line_summary(pcba) == [
        (leaf_x, 8.0, 0.0),
        (leaf_y, 10.0, 0.0),
        (leaf_z, 2.0, 0.0),
    ]

    resp = client.get(f'/products/{root}/sync?project_id={project_id}')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '跳过自定义' in html
    assert 'PCBA w/o SW' in html

    pcba_lines_after_custom = _line_summary(pcba)
    resp = client.post(
        f'/products/{root}/sync',
        data={'project_id': str(project_id)},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert _line_summary(pcba) == pcba_lines_after_custom
    assert models.get_product_bom(pcba)['source_type'] == 'custom'
    assert _line_summary(root) == root_lines_before
    assert models.get_product_bom(root)['source_type'] == 'project'

    # 6) 展开页面显示叶子内部料号，展开总量与预期一致
    resp = client.get(f'/products/{root}?expand=1')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    for internal_pn in (
        '5001000001', '5001000002', '5001000003', '5001000004', '5001000005',
    ):
        assert internal_pn in html
    for qty_text in ('2.0', '4.0', '8.0', '10.0'):
        assert qty_text in html
    expanded = models.expand_product_bom(root)
    assert len(expanded) == 5
    assert {item['part_number']: item['qty'] for item in expanded} == {
        'leaf_a': 2.0,
        'leaf_b': 4.0,
        'leaf_x': 8.0,
        'leaf_y': 10.0,
        'leaf_z': 2.0,
    }

    # 7) 合法清理操作正常：删除 leaf_z 后展开恢复 4 叶；清空 PCBA 行后表头移除
    pcba_lines = models.get_product_bom_lines(pcba)
    leaf_z_line_id = next(
        line['id'] for line in pcba_lines if line['child_part_id'] == leaf_z
    )
    resp = client.post(
        f'/products/{pcba}',
        data={'action': 'delete_line', 'line_id': str(leaf_z_line_id)},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert 'BOM 行已删除' in resp.get_data(as_text=True)
    assert [line[0] for line in _line_summary(pcba)] == [leaf_x, leaf_y]
    assert models.get_product_bom(pcba)['source_type'] == 'custom'
    assert _expand_totals(root) == {
        'leaf_a': 2.0,
        'leaf_b': 4.0,
        'leaf_x': 8.0,
        'leaf_y': 10.0,
    }

    for line in models.get_product_bom_lines(pcba):
        resp = client.post(
            f'/products/{pcba}',
            data={'action': 'delete_line', 'line_id': str(line['id'])},
            follow_redirects=True,
        )
        assert resp.status_code == 200
        assert 'BOM 行已删除' in resp.get_data(as_text=True)
    assert models.get_product_bom(pcba) is None
    assert models.get_product_bom_lines(pcba) == []
    expanded = models.expand_product_bom(root)
    assert {
        item['part_number']: item['qty'] for item in expanded
    } == {
        'leaf_a': 2.0,
        'leaf_b': 4.0,
        'PCBA w/o SW': 1.0,
    }
