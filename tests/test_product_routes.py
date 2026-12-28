import models


def _seed_category(app, mid_name, big_name, prefix, big_code, mid_code, sub_code):
    with models.transaction() as conn:
        existing = conn.execute(
            'SELECT id FROM category WHERE mid_name = ?', (mid_name,)
        ).fetchone()
        if existing:
            return
        conn.execute(
            '''INSERT INTO category
               (big_code, big_name, mid_code, mid_name, sub_code, sub_name,
                prefix, example, has_attr, last_seq)
               VALUES (?, ?, ?, ?, ?, ?, ?, '', 0, 0)''',
            (big_code, big_name, mid_code, mid_name, sub_code, mid_name, prefix),
        )


def _seed_product_categories(app):
    _seed_category(app, '域控', '成品', '100018', '10', '00', '18')
    _seed_category(app, 'PCBA（不带软件）', '半成品', '200018', '20', '00', '18')


def _raw(part_number, internal_pn=None, item_type='原材料', **extra):
    fields = {
        'part_number': part_number,
        'description': f'描述 {part_number}',
        'unit': 'PCS',
        'approval_status': 'approved',
        'item_type': item_type,
    }
    if internal_pn:
        fields['internal_pn'] = internal_pn
    fields.update(extra)
    return models.create_material(None, fields)


def _seed_aicm(app):
    _seed_product_categories(app)
    root = models.create_product(
        '域控', 'AICM-NT4K1T', description='AICM Base Model', unit='SET'
    )
    pcba = models.create_product(
        'PCBA（不带软件）', 'PCBA w/o SW', description='PCBA 板'
    )
    leaf_a = _raw('CAP-100', '5001000001')
    leaf_b = _raw('RES-10K', '5001000002')
    leaf_x = _raw('IC-CHIP', '5001000003')
    leaf_y = _raw('CONN-USB', '5001000004')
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


def _login_admin(make_user, login):
    make_user('admin1', 'pass123', 'admin')
    user = models.get_user_by_username('admin1')
    resp = login('admin1', 'pass123')
    assert resp.status_code == 302
    return user


def _audit_count(entity_id, action):
    conn = models.get_connection()
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE entity_type = 'product_bom' "
            "AND entity_id = ? AND action = ?",
            (entity_id, action),
        ).fetchone()[0]
    finally:
        conn.close()


def test_unauthenticated_product_routes_redirect_to_login(client):
    for path in ('/products', '/products/new', '/products/1', '/products/1/sync'):
        resp = client.get(path)
        assert resp.status_code == 302, path
        assert '/login' in resp.headers['Location'], path


def test_non_admin_gets_403_on_all_product_routes(app, client, make_user, login):
    make_user('user1', 'pass123', 'user')
    assert login('user1', 'pass123').status_code == 302

    for path in ('/products', '/products/new', '/products/1', '/products/1/sync'):
        assert client.get(path).status_code == 403, path

    assert client.post('/products/new', data={'category': 'x', 'part_number': 'y'}).status_code == 403
    assert client.post(
        '/products/1',
        data={'action': 'add_line', 'child_identifier': 'x', 'qty': '1'},
    ).status_code == 403
    assert client.post('/products/1/sync', data={'project_id': '1'}).status_code == 403


def test_admin_list_filters_sources_and_nav(app, client, make_user, login):
    _login_admin(make_user, login)
    _seed_product_categories(app)

    resp = client.get('/products')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '生产 BOM' in html
    assert '/products/new' in html
    assert '暂无产品' in html
    assert 'BOM 管理' in client.get('/materials').get_data(as_text=True)

    p_custom = models.create_product('域控', '成品-自定义')
    p_project = models.create_product('域控', '成品-项目')
    p_none = models.create_product('PCBA（不带软件）', '半成品-未维护')
    _raw('原料-不应出现')
    models.add_product_bom_line(
        p_custom, '原料-不应出现', qty=2, user_id=1
    )
    project_id = models.create_project('测试项目', '')
    with models.transaction() as conn:
        conn.execute(
            "INSERT INTO product_bom (product_part_id, source_type, project_id) "
            "VALUES (?, 'project', ?)",
            (p_project, project_id),
        )

    html = client.get('/products').get_data(as_text=True)
    assert '成品-自定义' in html
    assert '成品-项目' in html
    assert '半成品-未维护' in html
    assert '原料-不应出现' not in html
    assert '未维护' in html
    assert '自定义' in html
    assert '来自项目' in html
    for pid in (p_custom, p_project, p_none):
        assert f'/products/{pid}' in html

    html = client.get('/products?item_type=半成品').get_data(as_text=True)
    assert '半成品-未维护' in html
    assert '成品-自定义' not in html
    assert '成品-项目' not in html

    html = client.get('/products?search=成品-项目').get_data(as_text=True)
    assert '成品-项目' in html
    assert '成品-自定义' not in html
    assert '半成品-未维护' not in html


def test_non_admin_nav_hides_product_link(app, client, make_user, login):
    make_user('user2', 'pass123', 'user')
    assert login('user2', 'pass123').status_code == 302
    html = client.get('/materials').get_data(as_text=True)
    assert '生产 BOM' not in html


def test_new_product_get_offers_only_product_categories(app, client, make_user, login):
    _login_admin(make_user, login)
    _seed_product_categories(app)
    _seed_category(app, '测试原料类', '原材料', '900100', '90', '01', '00')
    _seed_category(app, '标签', '辅材类', '300100', '30', '01', '00')

    resp = client.get('/products/new')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'name="csrf_token"' in html
    assert '域控' in html
    assert 'PCBA（不带软件）' in html
    assert '<optgroup label="成品">' in html
    assert '<optgroup label="半成品">' in html
    assert '测试原料类' not in html
    assert '标签' not in html


def test_admin_create_product_post_success(app, client, make_user, login):
    admin = _login_admin(make_user, login)
    _seed_product_categories(app)

    resp = client.post('/products/new', data={
        'category': '域控',
        'part_number': 'AICM 成品',
        'description': '成品描述',
        'unit': 'SET',
        'notes': '备注内容',
    }, follow_redirects=True)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '产品已创建' in html
    assert 'AICM 成品' in html

    products = models.get_products()
    assert len(products) == 1
    product = models.get_product(products[0]['id'])
    assert product['item_type'] == '成品'
    assert product['internal_pn'].startswith('100018')
    assert len(product['internal_pn']) == 10
    assert product['approval_status'] == 'approved'
    assert product['category'] == '域控'
    assert product['description'] == '成品描述'
    assert product['unit'] == 'SET'
    assert product['notes'] == '备注内容'
    assert product['created_by'] == admin['id']

    resp = client.post('/products/new', data={
        'category': 'PCBA（不带软件）',
        'part_number': 'PCBA w/o SW',
        'description': '',
        'unit': 'PCS',
        'notes': '',
    }, follow_redirects=True)
    assert resp.status_code == 200
    products = models.get_products()
    assert len(products) == 2
    pcba = models.get_product(products[0]['id'])
    assert pcba['item_type'] == '半成品'
    assert pcba['internal_pn'].startswith('200018')
    assert len(pcba['internal_pn']) == 10
    assert pcba['description'] == 'PCBA w/o SW'


def test_create_product_validation_errors(app, client, make_user, login):
    _login_admin(make_user, login)
    _seed_product_categories(app)
    _seed_category(app, '测试原料类', '原材料', '900100', '90', '01', '00')

    resp = client.post('/products/new', data={
        'category': '域控', 'part_number': '   ', 'description': '', 'unit': 'PCS',
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert '名称不能为空' in resp.get_data(as_text=True)

    resp = client.post('/products/new', data={
        'category': '不存在的分类', 'part_number': 'P1', 'description': '', 'unit': 'PCS',
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert '分类不存在' in resp.get_data(as_text=True)

    resp = client.post('/products/new', data={
        'category': '测试原料类', 'part_number': 'P2', 'description': '', 'unit': 'PCS',
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert '只能创建成品或半成品' in resp.get_data(as_text=True)

    assert models.get_products() == []
    conn = models.get_connection()
    try:
        assert conn.execute('SELECT COUNT(*) FROM part').fetchone()[0] == 0
    finally:
        conn.close()


def test_product_detail_404_and_200(app, client, make_user, login):
    _login_admin(make_user, login)
    _seed_product_categories(app)
    raw = _raw('RAW-1', item_type='原材料')
    product = models.create_product('域控', '成品-D1', description='详情描述')

    assert client.get('/products/99999').status_code == 404
    assert client.get(f'/products/{raw}').status_code == 404

    resp = client.get(f'/products/{product}')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '成品-D1' in html
    assert '详情描述' in html
    assert '未维护' in html
    assert '暂无 BOM 行' in html


def test_add_bom_line_success_and_rejections(app, client, make_user, login):
    admin = _login_admin(make_user, login)
    _seed_product_categories(app)
    product = models.create_product('域控', '成品-BOM')
    cap = _raw('CAP-1', '5001000001')
    res = _raw('RES-1', '5001000002')
    semi = _raw('SUB-1', item_type='半成品')

    resp = client.post(f'/products/{product}', data={
        'action': 'add_line',
        'child_identifier': '5001000001',
        'qty': '2',
        'loss_rate': '0.1',
        'notes': '手工行',
    }, follow_redirects=True)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'BOM 行已添加' in html
    assert 'CAP-1' in html
    assert '手工行' in html

    lines = models.get_product_bom_lines(product)
    assert len(lines) == 1
    assert lines[0]['child_part_id'] == cap
    assert lines[0]['qty'] == 2.0
    assert lines[0]['loss_rate'] == 0.1
    assert lines[0]['notes'] == '手工行'
    bom = models.get_product_bom(product)
    assert bom['source_type'] == 'custom'
    assert bom['project_id'] is None

    # 重复子件（用 part_number 解析）
    resp = client.post(f'/products/{product}', data={
        'action': 'add_line', 'child_identifier': 'CAP-1', 'qty': '1', 'loss_rate': '0',
    }, follow_redirects=True)
    assert '该子件已存在' in resp.get_data(as_text=True)

    for bad_qty in ('0', '-1', 'nan', 'inf', 'abc', ''):
        resp = client.post(f'/products/{product}', data={
            'action': 'add_line', 'child_identifier': 'RES-1',
            'qty': bad_qty, 'loss_rate': '0',
        }, follow_redirects=True)
        assert resp.status_code == 200
        assert '用量必须是大于 0 的数字' in resp.get_data(as_text=True), bad_qty

    for bad_loss in ('1.5', '-0.1', 'nan', 'abc'):
        resp = client.post(f'/products/{product}', data={
            'action': 'add_line', 'child_identifier': 'RES-1',
            'qty': '1', 'loss_rate': bad_loss,
        }, follow_redirects=True)
        assert resp.status_code == 200
        assert '损耗率必须是 0 到 1 之间的数字' in resp.get_data(as_text=True), bad_loss

    resp = client.post(f'/products/{product}', data={
        'action': 'add_line', 'child_identifier': '', 'qty': '1', 'loss_rate': '0',
    }, follow_redirects=True)
    assert '子件料号不存在' in resp.get_data(as_text=True)

    resp = client.post(f'/products/{product}', data={
        'action': 'add_line', 'child_identifier': 'NO-SUCH-PART', 'qty': '1', 'loss_rate': '0',
    }, follow_redirects=True)
    assert '子件料号不存在' in resp.get_data(as_text=True)

    resp = client.post(f'/products/{product}', data={
        'action': 'add_line', 'child_identifier': '成品-BOM', 'qty': '1', 'loss_rate': '0',
    }, follow_redirects=True)
    assert 'BOM 不能包含产品自身' in resp.get_data(as_text=True)

    # 未给 qty/loss_rate 时使用默认 1 / 0
    resp = client.post(f'/products/{product}', data={
        'action': 'add_line', 'child_identifier': 'RES-1',
    }, follow_redirects=True)
    assert 'BOM 行已添加' in resp.get_data(as_text=True)
    lines = models.get_product_bom_lines(product)
    assert [(l['child_part_id'], l['qty'], l['loss_rate']) for l in lines] == [
        (cap, 2.0, 0.1),
        (res, 1.0, 0.0),
    ]

    # 成环：成品-BOM -> SUB-1 已添加后，再加 成品-BOM 到 SUB-1 应被拒
    resp = client.post(f'/products/{product}', data={
        'action': 'add_line', 'child_identifier': 'SUB-1', 'qty': '1', 'loss_rate': '0',
    }, follow_redirects=True)
    assert 'BOM 行已添加' in resp.get_data(as_text=True)
    resp = client.post(f'/products/{semi}', data={
        'action': 'add_line', 'child_identifier': '成品-BOM', 'qty': '1', 'loss_rate': '0',
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert '循环引用' in resp.get_data(as_text=True)
    assert models.get_product_bom_lines(semi) == []
    assert models.get_product_bom(semi) is None

    assert client.post('/products/99999', data={
        'action': 'add_line', 'child_identifier': 'CAP-1', 'qty': '1',
    }).status_code == 404

    # 未知 action 不应 500
    resp = client.post(f'/products/{product}', data={'action': 'bogus'},
                       follow_redirects=True)
    assert resp.status_code == 200
    assert '未知操作' in resp.get_data(as_text=True)


def test_delete_bom_line_and_invalid_inputs(app, client, make_user, login):
    _login_admin(make_user, login)
    _seed_product_categories(app)
    product = models.create_product('域控', '成品-DEL')
    other_product = models.create_product('域控', '成品-OTHER')
    cap = _raw('CAP-D1')
    res = _raw('RES-D1')
    line1 = models.add_product_bom_line(product, 'CAP-D1', qty=1, user_id=1)
    line2 = models.add_product_bom_line(product, 'RES-D1', qty=2, user_id=1)
    other_line = models.add_product_bom_line(other_product, 'CAP-D1', qty=1, user_id=1)

    # 非法/缺失 line_id 不应 500
    for bad_line_id in ('abc', '', '1.5'):
        resp = client.post(f'/products/{product}', data={
            'action': 'delete_line', 'line_id': bad_line_id,
        }, follow_redirects=True)
        assert resp.status_code == 200
        assert '无效的 BOM 行' in resp.get_data(as_text=True), bad_line_id
        assert len(models.get_product_bom_lines(product)) == 2

    resp = client.post(f'/products/{product}', data={
        'action': 'delete_line', 'line_id': '99999',
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert 'BOM 行不存在' in resp.get_data(as_text=True)
    assert len(models.get_product_bom_lines(product)) == 2

    # 不能删别的产品的行
    resp = client.post(f'/products/{product}', data={
        'action': 'delete_line', 'line_id': str(other_line),
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert 'BOM 行不存在或不属于该产品' in resp.get_data(as_text=True)
    assert len(models.get_product_bom_lines(other_product)) == 1

    # 正常删除
    resp = client.post(f'/products/{product}', data={
        'action': 'delete_line', 'line_id': str(line1),
    }, follow_redirects=True)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'BOM 行已删除' in html
    lines = models.get_product_bom_lines(product)
    assert [l['id'] for l in lines] == [line2]
    assert lines[0]['child_part_id'] == res
    assert models.get_product_bom(product)['source_type'] == 'custom'

    resp = client.post(f'/products/{product}', data={
        'action': 'delete_line', 'line_id': str(line2),
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert 'BOM 行已删除' in resp.get_data(as_text=True)
    assert models.get_product_bom_lines(product) == []
    assert models.get_product_bom(product) is None
    assert cap  # silence unused


def test_sync_preview_get_and_fallbacks(app, client, make_user, login):
    data = _seed_aicm(app)
    _login_admin(make_user, login)
    root, project_id = data['root'], data['project_id']

    resp = client.get(f'/products/{root}/sync?project_id={project_id}')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'AICM' in html
    assert 'AICM-NT4K1T' in html
    assert 'PCBA w/o SW' in html
    assert '缩进跳跃' in html
    assert '确认同步' in html
    assert 'name="csrf_token"' in html
    assert f'name="project_id" value="{project_id}"' in html
    assert f'action="/products/{root}/sync"' in html

    # 未指定项目且产品无项目来源 → 提示选择项目
    resp = client.get(f'/products/{root}/sync', follow_redirects=True)
    assert resp.status_code == 200
    assert '请选择要同步的项目' in resp.get_data(as_text=True)

    # 非数字 project_id → 错误提示，不 500
    resp = client.get(f'/products/{root}/sync?project_id=abc', follow_redirects=True)
    assert resp.status_code == 200
    assert '项目参数无效' in resp.get_data(as_text=True)

    # 不存在的项目 → flash 项目不存在
    resp = client.get(f'/products/{root}/sync?project_id=99999', follow_redirects=True)
    assert resp.status_code == 200
    assert '项目不存在' in resp.get_data(as_text=True)

    # 缺失产品 404
    assert client.get(f'/products/99999/sync?project_id={project_id}').status_code == 404

    # 同步后未指定 project_id 时回退到 BOM 记录的项目
    models.apply_project_bom_sync(project_id, root, user_id=1)
    resp = client.get(f'/products/{root}/sync')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'AICM' in html
    assert 'PCBA w/o SW' in html


def test_sync_preview_skip_custom_and_merged_counts(app, client, make_user, login):
    data = _seed_aicm(app)
    _login_admin(make_user, login)
    root, pcba, project_id = data['root'], data['pcba'], data['project_id']
    _raw('LED-GREEN', '5001000009')
    models.add_product_bom_line(pcba, 'LED-GREEN', qty=2, user_id=1)

    resp = client.get(f'/products/{root}/sync?project_id={project_id}')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '跳过' in html
    assert 'PCBA w/o SW' in html
    assert '缩进跳跃' in html
    assert 'LED-GREEN' not in html
    assert [(l['part_number'], l['qty']) for l in models.get_product_bom_lines(pcba)] == [
        ('LED-GREEN', 2.0),
    ]


def test_sync_preview_shows_merged_badge(app, client, make_user, login):
    data = _seed_aicm(app)
    _login_admin(make_user, login)
    root, project_id = data['root'], data['project_id']

    resp = client.get(f'/products/{root}/sync?project_id={project_id}')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '已合并 2 行' in html
    assert 'IC-CHIP' in html
    assert '8.0' in html


def test_sync_target_custom_preview_and_post_rejected(app, client, make_user, login):
    data = _seed_aicm(app)
    admin = _login_admin(make_user, login)
    root, pcba, project_id = data['root'], data['pcba'], data['project_id']
    models.add_product_bom_line(root, 'CAP-100', qty=9, user_id=1)
    before = models.get_product_bom_lines(root)

    resp = client.get(f'/products/{root}/sync?project_id={project_id}')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '该生产 BOM 为自定义来源，不能从工程 BOM 同步' in html
    assert '确认同步' not in html
    assert f'action="/products/{root}/sync"' not in html
    assert f'/products/{root}' in html

    resp = client.post(f'/products/{root}/sync', data={'project_id': str(project_id)},
                       follow_redirects=True)
    assert resp.status_code == 200
    assert '该生产 BOM 为自定义来源，不能从工程 BOM 同步' in resp.get_data(as_text=True)

    after = models.get_product_bom_lines(root)
    assert [(l['child_part_id'], l['qty']) for l in after] == [
        (l['child_part_id'], l['qty']) for l in before
    ]
    assert models.get_product_bom(root)['source_type'] == 'custom'
    assert models.get_product_bom(pcba) is None
    assert models.get_product_bom_lines(pcba) == []
    assert _audit_count(root, 'sync_project') == 0
    assert admin


def test_sync_post_writes_and_is_idempotent(app, client, make_user, login):
    data = _seed_aicm(app)
    admin = _login_admin(make_user, login)
    root, pcba, project_id = data['root'], data['pcba'], data['project_id']

    resp = client.post(f'/products/{root}/sync', data={'project_id': str(project_id)},
                       follow_redirects=True)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '已同步 2 个产品 / 5 行' in html
    assert '来自项目' in html

    root_bom = models.get_product_bom(root)
    pcba_bom = models.get_product_bom(pcba)
    assert root_bom['source_type'] == 'project'
    assert root_bom['project_id'] == project_id
    assert root_bom['updated_by'] == admin['id']
    assert pcba_bom['source_type'] == 'project'
    assert pcba_bom['project_id'] == project_id
    assert pcba_bom['updated_by'] == admin['id']

    root_lines = models.get_product_bom_lines(root)
    assert [(l['child_part_id'], l['qty'], l['loss_rate']) for l in root_lines] == [
        (data['leaf_a'], 2.0, 0.0),
        (data['leaf_b'], 4.0, 0.0),
        (pcba, 1.0, 0.0),
    ]
    pcba_lines = models.get_product_bom_lines(pcba)
    assert [(l['child_part_id'], l['qty'], l['loss_rate']) for l in pcba_lines] == [
        (data['leaf_x'], 8.0, 0.0),
        (data['leaf_y'], 10.0, 0.0),
    ]
    assert _audit_count(root, 'sync_project') == 1

    resp = client.post(f'/products/{root}/sync', data={'project_id': str(project_id)},
                       follow_redirects=True)
    assert resp.status_code == 200
    assert '已同步 2 个产品 / 5 行' in resp.get_data(as_text=True)
    assert [(l['child_part_id'], l['qty']) for l in models.get_product_bom_lines(root)] == [
        (data['leaf_a'], 2.0),
        (data['leaf_b'], 4.0),
        (pcba, 1.0),
    ]
    assert [(l['child_part_id'], l['qty']) for l in models.get_product_bom_lines(pcba)] == [
        (data['leaf_x'], 8.0),
        (data['leaf_y'], 10.0),
    ]
    assert _audit_count(root, 'sync_project') == 2

    # 缺失 / 非法 project_id 不写库
    for payload in ({}, {'project_id': ''}, {'project_id': 'abc'}):
        resp = client.post(f'/products/{root}/sync', data=payload, follow_redirects=True)
        assert resp.status_code == 200
        assert '请选择要同步的项目' in resp.get_data(as_text=True), payload

    resp = client.post(f'/products/{root}/sync', data={'project_id': '99999'},
                       follow_redirects=True)
    assert resp.status_code == 200
    assert '项目不存在' in resp.get_data(as_text=True)
    assert _audit_count(root, 'sync_project') == 2

    assert client.post('/products/99999/sync', data={'project_id': '1'}).status_code == 404


def test_expand_page_shows_leaves_and_totals(app, client, make_user, login):
    data = _seed_aicm(app)
    _login_admin(make_user, login)
    root, project_id = data['root'], data['project_id']
    models.apply_project_bom_sync(project_id, root, user_id=1)

    resp = client.get(f'/products/{root}?expand=1')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '总用量' in html
    assert '5001000001' in html
    assert '5001000002' in html
    assert '5001000003' in html
    assert '5001000004' in html
    assert '8.0' in html
    assert '10.0' in html

    empty_product = models.create_product('域控', '空BOM成品')
    resp = client.get(f'/products/{empty_product}?expand=1')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '展开结果为空' in html

    resp = client.get(f'/products/{empty_product}')
    html = resp.get_data(as_text=True)
    assert '展开结果为空' not in html


def test_huge_integer_ids_never_500(app, client, make_user, login):
    _login_admin(make_user, login)
    _seed_product_categories(app)
    product = models.create_product('域控', '成品-HUGE')
    _raw('LEAF-HUGE')
    line_id = models.add_product_bom_line(product, 'LEAF-HUGE', qty=1, user_id=1)
    huge = '9' * 30
    negative_huge = '-' + huge
    before_lines = [
        (l['id'], l['child_part_id'], l['qty'])
        for l in models.get_product_bom_lines(product)
    ]
    before_bom = models.get_product_bom(product)
    before_audits = _audit_count(product, 'sync_project')

    for pid in (huge, negative_huge):
        assert client.get(f'/products/{pid}').status_code == 404, pid
        assert client.get(f'/products/{pid}/sync').status_code == 404, pid
        assert client.post(
            f'/products/{pid}',
            data={'action': 'delete_line', 'line_id': str(line_id)},
        ).status_code == 404, pid
        assert client.post(
            f'/products/{pid}',
            data={'action': 'add_line', 'child_identifier': 'LEAF-HUGE', 'qty': '1'},
        ).status_code == 404, pid
        assert client.post(
            f'/products/{pid}/sync', data={'project_id': '1'},
        ).status_code == 404, pid

    for bad_line_id in (huge, negative_huge):
        resp = client.post(
            f'/products/{product}',
            data={'action': 'delete_line', 'line_id': bad_line_id},
            follow_redirects=True,
        )
        assert resp.status_code == 200
        assert '无效的 BOM 行' in resp.get_data(as_text=True)
        assert [
            (l['id'], l['child_part_id'], l['qty'])
            for l in models.get_product_bom_lines(product)
        ] == before_lines

    for bad_project_id in (huge, negative_huge):
        resp = client.post(
            f'/products/{product}/sync',
            data={'project_id': bad_project_id},
            follow_redirects=True,
        )
        assert resp.status_code == 200
        assert '请选择要同步的项目' in resp.get_data(as_text=True)

        resp = client.get(
            f'/products/{product}/sync?project_id={bad_project_id}',
            follow_redirects=True,
        )
        assert resp.status_code == 200
        assert '项目参数无效' in resp.get_data(as_text=True)

    assert models.get_product_bom(product) == before_bom
    assert _audit_count(product, 'sync_project') == before_audits
    assert models.get_product_bom_lines(product)[0]['id'] == line_id


def test_sync_preview_empty_project_hides_confirm_form(app, client, make_user, login):
    _login_admin(make_user, login)
    _seed_product_categories(app)
    product = models.create_product('域控', '成品-空同步')
    project_id = models.create_project('空项目', '')

    resp = client.get(f'/products/{product}/sync?project_id={project_id}')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '没有可同步的 BOM 行' in html
    assert '确认同步' not in html
    assert f'action="/products/{product}/sync"' not in html
    assert 'name="project_id"' not in html
    assert '返回产品详情' in html
    assert f'/products/{product}' in html


def test_expand_page_flashes_error_on_cycle(app, client, make_user, login):
    _login_admin(make_user, login)
    _seed_product_categories(app)
    a = models.create_product('域控', '环A')
    b = models.create_product('PCBA（不带软件）', '环B')
    with models.transaction() as conn:
        for pid in (a, b):
            conn.execute(
                "INSERT INTO product_bom (product_part_id, source_type) VALUES (?, 'custom')",
                (pid,),
            )
        conn.execute(
            'INSERT INTO product_bom_line (product_part_id, child_part_id, qty) '
            'VALUES (?, ?, 1)', (a, b),
        )
        conn.execute(
            'INSERT INTO product_bom_line (product_part_id, child_part_id, qty) '
            'VALUES (?, ?, 1)', (b, a),
        )

    resp = client.get(f'/products/{a}?expand=1')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'BOM 存在循环引用' in html
    assert '总用量' not in html
