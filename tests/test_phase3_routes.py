import models


def _setup_shortage(app, make_part, make_supplier):
    fg = make_part('FG-P3R', item_type='成品')
    leaf = make_part('R-P3R', unit_price=2.0)
    models.add_product_bom_line(fg, 'R-P3R', qty=2)
    sid = make_supplier('供应商P3')
    models.add_avl(leaf, sid, is_preferred=True)
    cid = models.create_customer('客户P3R')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 3}])
    models.confirm_sales_order(oid, 1)
    return fg, leaf, sid, cid, oid


def _login(make_user, login):
    make_user('boss', 'pw123456', 'admin')
    login('boss', 'pw123456')


def test_po_draft_requires_login(client):
    resp = client.post('/planning/po-draft')
    assert resp.status_code == 302 and '/login' in resp.headers['Location']


def test_po_draft_preview_renders_groups_and_csrf(app, client, make_part, make_supplier, make_user, login):
    _login(make_user, login)
    fg, leaf, sid, cid, oid = _setup_shortage(app, make_part, make_supplier)
    html = client.get('/planning').get_data(as_text=True)
    assert '生成采购订单草稿' in html and '/planning/po-draft' in html
    resp = client.post('/planning/po-draft')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'R-P3R' in html and '供应商P3' in html
    assert '未指定供应商' not in html
    assert 'name="group_key[]"' in html and 'name="group_supplier[]"' in html
    assert f'name="unit_price_{leaf}"' in html
    assert 'name="csrf_token"' in html


def test_po_draft_save_creates_pending_po_and_handles_errors(app, client, make_part, make_supplier, make_user, login):
    _login(make_user, login)
    fg, leaf, sid, cid, oid = _setup_shortage(app, make_part, make_supplier)
    draft = models.get_shortage_po_draft()
    group = draft['groups'][0]
    resp = client.post('/planning/po-draft', data={
        'action': 'save',
        'group_key[]': [group['group_key']],
        'group_supplier[]': [str(sid)],
        f'unit_price_{leaf}': '2.5',
    })
    assert resp.status_code == 302 and '/purchase-orders' in resp.headers['Location']
    pos, total = models.get_pos(status='待审批')
    assert total == 1
    po = pos[0]
    assert po['source_type'] == 'shortage' and po['total_amount'] == 15.0
    assert models.get_sales_order(oid)['order_no'] in po['source_ref']
    # 缺供应商
    resp = client.post('/planning/po-draft', data={
        'action': 'save', 'group_key[]': [group['group_key']], 'group_supplier[]': [''],
    }, follow_redirects=True)
    assert resp.status_code == 200 and '请为分组' in resp.get_data(as_text=True)
    assert models.get_pos()[1] == 1
    # 非法单价
    resp = client.post('/planning/po-draft', data={
        'action': 'save', 'group_key[]': [group['group_key']],
        'group_supplier[]': [str(sid)], f'unit_price_{leaf}': 'abc',
    }, follow_redirects=True)
    assert resp.status_code == 200 and '单价格式错误' in resp.get_data(as_text=True)
    assert models.get_pos()[1] == 1
    # 畸形键不 500
    resp = client.post('/planning/po-draft', data={
        'action': 'save', 'group_key[]': ['bogus'], 'group_supplier[]': ['x'],
    }, follow_redirects=True)
    assert resp.status_code == 200 and '请为分组「供应商P3」指定供应商' in resp.get_data(as_text=True)
    assert models.get_pos()[1] == 1


def test_po_draft_empty_and_unspecified_group(app, client, make_part, make_supplier, make_user, login):
    _login(make_user, login)
    resp = client.post('/planning/po-draft', follow_redirects=True)
    assert resp.status_code == 200 and '当前没有缺口' in resp.get_data(as_text=True)
    fg = make_part('FG-P3E', item_type='成品')
    leaf = make_part('R-P3E')
    models.add_product_bom_line(fg, 'R-P3E', qty=1)
    cid = models.create_customer('客户P3E')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 2}])
    models.confirm_sales_order(oid, 1)
    resp = client.post('/planning/po-draft')
    html = resp.get_data(as_text=True)
    assert '未指定供应商' in html and '<option value="">请选择供应商</option>' in html
