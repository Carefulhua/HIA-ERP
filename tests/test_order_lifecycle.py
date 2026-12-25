import pytest
import models
from models import transaction


def _setup(make_part, qty=3):
    fg = make_part('FG-L', item_type='成品')
    leaf = make_part('R-L')
    models.add_product_bom_line(fg, 'R-L', qty=2)
    cid = models.create_customer('客户L')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': qty, 'unit_price': 10},
    ], due_date='2026-12-31')
    return fg, leaf, cid, oid


def _stock(part_id, qty, lot_no='L1'):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def _active_reserved(part_id):
    conn = models.get_connection()
    row = conn.execute('''
        SELECT COALESCE(SUM(r.qty), 0) FROM reservation r
        JOIN demand d ON d.id = r.demand_id JOIN stock_lot sl ON sl.id = r.lot_id
        WHERE d.part_id = ? AND r.status = 'active'
    ''', (part_id,)).fetchone()
    conn.close()
    return float(row[0])


def test_update_draft_and_confirmed_reconfirm(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=3)
    _stock(leaf, 4)  # need 6 -> gap 2
    models.confirm_sales_order(oid, user_id=1)
    old_ids = [d['id'] for d in models.get_order_demands(oid)]
    r = models.update_sales_order(oid, cid, [
        {'product_part_id': fg, 'qty': 1, 'unit_price': 12},
    ], user_id=1)
    assert r['status'] == '已确认' and r['demand_count'] == 1
    order = models.get_sales_order(oid)
    assert order['status'] == '已确认'
    assert models.get_sales_order_lines(oid)[0]['qty'] == 1.0
    assert models.get_sales_order_lines(oid)[0]['amount'] == 12.0
    demands = models.get_order_demands(oid)
    assert len(demands) == 1 and demands[0]['qty'] == pytest.approx(2.0)
    assert demands[0]['reserved_qty'] == pytest.approx(2.0)
    assert demands[0]['open_qty'] == pytest.approx(0.0)
    assert demands[0]['id'] not in old_ids
    assert _active_reserved(leaf) == pytest.approx(2.0)
    assert models.get_sales_order_view(oid)['lines'][0]['kitting_status'] == '已齐套'
    assert models.get_sales_order_view(oid)['kitting']['kitting_status'] == '已齐套'

    draft_id, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 2, 'unit_price': 1},
    ])
    r2 = models.update_sales_order(draft_id, cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 2},
    ], customer_po_no='D2', user_id=1)
    assert r2['status'] == '草稿' and r2['demand_count'] == 0
    assert models.get_sales_order(draft_id)['customer_po_no'] == 'D2'
    assert models.get_sales_order_lines(draft_id)[0]['amount'] == 10.0


def test_update_confirmed_rolls_back_on_invalid_input(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=3)
    _stock(leaf, 4)
    models.confirm_sales_order(oid, user_id=1)
    before_demands = models.get_order_demands(oid)
    with pytest.raises(ValueError, match='第 2 行：数量必须大于0'):
        models.update_sales_order(oid, cid, [
            {'product_part_id': fg, 'qty': 1},
            {'product_part_id': leaf, 'qty': 0},
        ], user_id=1)
    assert models.get_sales_order(oid)['status'] == '已确认'
    assert models.get_sales_order_lines(oid)[0]['qty'] == 3.0
    assert [d['id'] for d in models.get_order_demands(oid)] == [d['id'] for d in before_demands]
    assert _active_reserved(leaf) == pytest.approx(4.0)


def test_cancel_releases_and_blocks_after_production(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=3)
    _stock(leaf, 4)
    models.confirm_sales_order(oid, user_id=1)
    assert _active_reserved(leaf) == pytest.approx(4.0)
    models.cancel_sales_order(oid, user_id=1)
    assert models.get_sales_order(oid)['status'] == '已取消'
    assert models.get_order_demands(oid) == []
    assert _active_reserved(leaf) == 0.0
    # 释放后的库存可被新订单预留
    oid2, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 2}])
    models.confirm_sales_order(oid2, user_id=1)
    assert _active_reserved(leaf) == pytest.approx(4.0)
    with pytest.raises(ValueError, match='不可取消'):
        models.cancel_sales_order(oid, user_id=1)
    conn = models.get_connection()
    conn.execute("UPDATE sales_order SET status='生产中' WHERE id=?", (oid2,))
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match='不可修改'):
        models.update_sales_order(oid2, cid, [{'product_part_id': fg, 'qty': 1}])
    with pytest.raises(ValueError, match='不可取消'):
        models.cancel_sales_order(oid2, user_id=1)
    draft_id, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 1}])
    models.cancel_sales_order(draft_id, user_id=1)
    assert models.get_sales_order(draft_id)['status'] == '已取消'


def test_refresh_demand_reservations_fills_gap_idempotently(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=3)  # need 6, stock 0
    models.confirm_sales_order(oid, user_id=1)
    assert models.get_order_demands(oid)[0]['open_qty'] == pytest.approx(6.0)
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=4,
                        move_type='期初', lot_no='L1')
        added = models.refresh_demand_reservations(conn)
    assert added == pytest.approx(4.0)
    assert _active_reserved(leaf) == pytest.approx(4.0)
    d = models.get_order_demands(oid)[0]
    assert d['open_qty'] == pytest.approx(2.0)
    assert models.get_sales_order_view(oid)['lines'][0]['kitting_status'] == '部分齐套'
    with transaction() as conn:
        assert models.refresh_demand_reservations(conn) == pytest.approx(0.0)
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=2,
                        move_type='期初', lot_no='L2')
        assert models.refresh_demand_reservations(conn) == pytest.approx(2.0)
    assert models.get_order_demands(oid)[0]['open_qty'] == pytest.approx(0.0)
    assert models.get_sales_order_view(oid)['lines'][0]['kitting_status'] == '已齐套'


def test_stock_adjust_route_refreshes_reservations(app, client, make_part, make_user, login):
    fg, leaf, cid, oid = _setup(make_part, qty=3)
    models.confirm_sales_order(oid, user_id=1)
    make_user('tester', 'pass123', 'user')
    login('tester', 'pass123')
    wh = next(w for w in models.get_warehouses() if w['code'] == 'WH-MAIN')
    resp = client.post('/stock/adjust', data={
        'part_id': str(leaf), 'warehouse_id': str(wh['id']),
        'direction': 'in', 'qty': '4', 'notes': '到货',
    })
    assert resp.status_code == 302
    assert _active_reserved(leaf) == pytest.approx(4.0)
    assert models.get_order_demands(oid)[0]['open_qty'] == pytest.approx(2.0)
