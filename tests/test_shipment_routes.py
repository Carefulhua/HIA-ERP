import models
from models import transaction


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        return models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                               move_type='期初', lot_no=lot_no)


def _order(make_part, qty=5, price=10):
    fg = make_part('FG-RS', item_type='成品')
    make_part('R-RS')
    models.add_product_bom_line(fg, 'R-RS', qty=1)
    cid = models.create_customer('路由客户')
    oid, order_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': qty, 'unit_price': price},
    ])
    return fg, cid, oid, order_no


def test_shipment_routes_require_login(client):
    for path in ('/shipments', '/shipments/new', '/shipments/1'):
        resp = client.get(path)
        assert resp.status_code == 302 and '/login' in resp.headers['Location']
    assert client.post('/shipments/1').status_code == 302
    assert client.post('/shipments/new', data={}).status_code == 302


def test_shipment_missing_and_out_of_range_404(app, client, make_user, login):
    make_user('shipper', 'pw123456', 'user')
    login('shipper', 'pw123456')
    for sid in ('9999', str(2 ** 63)):
        assert client.get(f'/shipments/{sid}').status_code == 404
        assert client.post(f'/shipments/{sid}').status_code == 404


def test_shipment_form_create_detail_and_ship_flow(app, client, make_part, make_user, login):
    make_user('shipper', 'pw123456', 'user')
    login('shipper', 'pw123456')
    fg, cid, oid, order_no = _order(make_part)
    models.confirm_sales_order(oid, user_id=1)
    lot1 = _stock(fg, 3, 'LOT-A')
    lot2 = _stock(fg, 4, 'LOT-B')
    line_id = models.get_sales_order_lines(oid)[0]['id']

    page = client.get(f'/shipments/new?order_id={oid}')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'FG-RS' in html and 'LOT-A' in html and 'LOT-B' in html
    assert f'line_qty_{line_id}' in html and f'line_lot_{line_id}' in html

    resp = client.post('/shipments/new', data={
        'sales_order_id': str(oid), 'notes': '首批',
        f'line_qty_{line_id}': '3', f'line_lot_{line_id}': str(lot1),
    })
    assert resp.status_code == 302 and '/shipments/' in resp.headers['Location']
    sid = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    shipment = models.get_shipment(sid)
    assert shipment['status'] == '待发货' and shipment['shipment_no'].startswith('SH-')
    lines = models.get_shipment_lines(sid)
    assert len(lines) == 1 and lines[0]['lot_id'] == lot1 and lines[0]['qty'] == 3.0

    detail = client.get(f'/shipments/{sid}')
    assert detail.status_code == 200
    dhtml = detail.get_data(as_text=True)
    assert shipment['shipment_no'] in dhtml and 'LOT-A' in dhtml and '待发货' in dhtml

    resp = client.post(f'/shipments/{sid}')
    assert resp.status_code == 302
    assert models.get_shipment(sid)['status'] == '已发货'
    assert models.get_sales_order(oid)['status'] == '部分发货'
    assert models.get_sales_order_lines(oid)[0]['shipped_qty'] == 3.0
    assert models.get_material(fg)['stock_qty'] == 4.0

    repeated = client.post(f'/shipments/{sid}', follow_redirects=True)
    assert repeated.status_code == 200
    assert '不可发货' in repeated.get_data(as_text=True)
    assert models.get_material(fg)['stock_qty'] == 4.0
    assert models.get_shipment(sid)['status'] == '已发货'

    # 订单详情显示关联发货单与新建发货入口
    order_page = client.get(f'/orders/{oid}')
    assert order_page.status_code == 200
    ohtml = order_page.get_data(as_text=True)
    assert shipment['shipment_no'] in ohtml and '新建发货单' in ohtml
    assert f'/shipments/{sid}' in ohtml

    # 列表/筛选页
    listing = client.get(f'/shipments?search={shipment["shipment_no"]}')
    assert listing.status_code == 200
    lhtml = listing.get_data(as_text=True)
    assert shipment['shipment_no'] in lhtml and order_no in lhtml
    assert client.get('/shipments?customer_id=bad&sales_order_id=bad').status_code == 200


def test_shipment_invalid_form_inputs_flash_and_create_nothing(app, client, make_part, make_user, login):
    make_user('shipper', 'pw123456', 'user')
    login('shipper', 'pw123456')
    fg, cid, oid, order_no = _order(make_part, qty=3)
    models.confirm_sales_order(oid, user_id=1)
    _stock(fg, 3, 'LOT-C')
    line_id = models.get_sales_order_lines(oid)[0]['id']

    blank = client.post('/shipments/new', data={'sales_order_id': str(oid)}, follow_redirects=True)
    assert blank.status_code == 200 and '请填写发货数量' in blank.get_data(as_text=True)
    assert models.get_shipments() == []

    bad_qty = client.post('/shipments/new', data={
        'sales_order_id': str(oid), f'line_qty_{line_id}': 'abc',
    }, follow_redirects=True)
    assert bad_qty.status_code == 200 and '数量' in bad_qty.get_data(as_text=True)
    assert models.get_shipments() == []

    over = client.post('/shipments/new', data={
        'sales_order_id': str(oid), f'line_qty_{line_id}': '4',
    }, follow_redirects=True)
    assert over.status_code == 200 and '超过未发数量' in over.get_data(as_text=True)
    assert models.get_shipments() == []

    huge_order = client.post('/shipments/new', data={'sales_order_id': str(2 ** 63)}, follow_redirects=True)
    assert huge_order.status_code == 200 and '销售订单不存在' in huge_order.get_data(as_text=True)
    assert client.get('/shipments/new?order_id=bad').status_code == 200
