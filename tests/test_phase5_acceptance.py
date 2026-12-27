import io
import pytest
from openpyxl import load_workbook
import models
from models import transaction


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        return models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                               move_type='期初', lot_no=lot_no)


def test_phase5_acceptance_shipment_and_statement(app, client, make_part, make_supplier, make_user, login):
    user_id = make_user('shipuser', 'pw123456', 'user')
    assert login('shipuser', 'pw123456').status_code == 302
    fg = make_part('FG-P5', item_type='成品')
    r = make_part('R-P5')
    models.add_product_bom_line(fg, 'R-P5', qty=1)
    cid = models.create_customer('发货验收客户')
    oid, order_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 8, 'unit_price': 25},
    ], customer_po_no='CP-P5')
    models.confirm_sales_order(oid, user_id=user_id)
    lot1 = _stock(fg, 3, 'LOT-P5-1')
    lot2 = _stock(fg, 5, 'LOT-P5-2')
    line_id = models.get_sales_order_lines(oid)[0]['id']

    # 新建页面（带 order_id）显示未发数量与批次
    page = client.get(f'/shipments/new?order_id={oid}')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'FG-P5' in html and 'LOT-P5-1' in html and 'LOT-P5-2' in html

    # 第一批：发 3（自动 FIFO -> LOT-P5-1）
    resp = client.post('/shipments/new', data={
        'sales_order_id': str(oid), 'notes': '首批',
        f'line_qty_{line_id}': '3', f'line_lot_{line_id}': '',
        'csrf_token': '',
    })
    assert resp.status_code == 302
    sid1 = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    sh1 = models.get_shipment(sid1)
    assert sh1['status'] == '待发货' and sh1['shipment_no'].startswith('SH-')
    resp = client.post(f'/shipments/{sid1}', data={'csrf_token': ''})
    assert resp.status_code == 302
    assert models.get_shipment(sid1)['status'] == '已发货'
    assert models.get_sales_order(oid)['status'] == '部分发货'
    assert models.get_sales_order_lines(oid)[0]['shipped_qty'] == 3.0
    assert sum(l['qty'] for l in models.get_lots(part_id=fg)) == 5.0

    # 第二批：发剩余 5，指定 lot2
    resp = client.post('/shipments/new', data={
        'sales_order_id': str(oid), 'notes': '尾批',
        f'line_qty_{line_id}': '5', f'line_lot_{line_id}': str(lot2),
        'csrf_token': '',
    })
    assert resp.status_code == 302
    sid2 = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    resp = client.post(f'/shipments/{sid2}', data={'csrf_token': ''})
    assert resp.status_code == 302
    assert models.get_shipment(sid2)['status'] == '已发货'
    assert models.get_sales_order(oid)['status'] == '已完成'
    assert models.get_sales_order_lines(oid)[0]['status'] == '已发货'
    assert models.get_sales_order_lines(oid)[0]['shipped_qty'] == 8.0
    assert models.get_material(fg)['stock_qty'] == 0.0
    # 不允许超发
    resp = client.post('/shipments/new', data={
        'sales_order_id': str(oid), f'line_qty_{line_id}': '1',
        f'line_lot_{line_id}': '', 'csrf_token': '',
    }, follow_redirects=True)
    assert '不可创建发货单' in resp.get_data(as_text=True)
    assert len(models.get_shipments(sales_order_id=oid)) == 2

    # 订单详情显示发货单
    detail = client.get(f'/orders/{oid}').get_data(as_text=True)
    assert models.get_shipment(sid1)['shipment_no'] in detail
    assert models.get_shipment(sid2)['shipment_no'] in detail

    # 对账：当前月份仅包含这两单发货
    from datetime import date
    period = date.today().strftime('%Y-%m')
    gen = client.get('/statements/generate')
    assert gen.status_code == 200
    resp = client.post('/statements/generate', data={
        'customer_id': str(cid), 'period': period, 'notes': '验收月结',
        'csrf_token': '',
    })
    assert resp.status_code == 302
    stmt_id = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    stmt = models.get_statement(stmt_id)
    assert stmt['status'] == '待确认' and stmt['customer_name'] == '发货验收客户'
    assert stmt['qty'] == pytest.approx(8.0)
    assert stmt['amount'] == pytest.approx(200.0)
    lines = models.get_statement_lines(stmt_id)
    assert len(lines) == 1 and lines[0]['order_no'] == order_no
    assert lines[0]['qty'] == 8.0 and lines[0]['unit_price'] == 25.0
    assert lines[0]['amount'] == pytest.approx(200.0)

    # 普通用户不能确认
    resp = client.post(f'/statements/{stmt_id}/confirm', data={'csrf_token': ''})
    assert resp.status_code == 403
    assert models.get_statement(stmt_id)['status'] == '待确认'
    # admin 登录可确认
    make_user('admin_p5', 'pw123456', 'admin')
    client.get('/logout')
    assert login('admin_p5', 'pw123456').status_code == 302
    resp = client.post(f'/statements/{stmt_id}/confirm', data={'csrf_token': ''})
    assert resp.status_code == 302
    assert models.get_statement(stmt_id)['status'] == '已确认'
    # 导出 Excel
    resp = client.get(f'/statements/{stmt_id}/export')
    assert resp.status_code == 200
    wb = load_workbook(io.BytesIO(resp.data))
    ws = wb['对账单']
    text = ' '.join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
    assert stmt['statement_no'] in text and order_no in text and '200' in text

    # 审计
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='shipment' AND action='ship'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='statement' AND action IN ('generate','confirm')").fetchone()[0] == 2
    conn.close()
