import io
from openpyxl import load_workbook
import models
from models import transaction


def _shipped(make_part):
    fg = make_part('FG-RST', item_type='成品')
    cid = models.create_customer('对账路由客户')
    oid, order_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 2, 'unit_price': 15},
    ])
    models.confirm_sales_order(oid, user_id=1)
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=fg, warehouse_id=wh, qty=2,
                        move_type='期初', lot_no='LOT-RST')
    line_id = models.get_sales_order_lines(oid)[0]['id']
    sid, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 2}])
    models.ship_shipment(sid, user_id=1)
    conn = models.get_connection()
    conn.execute("UPDATE shipment SET ship_date='2026-12-10' WHERE id=?", (sid,))
    conn.commit()
    conn.close()
    return cid, oid, order_no


def test_statement_routes_require_login(client):
    for path in ('/statements', '/statements/generate', '/statements/1', '/statements/1/export'):
        resp = client.get(path)
        assert resp.status_code == 302 and '/login' in resp.headers['Location']
    assert client.post('/statements/1/confirm').status_code == 302
    assert client.post('/statements/generate', data={}).status_code == 302


def test_statement_generate_detail_permissions_and_export(app, client, make_part, make_user, login):
    cid, oid, order_no = _shipped(make_part)
    make_user('clerk', 'pw123456', 'user')
    make_user('boss', 'pw123456', 'admin')
    login('clerk', 'pw123456')

    listing = client.get('/statements')
    assert listing.status_code == 200 and '暂无对账单' in listing.get_data(as_text=True)
    assert client.get('/statements?customer_id=bad&period=2026-12&status=x').status_code == 200

    page = client.get('/statements/generate')
    assert page.status_code == 200 and '对账路由客户' in page.get_data(as_text=True)

    invalid = client.post('/statements/generate', data={
        'customer_id': str(cid), 'period': '2026-13', 'notes': '',
    }, follow_redirects=True)
    assert invalid.status_code == 200 and '月份格式' in invalid.get_data(as_text=True)
    assert models.get_statements() == []

    resp = client.post('/statements/generate', data={
        'customer_id': str(cid), 'period': '2026-12', 'notes': '月结',
    })
    assert resp.status_code == 302 and '/statements/' in resp.headers['Location']
    stmt_id = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    statement = models.get_statement(stmt_id)
    assert statement['statement_no'] == 'ST-202612-001'
    assert statement['status'] == '待确认'

    detail = client.get(f'/statements/{stmt_id}')
    assert detail.status_code == 200
    html = detail.get_data(as_text=True)
    assert 'ST-202612-001' in html and '对账路由客户' in html and order_no in html
    assert 'FG-RST' in html and '30.00' in html and '待确认' in html
    assert '确认对账单' not in html  # 普通用户无确认表单

    forbidden = client.post(f'/statements/{stmt_id}/confirm')
    assert forbidden.status_code == 403
    assert models.get_statement(stmt_id)['status'] == '待确认'

    client.get('/logout')
    assert login('boss', 'pw123456').status_code == 302
    admin_detail = client.get(f'/statements/{stmt_id}').get_data(as_text=True)
    assert '确认对账单' in admin_detail
    confirm = client.post(f'/statements/{stmt_id}/confirm')
    assert confirm.status_code == 302
    assert models.get_statement(stmt_id)['status'] == '已确认'
    assert models.get_statement(stmt_id)['confirmed_at']

    repeat = client.post(f'/statements/{stmt_id}/confirm', follow_redirects=True)
    assert repeat.status_code == 200 and '不可确认' in repeat.get_data(as_text=True)

    filtered = client.get('/statements', query_string={
        'customer_id': str(cid), 'period': '2026-12', 'status': '已确认',
    })
    assert filtered.status_code == 200
    fhtml = filtered.get_data(as_text=True)
    assert 'ST-202612-001' in fhtml
    empty_filter = client.get('/statements', query_string={'status': '待确认'})
    assert 'ST-202612-001' not in empty_filter.get_data(as_text=True)

    export = client.get(f'/statements/{stmt_id}/export')
    assert export.status_code == 200
    assert export.mimetype == 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    assert 'attachment' in export.headers.get('Content-Disposition', '')
    assert 'ST-202612-001.xlsx' in export.headers.get('Content-Disposition', '')
    wb = load_workbook(io.BytesIO(export.data))
    ws = wb['对账单']
    text = ' '.join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
    assert 'ST-202612-001' in text and order_no in text and '小计' in text and '30' in text

    for sid in ('9999', str(2 ** 63)):
        assert client.get(f'/statements/{sid}').status_code == 404
        assert client.get(f'/statements/{sid}/export').status_code == 404
        assert client.post(f'/statements/{sid}/confirm').status_code == 404
