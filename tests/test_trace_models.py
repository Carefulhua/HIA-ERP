import models
from models import transaction


def test_trace_purchase_lot_source_and_moves(app, make_part, make_supplier):
    part_id = make_part('R-TR-PO')
    supplier_id = make_supplier('采购供应商-TR')
    po_id, po_no = models.create_po(supplier_id, None, [
        {'part_number': 'R-TR-PO', 'quantity': 10, 'unit_price': 2},
    ])
    models.approve_po(po_id, 1)
    item = models.get_po_items(po_id)[0]
    models.receive_po(po_id, {item['id']: 10}, user_id=1)
    lot = models.get_lots(part_id=part_id)[0]

    trace = models.trace_lot(lot['id'])
    assert trace['lot']['id'] == lot['id']
    assert trace['lot']['part_number'] == 'R-TR-PO'
    assert trace['lot']['warehouse_code'] == 'WH-MAIN'
    assert trace['source'] == {
        'doc_type': 'purchase_order', 'doc_id': po_id, 'label': '采购订单',
        'doc_no': po_no, 'status': '已完成', 'supplier_name': '采购供应商-TR',
        'sales_order_no': '',
    }
    assert trace['origin_lots'] == [] and trace['issued_lots'] == []
    assert len(trace['moves']) == 1
    move = trace['moves'][0]
    assert move['move_type'] == '采购入库' and move['qty'] == 10.0
    assert move['doc_type'] == 'purchase_order' and move['doc_no'] == po_no
    assert move['party_name'] == '采购供应商-TR'


def test_trace_outsourcing_lot_origin_issue_lots_and_shipment_flow(
        app, make_part, make_supplier):
    raw_id = make_part('R-TR-OUT')
    fg_id = make_part('FG-TR-OUT', item_type='成品')
    models.add_product_bom_line(fg_id, 'R-TR-OUT', qty=1)
    supplier_id = make_supplier('加工厂-TR')
    customer_id = models.create_customer('追溯客户-TR')

    po_id, po_no = models.create_po(supplier_id, None, [
        {'part_number': 'R-TR-OUT', 'quantity': 10, 'unit_price': 2},
    ])
    models.approve_po(po_id, 1)
    item = models.get_po_items(po_id)[0]
    models.receive_po(po_id, {item['id']: 10}, user_id=1)
    raw_lot = models.get_lots(part_id=raw_id)[0]

    out_id, out_no = models.create_outsourcing_order(
        supplier_id, fg_id, 2, created_by=1)
    models.issue_outsourcing_materials(out_id, user_id=1)
    models.receive_outsourcing_order(out_id, 2, user_id=1)
    finished_lot = models.get_lots(part_id=fg_id)[0]

    sub_wh = next(w for w in models.get_warehouses() if w['code'] == f'WH-SUB-{supplier_id}')
    issue_lot = next(
        lot for lot in models.get_lots(part_id=raw_id, warehouse_id=sub_wh['id'],
                                       include_zero=True)
        if lot['source_type'] == 'outsourcing_issue'
    )

    trace = models.trace_lot(finished_lot['id'])
    assert trace['source']['doc_type'] == 'outsourcing_order'
    assert trace['source']['doc_no'] == out_no
    assert trace['source']['supplier_name'] == '加工厂-TR'
    assert [l['id'] for l in trace['origin_lots']] == [raw_lot['id']]
    assert trace['origin_lots'][0]['source_doc_no'] == po_no
    assert [l['id'] for l in trace['issued_lots']] == [issue_lot['id']]

    order_id, _ = models.create_sales_order(customer_id, [
        {'product_part_id': fg_id, 'qty': 2, 'unit_price': 50},
    ])
    models.confirm_sales_order(order_id, 1)
    line = models.get_sales_order_lines(order_id)[0]
    ship_id, ship_no = models.create_shipment(order_id, [
        {'order_line_id': line['id'], 'qty': 2, 'lot_id': finished_lot['id']},
    ], created_by=1)
    models.ship_shipment(ship_id, user_id=1)

    trace2 = models.trace_lot(finished_lot['id'])
    types = [m['move_type'] for m in trace2['moves']]
    assert '委外入库' in types and '销售出库' in types
    sale = next(m for m in trace2['moves'] if m['move_type'] == '销售出库')
    assert sale['doc_type'] == 'shipment' and sale['doc_no'] == ship_no
    assert sale['party_name'] == '追溯客户-TR' and sale['related_order_no']

    raw_trace = models.trace_lot(raw_lot['id'])
    raw_types = [m['move_type'] for m in raw_trace['moves']]
    assert raw_types == ['采购入库', '委外发料']
    issue_move = raw_trace['moves'][1]
    assert issue_move['doc_type'] == 'outsourcing_order'
    assert issue_move['doc_no'] == out_no
    assert raw_trace['source']['doc_no'] == po_no


def test_trace_adjust_lot_and_invalid_ids(app, make_part):
    part_id = make_part('R-TR-ADJ')
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        lot_id = models.stock_in(
            conn, part_id=part_id, warehouse_id=wh, qty=5,
            move_type='库存调整', lot_no='ADJ-TR', source_type='adjust',
            ref_type='adjust',
        )
    trace = models.trace_lot(lot_id)
    assert trace['source']['doc_type'] == '' and trace['source']['label'] == '库存调整'
    assert trace['origin_lots'] == [] and trace['issued_lots'] == []
    assert [m['move_type'] for m in trace['moves']] == ['库存调整']

    assert models.trace_lot('abc') is None
    assert models.trace_lot(True) is None
    assert models.trace_lot(2 ** 63) is None
    assert models.trace_lot('9' * 100) is None
    assert models.trace_lot(999999) is None


def test_trace_includes_zero_qty_origin_and_issued_lots(app, make_part, make_supplier):
    raw_id = make_part('R-TR-ZERO')
    fg_id = make_part('FG-TR-ZERO', item_type='成品')
    models.add_product_bom_line(fg_id, 'R-TR-ZERO', qty=1)
    supplier_id = make_supplier('加工厂-TR-ZERO')

    po_id, _ = models.create_po(supplier_id, None, [
        {'part_number': 'R-TR-ZERO', 'quantity': 2, 'unit_price': 1},
    ])
    models.approve_po(po_id, 1)
    item = models.get_po_items(po_id)[0]
    models.receive_po(po_id, {item['id']: 2}, user_id=1)
    raw_lot = models.get_lots(part_id=raw_id)[0]

    out_id, _ = models.create_outsourcing_order(supplier_id, fg_id, 2, created_by=1)
    models.issue_outsourcing_materials(out_id, user_id=1)
    main_wh_id = next(w['id'] for w in models.get_warehouses() if w['type'] == 'main')
    assert models.get_lots(part_id=raw_id, warehouse_id=main_wh_id) == []
    models.receive_outsourcing_order(out_id, 2, user_id=1)
    finished_lot = models.get_lots(part_id=fg_id)[0]

    trace = models.trace_lot(finished_lot['id'])
    assert [l['id'] for l in trace['origin_lots']] == [raw_lot['id']]
    assert trace['origin_lots'][0]['qty'] == 0.0
    assert len(trace['issued_lots']) == 1
    assert trace['issued_lots'][0]['qty'] == 0.0
