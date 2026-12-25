import pytest
import models
from models import transaction


def _stock(part_id, qty, lot_no='L1'):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def _fg_with_leaf(make_part):
    fg = make_part('FG-1', item_type='成品')
    sub = make_part('SUB-1', item_type='半成品')
    r1 = make_part('R-1')
    r2 = make_part('R-2')
    models.add_product_bom_line(fg, 'SUB-1', qty=1)
    models.add_product_bom_line(fg, 'R-2', qty=0.5)
    models.add_product_bom_line(sub, 'R-1', qty=2, loss_rate=0.1)  # per FG 2.2
    return fg, sub, r1, r2


def test_confirm_expands_net_demand_and_reservations(app, make_part):
    fg, sub, r1, r2 = _fg_with_leaf(make_part)
    _stock(r1, 3)
    cid = models.create_customer('客户A')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 100},
    ], due_date='2026-12-31')
    result = models.confirm_sales_order(oid, user_id=1)
    assert result['status'] == '已确认' and result['demand_count'] == 3
    assert models.get_sales_order(oid)['status'] == '已确认'
    demands = models.get_order_demands(oid)
    r1_rows = [d for d in demands if d['part_id'] == r1]
    assert sum(d['qty'] for d in r1_rows) == pytest.approx(11.0)  # 5 * 2 * 1.1
    assert sum(d['reserved_qty'] for d in r1_rows) == pytest.approx(3.0)
    assert sum(d['open_qty'] for d in r1_rows) == pytest.approx(8.0)
    r2_rows = [d for d in demands if d['part_id'] == r2]
    assert sum(d['qty'] for d in r2_rows) == pytest.approx(2.5)
    assert sum(d['reserved_qty'] for d in r2_rows) == 0.0
    assert not [d for d in demands if d['part_id'] == sub]
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM reservation WHERE status='active'").fetchone()[0] == 1
    assert conn.execute("SELECT qty FROM reservation WHERE status='active'").fetchone()[0] == pytest.approx(3.0)
    conn.close()
    view = models.get_sales_order_view(oid)
    line = view['lines'][0]
    assert line['kitting_status'] == '部分齐套'
    assert line['gap_qty'] == pytest.approx(10.5)
    shortages = models.get_shortages(oid)
    assert {s['part_id'] for s in shortages} == {r1, r2}
    r1_s = next(s for s in shortages if s['part_id'] == r1)
    assert r1_s['gap_qty'] == pytest.approx(8.0)
    assert r1_s['suggested_qty'] == pytest.approx(8.0)


def test_confirm_consumes_finished_stock_before_expanding_children(app, make_part):
    fg, sub, r1, r2 = _fg_with_leaf(make_part)
    _stock(fg, 4)
    cid = models.create_customer('客户A')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 5}], due_date='2026-12-31')
    models.confirm_sales_order(oid, user_id=1)
    demands = models.get_order_demands(oid)
    fg_rows = [d for d in demands if d['part_id'] == fg]
    assert len(fg_rows) == 1 and fg_rows[0]['qty'] == pytest.approx(4.0)
    assert fg_rows[0]['reserved_qty'] == pytest.approx(4.0)
    # 剩余 1 套展开：R1=2.2, R2=0.5
    assert sum(d['qty'] for d in demands if d['part_id'] == r1) == pytest.approx(2.2)
    assert sum(d['qty'] for d in demands if d['part_id'] == r2) == pytest.approx(0.5)


def test_confirm_rejects_cycle_and_depth_atomically(app, make_part):
    fg = make_part('FG-C', item_type='成品')
    sub = make_part('SUB-C', item_type='半成品')
    models.add_product_bom_line(fg, 'SUB-C', qty=1)
    conn = models.get_connection()
    conn.execute('INSERT INTO product_bom_line (product_part_id, child_part_id, qty) VALUES (?, ?, 1)',
                 (sub, fg))
    conn.commit()
    conn.close()
    cid = models.create_customer('客户A')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 1}])
    with pytest.raises(ValueError, match='循环引用'):
        models.confirm_sales_order(oid, user_id=1)
    assert models.get_sales_order(oid)['status'] == '草稿'
    assert models.get_order_demands(oid) == []

    # 21 层边链：part0 -> part1 -> ... -> part21，深度 21 应拒绝
    parts = [make_part(f'D{i}', item_type='成品' if i == 0 else '原材料') for i in range(22)]
    conn = models.get_connection()
    for i in range(21):
        conn.execute('INSERT INTO product_bom_line (product_part_id, child_part_id, qty) VALUES (?, ?, 1)',
                     (parts[i], parts[i + 1]))
    conn.commit()
    conn.close()
    oid2, _ = models.create_sales_order(cid, [{'product_part_id': parts[0], 'qty': 1}])
    with pytest.raises(ValueError, match='超过 20 层'):
        models.confirm_sales_order(oid2, user_id=1)
    assert models.get_sales_order(oid2)['status'] == '草稿'
    assert models.get_order_demands(oid2) == []


def test_confirm_is_frozen_after_bom_change_and_only_draft_confirms(app, make_part):
    fg = make_part('FG-F', item_type='成品')
    r1 = make_part('R-F1')
    r2 = make_part('R-F2')
    models.add_product_bom_line(fg, 'R-F1', qty=2)
    cid = models.create_customer('客户A')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 3}])
    models.confirm_sales_order(oid, user_id=1)
    with pytest.raises(ValueError, match='不可确认'):
        models.confirm_sales_order(oid, user_id=1)
    models.add_product_bom_line(fg, 'R-F2', qty=5)  # 确认后改 BOM
    demands = models.get_order_demands(oid)
    assert {d['part_id'] for d in demands} == {r1}
    assert sum(d['qty'] for d in demands) == pytest.approx(6.0)


def test_in_transit_po_is_hint_only(app, make_part, make_supplier):
    fg = make_part('FG-T', item_type='成品')
    r1 = make_part('R-T1')
    models.add_product_bom_line(fg, 'R-T1', qty=1)
    cid = models.create_customer('客户A')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 5}], due_date='2026-12-31')
    models.confirm_sales_order(oid, user_id=1)
    sid = make_supplier('供应商A')
    po_id, _ = models.create_po(sid, None, [
        {'part_number': 'R-T1', 'quantity': 4, 'unit_price': 1},
    ], expected_at='2026-12-15')
    models.approve_po(po_id, 1)
    shortages = models.get_shortages(oid)
    assert len(shortages) == 1
    assert shortages[0]['gap_qty'] == pytest.approx(5.0)
    assert shortages[0]['in_transit_qty'] == pytest.approx(4.0)
    assert shortages[0]['suggested_qty'] == pytest.approx(5.0)
    assert models.get_order_demands(oid)[0]['reserved_qty'] == 0.0
