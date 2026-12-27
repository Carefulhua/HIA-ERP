from datetime import datetime
import pytest
import models
from models import transaction


def test_phase6_trace_reports_dashboard_end_to_end(
        app, client, make_part, make_supplier, make_user, login):
    user_id = make_user('p6user', 'pw123456', 'user')
    assert login('p6user', 'pw123456').status_code == 302
    supplier_id = make_supplier('加工厂-P6')
    fg = make_part('FG-P6', item_type='成品')
    raw = make_part('R-P6')
    models.add_product_bom_line(fg, 'R-P6', qty=2)

    po_id, po_no = models.create_po(supplier_id, None, [
        {'part_number': 'R-P6', 'quantity': 5, 'unit_price': 2},
    ])
    models.approve_po(po_id, user_id)
    item = models.get_po_items(po_id)[0]
    models.receive_po(po_id, {item['id']: 5}, user_id=user_id)
    raw_lot = models.get_lots(part_id=raw)[0]

    out_id, out_no = models.create_outsourcing_order(
        supplier_id, fg, 2, created_by=user_id)
    models.issue_outsourcing_materials(out_id, user_id=user_id)
    models.receive_outsourcing_order(out_id, 2, user_id=user_id)
    fg_lot = models.get_lots(part_id=fg)[0]
    assert fg_lot['source_type'] == 'outsourcing' and fg_lot['source_id'] == out_id

    cid = models.create_customer('验收客户-P6')
    order1, order1_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 2, 'unit_price': 50},
    ])
    models.confirm_sales_order(order1, user_id)
    line1 = models.get_sales_order_lines(order1)[0]
    ship_id, ship_no = models.create_shipment(order1, [
        {'order_line_id': line1['id'], 'qty': 2, 'lot_id': fg_lot['id']},
    ], created_by=user_id)
    models.ship_shipment(ship_id, user_id=user_id)
    assert models.get_sales_order(order1)['status'] == '已完成'

    # 追溯：成品批次 -> 委外单 -> 主仓来源发料批次（可追到采购单）-> 销售出库
    trace = models.trace_lot(fg_lot['id'])
    assert trace['source']['doc_no'] == out_no
    assert raw_lot['id'] in [l['id'] for l in trace['origin_lots']]
    assert trace['origin_lots'][0]['source_doc_no'] == po_no
    assert trace['issued_lots']
    moves = {m['move_type']: m for m in trace['moves']}
    assert moves['委外入库']['doc_no'] == out_no
    assert moves['销售出库']['doc_no'] == ship_no and moves['销售出库']['party_name'] == '验收客户-P6'
    raw_trace = models.trace_lot(raw_lot['id'])
    assert raw_trace['source']['doc_no'] == po_no
    assert [m['move_type'] for m in raw_trace['moves']] == ['采购入库', '委外发料']

    # 待齐套订单与缺料
    order2, order2_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 4, 'unit_price': 50},
    ])
    models.confirm_sales_order(order2, user_id)
    shortages = models.get_shortages(order2)
    assert shortages
    for row in models.get_shortage_report():
        part_gap = sum(s['gap_qty'] for s in models.get_shortages()
                       if s['part_id'] == row['part_id'])
        assert row['gap_qty'] == pytest.approx(part_gap)
    kitting = models.get_kitting_report()
    assert any(r['order_id'] == order2 for r in kitting)
    row2 = next(r for r in kitting if r['order_id'] == order2)
    view2 = models.get_sales_order_view(order2)
    assert row2['kitting_status'] == view2['kitting']['kitting_status']
    assert row2['gap_qty'] == pytest.approx(view2['kitting']['gap_qty'])

    # 看板：待审批 PO、待齐套订单、待发委外、缺料 TOP
    models.create_po(supplier_id, None, [
        {'part_number': 'R-P6', 'quantity': 2, 'unit_price': 1},
    ])
    models.create_outsourcing_order(supplier_id, fg, 1, created_by=user_id)
    dash_html = client.get('/dashboard').get_data(as_text=True)
    for text in ('待审批采购单', '待齐套订单', '待发委外', '缺料 TOP', 'R-P6'):
        assert text in dash_html

    # 呆滞报表与页面
    idle_part = make_part('R-IDLE-P6')
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        idle_lot = models.stock_in(conn, part_id=idle_part, warehouse_id=wh,
                                   qty=2, move_type='库存调整',
                                   lot_no='IDLE-P6', source_type='adjust')
        conn.execute("UPDATE stock_lot SET received_at = '2020-01-01 00:00:00' WHERE id = ?", (idle_lot,))
        conn.execute("UPDATE stock_move SET created_at = '2020-01-01 00:00:00' WHERE lot_id = ?", (idle_lot,))
    idle_rows = models.get_stagnant_stock(days=30, as_of='2020-02-01')
    assert [r['id'] for r in idle_rows] == [idle_lot]
    assert idle_rows[0]['idle_days'] == 31

    reports_html = client.get('/reports?days=30').get_data(as_text=True)
    for text in ('报表与追溯', 'IDLE-P6', 'R-IDLE-P6', order2_no, '缺料汇总', '齐套报表'):
        assert text in reports_html
    trace_html = client.get(f'/reports/trace?lot_id={fg_lot["id"]}').get_data(as_text=True)
    for text in (out_no, po_no, ship_no, '委外入库', '销售出库'):
        assert text in trace_html
    assert client.get('/reports').status_code == 200
