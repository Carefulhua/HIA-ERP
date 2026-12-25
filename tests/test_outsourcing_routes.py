import models
from models import transaction


def _login(make_user, login):
    uid = make_user('worker', 'pw123456', 'user')
    login('worker', 'pw123456')
    return uid


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def _setup(make_part, make_supplier):
    fg = make_part('FG-WEB', item_type='成品')
    r1 = make_part('R-WEB1')
    r2 = make_part('R-WEB2')
    models.add_product_bom_line(fg, 'R-WEB1', qty=2, loss_rate=0.1)  # 2.2
    models.add_product_bom_line(fg, 'R-WEB2', qty=1)                  # 1.0
    _stock(r1, 11, 'W1')
    _stock(r2, 5, 'W2')
    sid = make_supplier('加工厂WEB')
    return fg, r1, r2, sid


def test_outsourcing_routes_require_login(client):
    for path in ('/outsourcing', '/outsourcing/new', '/outsourcing/1'):
        resp = client.get(path)
        assert resp.status_code == 302 and '/login' in resp.headers['Location']
    for path in ('/outsourcing/new', '/outsourcing/1/issue', '/outsourcing/1/receive', '/outsourcing/1/cancel'):
        resp = client.post(path, data={})
        assert resp.status_code == 302 and '/login' in resp.headers['Location']


def test_outsourcing_route_page_flow(client, make_part, make_supplier, make_user, login):
    uid = _login(make_user, login)
    fg, r1, r2, sid = _setup(make_part, make_supplier)

    # 非法新建：中文 flash、不落库、不 500
    bad = client.post('/outsourcing/new', data={
        'supplier_id': str(sid), 'product_part_id': str(fg), 'qty': '0',
        'sales_order_id': '', 'due_date': '', 'notes': '',
    }, follow_redirects=True)
    assert bad.status_code == 200 and '数量必须是大于 0 的数字' in bad.get_data(as_text=True)
    assert models.get_outsourcing_orders() == []
    empty = client.post('/outsourcing/new', data={}, follow_redirects=True)
    assert empty.status_code == 200

    resp = client.post('/outsourcing/new', data={
        'supplier_id': str(sid), 'product_part_id': str(fg), 'qty': '5',
        'sales_order_id': '', 'due_date': '2027-01-10', 'notes': '网页单',
    })
    assert resp.status_code == 302 and '/outsourcing/' in resp.headers['Location']
    out_id = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    order = models.get_outsourcing_order(out_id)
    assert order['created_by'] == uid and order['status'] == '待发料'
    out_no = order['out_no']

    page = client.get(f'/outsourcing/{out_id}').get_data(as_text=True)
    assert out_no in page and '待发料' in page and 'R-WEB1' in page and '委外入库' not in page
    listed = client.get(f'/outsourcing?status=待发料&supplier_id={sid}&search={out_no}')
    assert listed.status_code == 200 and out_no in listed.get_data(as_text=True)

    # 默认按该产品最近委外供应商预选
    form_html = client.get(f'/outsourcing/new?product_part_id={fg}').get_data(as_text=True)
    assert f'data-default-supplier="{sid}"' in form_html
    assert f'value="{sid}" selected' in form_html

    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    resp = client.post(f'/outsourcing/{out_id}/issue', data={
        f'issue_qty_{mats[r1]["id"]}': '4',
        f'issue_qty_{mats[r2]["id"]}': '',
    })
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '待发料'
    assert {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}[r1]['issued_qty'] == 4.0

    # 全空的发料提交必须报错而不是默认全发
    empty_issue = client.post(f'/outsourcing/{out_id}/issue',
                              data={f'issue_qty_{mats[r1]["id"]}': '', f'issue_qty_{mats[r2]["id"]}': ''},
                              follow_redirects=True)
    assert empty_issue.status_code == 200 and '请填写发料数量' in empty_issue.get_data(as_text=True)
    assert {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}[r2]['issued_qty'] == 0.0

    resp = client.post(f'/outsourcing/{out_id}/issue', data={
        f'issue_qty_{mats[r1]["id"]}': '7',
        f'issue_qty_{mats[r2]["id"]}': '5',
    })
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '已发料'

    # 外协仓库存可通过 /stock 查看
    sub_wh = next(w for w in models.get_warehouses() if w['code'] == f'WH-SUB-{sid}')
    stock_page = client.get(f'/stock?warehouse_id={sub_wh["id"]}')
    assert stock_page.status_code == 200
    stock_html = stock_page.get_data(as_text=True)
    assert '外协仓-加工厂WEB' in stock_html and 'R-WEB1' in stock_html

    bad_recv = client.post(f'/outsourcing/{out_id}/receive', data={'qty': '0', 'notes': ''},
                           follow_redirects=True)
    assert bad_recv.status_code == 200 and '收货数量必须大于0' in bad_recv.get_data(as_text=True)
    assert models.get_outsourcing_receipts(out_id) == []
    resp = client.post(f'/outsourcing/{out_id}/receive', data={'qty': '2', 'notes': '首批'})
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '部分完工'
    detail_html = client.get(f'/outsourcing/{out_id}').get_data(as_text=True)
    assert '部分完工' in detail_html and '首批' in detail_html and '委外耗用' in detail_html

    resp = client.post(f'/outsourcing/{out_id}/receive', data={'qty': '3', 'notes': ''})
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '已完工'
    assert models.get_outsourcing_receipts(out_id)[0]['qty'] == 3.0
    done_cancel = client.post(f'/outsourcing/{out_id}/cancel', follow_redirects=True)
    assert done_cancel.status_code == 200 and '不可取消' in done_cancel.get_data(as_text=True)

    # 新单直接页面取消
    resp = client.post('/outsourcing/new', data={
        'supplier_id': str(sid), 'product_part_id': str(fg), 'qty': '1',
        'sales_order_id': '', 'due_date': '', 'notes': '',
    })
    out2 = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    resp = client.post(f'/outsourcing/{out2}/cancel', follow_redirects=True)
    assert resp.status_code == 200 and '已取消' in resp.get_data(as_text=True)
    assert models.get_outsourcing_order(out2)['status'] == '已取消'

    # 不存在与超 64 位 ID 不 500
    assert client.get('/outsourcing/9999').status_code == 404
    assert client.get(f'/outsourcing/{2 ** 63}').status_code == 404
    huge = '9' * 100
    assert client.get(f'/outsourcing/{huge}').status_code == 404
    for action in ('issue', 'receive', 'cancel'):
        resp = client.post(f'/outsourcing/{huge}/{action}', data={})
        assert resp.status_code == 404
