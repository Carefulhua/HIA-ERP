import pytest
import models
from models import transaction


def _bom(make_part):
    fg = make_part('FG-ISS', item_type='成品')
    r1 = make_part('R-ISS1')
    r2 = make_part('R-ISS2')
    models.add_product_bom_line(fg, 'R-ISS1', qty=2, loss_rate=0.1)  # 2.2
    models.add_product_bom_line(fg, 'R-ISS2', qty=0.5)                # 0.5
    return fg, r1, r2


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def _wh_id(code):
    return next(w['id'] for w in models.get_warehouses() if w['code'] == code)


def _sum_lot(part_id, warehouse_id):
    conn = models.get_connection()
    row = conn.execute(
        'SELECT COALESCE(SUM(qty), 0) FROM stock_lot WHERE part_id=? AND warehouse_id=?',
        (part_id, warehouse_id),
    ).fetchone()
    conn.close()
    return float(row[0])


def test_issue_partial_full_fifo_and_trace(app, make_part, make_supplier):
    fg, r1, r2 = _bom(make_part)
    sid = make_supplier('加工厂I')
    _stock(r1, 7, 'L1')
    _stock(r1, 4, 'L2')
    _stock(r2, 2.5, 'L3')
    out_id, out_no = models.create_outsourcing_order(sid, fg, 5, created_by=1)
    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    m1, m2 = mats[r1]['id'], mats[r2]['id']

    res = models.issue_outsourcing_materials(out_id, {m1: 4}, user_id=3)
    assert res['status'] == '待发料'
    assert res['issued'] == {m1: pytest.approx(4.0)}
    mats_after = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_after[r1]['issued_qty'] == pytest.approx(4.0)
    assert mats_after[r1]['loss_qty'] == pytest.approx(4.0)
    assert models.get_material(r1)['stock_qty'] == pytest.approx(7.0)
    assert models.get_material(r2)['stock_qty'] == pytest.approx(2.5)
    assert _sum_lot(r1, _wh_id(f'WH-SUB-{sid}')) == pytest.approx(4.0)

    with pytest.raises(ValueError, match='发料明细不存在'):
        models.issue_outsourcing_materials(out_id, {9999: 1})
    with pytest.raises(ValueError, match='发料数量格式错误'):
        models.issue_outsourcing_materials(out_id, {m1: 'abc'})
    with pytest.raises(ValueError, match='发料数量格式错误'):
        models.issue_outsourcing_materials(out_id, {m1: float('nan')})
    with pytest.raises(ValueError, match='请填写发料数量'):
        models.issue_outsourcing_materials(out_id, {})
    with pytest.raises(ValueError, match='请填写发料数量'):
        models.issue_outsourcing_materials(out_id, {m1: 0})
    with pytest.raises(ValueError, match='超过需求量'):
        models.issue_outsourcing_materials(out_id, {m1: 7.1})

    res2 = models.issue_outsourcing_materials(out_id, {m1: 7, m2: 2.5}, user_id=3)
    assert res2['status'] == '已发料'
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '已发料' and order['issued_at']
    mats_final = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_final[r1]['issued_qty'] == pytest.approx(11.0)
    assert mats_final[r1]['required_qty'] == pytest.approx(11.0)
    assert mats_final[r1]['remaining_qty'] == pytest.approx(0.0)
    assert mats_final[r2]['issued_qty'] == pytest.approx(2.5)
    assert models.get_material(r1)['stock_qty'] == pytest.approx(0.0)
    assert models.get_material(r2)['stock_qty'] == pytest.approx(0.0)
    main_wh = _wh_id('WH-MAIN')
    sub_wh = _wh_id(f'WH-SUB-{sid}')
    assert _sum_lot(r1, sub_wh) == pytest.approx(11.0)
    assert _sum_lot(r2, sub_wh) == pytest.approx(2.5)
    moves = models.get_outsourcing_moves(out_id)
    assert len(moves) == 7
    assert all(m['move_type'] == '委外发料' and m['ref_type'] == 'outsourcing_order'
               and m['ref_id'] == out_id for m in moves)
    assert sum(1 for m in moves if m['from_warehouse_id'] == main_wh) == 4
    assert sum(1 for m in moves if m['to_warehouse_id'] == sub_wh) == 3
    assert {m['part_id'] for m in moves} == {r1, r2}
    assert all(m['operator_id'] == 3 and m['notes'] == out_no for m in moves)
    with pytest.raises(ValueError, match='不可发料'):
        models.issue_outsourcing_materials(out_id, None)
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='outsourcing_order' AND action='issue'"
    ).fetchone()[0] == 2
    conn.close()


def test_issue_is_atomic_on_insufficient_stock(app, make_part, make_supplier):
    fg, r1, r2 = _bom(make_part)
    sid = make_supplier('加工厂I2')
    _stock(r1, 11, 'L1')  # R2 无库存：第二个物料失败必须回滚 R1
    out_id, _ = models.create_outsourcing_order(sid, fg, 5, created_by=1)
    with pytest.raises(ValueError, match='库存不足'):
        models.issue_outsourcing_materials(out_id, None, user_id=3)
    assert models.get_material(r1)['stock_qty'] == pytest.approx(11.0)
    assert models.get_material(r2)['stock_qty'] == pytest.approx(0.0)
    assert models.get_outsourcing_order(out_id)['status'] == '待发料'
    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats[r1]['issued_qty'] == pytest.approx(0.0)
    assert mats[r2]['issued_qty'] == pytest.approx(0.0)
    conn = models.get_connection()
    sub_stock = conn.execute('''
        SELECT COALESCE(SUM(sl.qty), 0)
        FROM stock_lot sl JOIN warehouse w ON w.id = sl.warehouse_id
        WHERE w.code = ? AND sl.part_id = ?
    ''', (f'WH-SUB-{sid}', r1)).fetchone()[0]
    conn.close()
    assert float(sub_stock) == pytest.approx(0.0)
    assert models.get_outsourcing_moves(out_id) == []
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='outsourcing_order' AND action='issue'"
    ).fetchone()[0] == 0
    conn.close()


def test_issue_refreshes_demand_reservations_and_external_not_reserved(app, make_part, make_supplier):
    fg = make_part('FG-RES', item_type='成品')
    leaf = make_part('R-RES')
    models.add_product_bom_line(fg, 'R-RES', qty=1)
    _stock(leaf, 10, 'L1')
    cid = models.create_customer('客户R')
    order_id, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 6}])
    models.confirm_sales_order(order_id, user_id=1)
    demand = models.get_order_demands(order_id)[0]
    assert demand['reserved_qty'] == pytest.approx(6.0)
    assert demand['open_qty'] == pytest.approx(0.0)

    sid = make_supplier('加工厂R')
    out_id, _ = models.create_outsourcing_order(sid, fg, 8, created_by=1)
    models.issue_outsourcing_materials(out_id, None, user_id=1)
    assert models.get_material(leaf)['stock_qty'] == pytest.approx(2.0)
    demand = models.get_order_demands(order_id)[0]
    assert demand['reserved_qty'] == pytest.approx(2.0)
    assert demand['open_qty'] == pytest.approx(4.0)
    assert models.get_shortages(order_id)[0]['gap_qty'] == pytest.approx(4.0)
    # 外协仓 8 件不参与订单预留
    assert _sum_lot(leaf, _wh_id(f'WH-SUB-{sid}')) == pytest.approx(8.0)
