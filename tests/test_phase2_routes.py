import models


def _setup(app, make_part):
    fg = make_part('FG-R', item_type='成品')
    leaf = make_part('R-R')
    models.add_product_bom_line(fg, 'R-R', qty=2)
    return fg, leaf


def _login_admin(make_user, login):
    make_user('boss', 'pw123456', 'admin')
    login('boss', 'pw123456')


def test_phase2_routes_require_login(client):
    for path in ('/customers', '/customers/new', '/orders', '/orders/new', '/planning'):
        resp = client.get(path)
        assert resp.status_code == 302 and '/login' in resp.headers['Location']
    assert client.post('/orders/1/confirm').status_code == 302


def test_customer_routes_crud_and_validation(app, client, make_user, login):
    _login_admin(make_user, login)
    resp = client.post('/customers/new', data={
        'name': '上海客户', 'contact_person': '王五', 'phone': '021-1',
        'email': 'c@example.com', 'address': '上海', 'payment_terms': '月结', 'notes': 'n',
    })
    assert resp.status_code == 302 and resp.headers['Location'].endswith('/customers')
    cid = models.get_customers(search='上海客户')[0]['id']
    page = client.get('/customers?search=上海').get_data(as_text=True)
    assert '上海客户' in page and '王五' in page
    resp = client.post(f'/customers/{cid}/edit', data={
        'name': '上海客户改', 'contact_person': '赵六', 'phone': '', 'email': '',
        'address': '', 'payment_terms': '', 'notes': '',
    })
    assert resp.status_code == 302
    assert models.get_customer(cid)['name'] == '上海客户改'
    bad = client.post('/customers/new', data={'name': '   '}, follow_redirects=True)
    assert bad.status_code == 200 and '客户名称不能为空' in bad.get_data(as_text=True)


def test_order_routes_full_flow(app, client, make_part, make_user, login):
    _login_admin(make_user, login)
    fg, leaf = _setup(app, make_part)
    cid = models.create_customer('客户R')
    assert client.get('/orders/new').status_code == 200
    resp = client.post('/orders/new', data={
        'customer_id': str(cid), 'customer_po_no': 'CP-9',
        'order_date': '2026-12-01', 'due_date': '2026-12-31', 'notes': '首批',
        'product_part_id[]': [str(fg)], 'qty[]': ['3'], 'unit_price[]': ['10'],
        'line_due_date[]': ['2026-12-20'], 'line_notes[]': ['行备注'],
    })
    assert resp.status_code == 302 and '/orders/' in resp.headers['Location']
    oid = models.get_sales_orders(search='CP-9')[0]['id']
    detail = client.get(f'/orders/{oid}').get_data(as_text=True)
    assert 'CP-9' in detail and 'FG-R' in detail and '草稿' in detail and '编辑' in detail
    # 非法表单：无行/数量错误不创建、不 500
    bad = client.post('/orders/new', data={
        'customer_id': str(cid), 'product_part_id[]': [str(fg)], 'qty[]': ['0'],
        'unit_price[]': ['1'], 'line_due_date[]': [''], 'line_notes[]': [''],
    }, follow_redirects=True)
    assert bad.status_code == 200 and '数量必须大于0' in bad.get_data(as_text=True)
    assert len(models.get_sales_orders()) == 1
    # 有库存 -> 确认 -> 部分齐套
    with models.transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=2,
                        move_type='期初', lot_no='L1')
    resp = client.post(f'/orders/{oid}/confirm', follow_redirects=True)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '已确认' in html and '部分齐套' in html
    assert models.get_sales_order(oid)['status'] == '已确认'
    # 计划页展示订单/缺口/在途提示
    page = client.get('/planning').get_data(as_text=True)
    assert 'SO-' in page and 'R-R' in page and '部分齐套' in page and '缺口' in page
    # 确认后编辑改量：重新展开
    resp = client.post(f'/orders/{oid}/edit', data={
        'customer_id': str(cid), 'customer_po_no': 'CP-9',
        'order_date': '2026-12-01', 'due_date': '2026-12-31', 'notes': '',
        'product_part_id[]': [str(fg)], 'qty[]': ['1'], 'unit_price[]': ['12'],
        'line_due_date[]': [''], 'line_notes[]': [''],
    }, follow_redirects=True)
    assert resp.status_code == 200 and '已齐套' in resp.get_data(as_text=True)
    assert models.get_sales_order_lines(oid)[0]['qty'] == 1.0
    # 取消释放
    resp = client.post(f'/orders/{oid}/cancel', follow_redirects=True)
    assert resp.status_code == 200 and '已取消' in resp.get_data(as_text=True)
    assert models.get_sales_order(oid)['status'] == '已取消'
    assert models.get_order_demands(oid) == []


def test_order_edit_and_missing_ids_do_not_500(app, client, make_part, make_user, login):
    _login_admin(make_user, login)
    fg = make_part('FG-E', item_type='成品')
    cid = models.create_customer('客户E')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 1}])
    conn = models.get_connection()
    conn.execute("UPDATE sales_order SET status='生产中' WHERE id=?", (oid,))
    conn.commit()
    conn.close()
    resp = client.get(f'/orders/{oid}/edit', follow_redirects=True)
    assert resp.status_code == 200 and '不可编辑' in resp.get_data(as_text=True)
    assert client.get('/orders/9999').status_code == 404
    assert client.get('/orders/9999/edit').status_code == 404
    assert client.post('/orders/9999/confirm').status_code == 404
    assert client.post('/orders/9999/cancel').status_code == 404
    assert client.post('/customers/new', data={'name': 'x'}).status_code == 302
    assert client.get('/planning').status_code == 200


def test_out_of_range_and_malformed_ids_never_500(app, client, make_part, make_user, login):
    _login_admin(make_user, login)
    fg = make_part('FG-H', item_type='成品')
    make_part('R-H')
    models.add_product_bom_line(fg, 'R-H', qty=2)
    cid = models.create_customer('客户H')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 1}])
    huge_ids = (str(2 ** 63), '9' * 100)

    for raw in ('', 'abc', '1.5', str(2 ** 63), '9' * 100, '-' + '9' * 100):
        resp = client.get('/orders', query_string={'customer_id': raw})
        assert resp.status_code == 200, raw

    for raw in huge_ids:
        assert client.get(f'/customers/{raw}/edit').status_code == 404, raw
        assert client.post(
            f'/customers/{raw}/edit', data={'name': 'X'}
        ).status_code == 404, raw
        assert client.get(f'/orders/{raw}').status_code == 404, raw
        assert client.get(f'/orders/{raw}/edit').status_code == 404, raw
        assert client.post(f'/orders/{raw}/edit', data={
            'customer_id': str(cid), 'product_part_id[]': [str(fg)],
            'qty[]': ['1'], 'unit_price[]': ['1'],
            'line_due_date[]': [''], 'line_notes[]': [''],
        }).status_code == 404, raw
        assert client.post(f'/orders/{raw}/confirm').status_code == 404, raw
        assert client.post(f'/orders/{raw}/cancel').status_code == 404, raw

    resp = client.post('/orders/new', data={
        'customer_id': '9' * 100, 'product_part_id[]': [str(fg)],
        'qty[]': ['1'], 'unit_price[]': ['1'],
        'line_due_date[]': [''], 'line_notes[]': [''],
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert '客户不存在' in resp.get_data(as_text=True)

    resp = client.post('/orders/new', data={
        'customer_id': str(cid), 'product_part_id[]': ['9' * 100],
        'qty[]': ['1'], 'unit_price[]': ['1'],
        'line_due_date[]': [''], 'line_notes[]': [''],
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert '产品不存在' in resp.get_data(as_text=True)

    resp = client.post(f'/orders/{oid}/edit', data={
        'customer_id': '9' * 100, 'product_part_id[]': [str(fg)],
        'qty[]': ['1'], 'unit_price[]': ['1'],
        'line_due_date[]': [''], 'line_notes[]': [''],
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert '客户不存在' in resp.get_data(as_text=True)

    assert len(models.get_sales_orders()) == 1
    assert models.get_sales_order(oid)['customer_id'] == cid
