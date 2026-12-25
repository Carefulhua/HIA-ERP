import pytest
import models


def _approved_po(make_part, make_supplier, qty=10):
    part_id = make_part('R-100')
    sid = make_supplier('S1')
    po_id, _ = models.create_po(sid, None, [
        {'part_number': 'R-100', 'quantity': qty, 'unit_price': 2}], created_by=1)
    models.approve_po(po_id, 1)
    return po_id, models.get_po_items(po_id)[0], part_id


def test_receive_po_creates_lot_move_and_updates_cache(app, make_part, make_supplier):
    po_id, item, part_id = _approved_po(make_part, make_supplier)
    result = models.receive_po(po_id, {item['id']: 6}, user_id=3)
    assert result['status'] == '部分到货'
    assert models.get_po(po_id)['status'] == '部分到货'
    assert models.get_po_items(po_id)[0]['received_qty'] == 6
    lot = models.get_lots(part_id=part_id)[0]
    assert lot['qty'] == 6 and lot['source_type'] == 'purchase'
    assert lot['source_id'] == po_id and lot['supplier_id'] == models.get_po(po_id)['supplier_id']
    assert models.get_po(po_id)['order_number'] in lot['lot_no']
    moves, total = models.get_stock_moves(part_id=part_id)
    assert total == 1 and moves[0]['move_type'] == '采购入库'
    assert models.get_material(part_id)['stock_qty'] == 6
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='receive'").fetchone()[0] == 1
    conn.close()


def test_receive_po_blocks_pending_and_empty(app, make_part, make_supplier):
    part_id = make_part('R-101')
    sid = make_supplier('S1')
    po_id, _ = models.create_po(sid, None, [{'part_number': 'R-101', 'quantity': 5}])
    item = models.get_po_items(po_id)[0]
    with pytest.raises(ValueError, match='状态'):
        models.receive_po(po_id, {item['id']: 1}, 1)
    models.approve_po(po_id, 1)
    with pytest.raises(ValueError, match='收货数量'):
        models.receive_po(po_id, {}, 1)
    assert models.get_lots(part_id=part_id) == []
    assert models.get_po(po_id)['status'] == '已下单'


def test_receive_po_rejects_over_receive_atomically(app, make_part, make_supplier):
    make_part('R-102')
    make_part('R-103')
    sid = make_supplier('S1')
    po_id, _ = models.create_po(sid, None, [
        {'part_number': 'R-102', 'quantity': 10},
        {'part_number': 'R-103', 'quantity': 10},
    ])
    models.approve_po(po_id, 1)
    items = models.get_po_items(po_id)
    with pytest.raises(ValueError, match='超过'):
        models.receive_po(po_id, {items[0]['id']: 5, items[1]['id']: 11}, 3)
    assert [i['received_qty'] for i in models.get_po_items(po_id)] == [0, 0]
    assert models.get_po(po_id)['status'] == '已下单'
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM stock_lot').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM stock_move').fetchone()[0] == 0
    conn.close()


def test_receive_po_completes_after_multiple_receipts(app, make_part, make_supplier):
    po_id, item, part_id = _approved_po(make_part, make_supplier, qty=10)
    models.receive_po(po_id, {item['id']: 6}, 1)
    result = models.receive_po(po_id, {item['id']: 4}, 1)
    assert result['status'] == '已完成'
    assert models.get_lots(part_id=part_id)[0]['qty'] + models.get_lots(part_id=part_id)[1]['qty'] == 10
    assert models.get_material(part_id)['stock_qty'] == 10
    with pytest.raises(ValueError):
        models.receive_po(po_id, {item['id']: 1}, 1)


def test_receive_po_requires_material_link(app, make_part, make_supplier):
    po_id, item, _ = _approved_po(make_part, make_supplier)
    conn = models.get_connection()
    conn.execute('UPDATE purchase_order_item SET material_id=NULL WHERE id=?', (item['id'],))
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match='物料'):
        models.receive_po(po_id, {item['id']: 1}, 1)
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM stock_lot').fetchone()[0] == 0
    conn.close()


def test_receive_po_refreshes_demand_reservations_partial_full_and_idempotent(
        app, make_part, make_supplier):
    fg = make_part('FG-POR', item_type='成品')
    leaf = make_part('R-POR')
    models.add_product_bom_line(fg, 'R-POR', qty=1)
    cid = models.create_customer('客户POR')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5},
    ])
    models.confirm_sales_order(oid, user_id=1)
    demand = models.get_order_demands(oid)[0]
    assert demand['part_id'] == leaf
    assert demand['qty'] == pytest.approx(5.0)
    assert demand['reserved_qty'] == pytest.approx(0.0)
    assert demand['open_qty'] == pytest.approx(5.0)
    assert models.get_shortages(oid)[0]['gap_qty'] == pytest.approx(5.0)

    sid = make_supplier('S-POR')
    po_id, _ = models.create_po(sid, None, [
        {'part_number': 'R-POR', 'quantity': 5, 'unit_price': 2},
    ], created_by=1)
    models.approve_po(po_id, 1)
    item = models.get_po_items(po_id)[0]

    result = models.receive_po(po_id, {item['id']: 2}, user_id=1)
    assert result['status'] == '部分到货'
    assert sum(lot['qty'] for lot in models.get_lots(part_id=leaf)) == pytest.approx(2.0)
    demand = models.get_order_demands(oid)[0]
    assert demand['reserved_qty'] == pytest.approx(2.0)
    assert demand['open_qty'] == pytest.approx(3.0)
    assert models.get_shortages(oid)[0]['gap_qty'] == pytest.approx(3.0)

    result = models.receive_po(po_id, {item['id']: 3}, user_id=1)
    assert result['status'] == '已完成'
    assert models.get_po(po_id)['status'] == '已完成'
    demand = models.get_order_demands(oid)[0]
    assert demand['reserved_qty'] == pytest.approx(5.0)
    assert demand['open_qty'] == pytest.approx(0.0)
    assert models.get_shortages(oid) == []
    assert models.get_sales_order_view(oid)['lines'][0]['kitting_status'] == '已齐套'

    with models.transaction() as conn:
        assert models.refresh_demand_reservations(conn) == pytest.approx(0.0)
    assert models.get_order_demands(oid)[0]['reserved_qty'] == pytest.approx(5.0)
    conn = models.get_connection()
    active_total = conn.execute(
        "SELECT COALESCE(SUM(r.qty), 0) FROM reservation r "
        "JOIN demand d ON d.id = r.demand_id "
        "WHERE d.part_id = ? AND r.status = 'active'",
        (leaf,),
    ).fetchone()[0]
    conn.close()
    assert float(active_total) == pytest.approx(5.0)
