import pytest
import models
from models import transaction


def _setup(make_part, qty=10, price=12.5):
    fg = make_part('FG-SH', item_type='成品')
    leaf = make_part('R-SH')
    models.add_product_bom_line(fg, 'R-SH', qty=1)
    cid = models.create_customer('发货客户')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': qty, 'unit_price': price},
    ])
    return fg, leaf, cid, oid


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        return models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                               move_type='期初', lot_no=lot_no)


def _main_lot_qty(part_id):
    conn = models.get_connection()
    row = conn.execute('''
        SELECT COALESCE(SUM(sl.qty), 0) FROM stock_lot sl
        JOIN warehouse w ON w.id = sl.warehouse_id
        WHERE sl.part_id = ? AND w.code = 'WH-MAIN'
    ''', (part_id,)).fetchone()
    conn.close()
    return float(row[0])


def test_phase5_schema_tables_indexes_version_and_upgrade(app):
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {'shipment', 'shipment_line', 'statement', 'statement_line'} <= tables
    assert {'idx_sh_sales_order', 'idx_sh_customer', 'idx_sh_status',
            'idx_shl_shipment', 'idx_shl_order_line', 'idx_stmt_customer',
            'idx_stmt_period', 'idx_stmtl_statement'} <= indexes
    assert 5 in {r[0] for r in conn.execute('SELECT version FROM schema_version')}
    for table in ('statement_line', 'statement', 'shipment_line', 'shipment'):
        conn.execute(f'DROP TABLE {table}')
    conn.execute('DELETE FROM schema_version WHERE version = 5')
    conn.commit()
    conn.close()
    models.init_db()
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'shipment', 'shipment_line', 'statement', 'statement_line'} <= tables
    assert 5 in {r[0] for r in conn.execute('SELECT version FROM schema_version')}
    conn.close()
    models.init_db()


def test_create_and_ship_shipment_updates_stock_order_and_audit(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=10, price=12.5)
    models.confirm_sales_order(oid, user_id=1)
    lot1 = _stock(fg, 4, 'FG-L1')
    lot2 = _stock(fg, 6, 'FG-L2')
    line_id = models.get_sales_order_lines(oid)[0]['id']
    shipment_id, no = models.create_shipment(
        oid, [{'order_line_id': line_id, 'qty': 7}], notes='首批', created_by=2)
    assert no.startswith('SH-') and no.endswith('-001')
    sh = models.get_shipment(shipment_id)
    assert sh['status'] == '待发货' and sh['customer_name'] == '发货客户'
    sh_lines = models.get_shipment_lines(shipment_id)
    assert [(l['lot_id'], l['qty']) for l in sh_lines] == [(lot1, 4.0), (lot2, 3.0)]
    assert _main_lot_qty(fg) == 10.0
    result = models.ship_shipment(shipment_id, user_id=3)
    assert result == {'status': '已发货', 'order_status': '部分发货'}
    assert _main_lot_qty(fg) == 3.0
    assert models.get_material(fg)['stock_qty'] == pytest.approx(3.0)
    assert models.get_sales_order_lines(oid)[0]['shipped_qty'] == 7.0
    assert models.get_sales_order_lines(oid)[0]['status'] == '部分发货'
    assert models.get_sales_order(oid)['status'] == '部分发货'
    sh = models.get_shipment(shipment_id)
    assert sh['status'] == '已发货' and sh['ship_date']
    conn = models.get_connection()
    actions = {r[0] for r in conn.execute(
        "SELECT action FROM audit_log WHERE entity_type='shipment' AND entity_id=?",
        (shipment_id,))}
    moves = conn.execute(
        "SELECT COUNT(*) FROM stock_move WHERE ref_type='shipment' AND ref_id=? AND move_type='销售出库'",
        (shipment_id,)).fetchone()[0]
    conn.close()
    assert actions == {'create', 'ship'} and moves == 2
    # 再次发货被拒且库存不变
    with pytest.raises(ValueError, match='不可发货'):
        models.ship_shipment(shipment_id, user_id=3)
    assert _main_lot_qty(fg) == 3.0


def test_ship_full_marks_order_completed_and_ship_date_period(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=5)
    models.confirm_sales_order(oid, user_id=1)
    _stock(fg, 5, 'L1')
    line_id = models.get_sales_order_lines(oid)[0]['id']
    sid, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 5}])
    result = models.ship_shipment(sid, user_id=1)
    assert result['order_status'] == '已完成'
    assert models.get_sales_order(oid)['status'] == '已完成'
    assert models.get_sales_order_lines(oid)[0]['status'] == '已发货'
    assert models.get_shipment(sid)['ship_date']


def test_ship_rejects_over_and_repeat_atomically(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=5)
    models.confirm_sales_order(oid, user_id=1)
    lot1 = _stock(fg, 3, 'L1')
    _stock(fg, 3, 'L2')
    line_id = models.get_sales_order_lines(oid)[0]['id']
    with pytest.raises(ValueError, match='超过未发数量'):
        models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 6}])
    with pytest.raises(ValueError, match='请填写发货数量'):
        models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 0}])
    with pytest.raises(ValueError, match='批次库存不足'):
        models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 4, 'lot_id': lot1}])
    sid1, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 3, 'lot_id': lot1}])
    sid2, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 3}])
    models.ship_shipment(sid1, user_id=1)
    with pytest.raises(ValueError, match='超过未发数量'):
        models.ship_shipment(sid2, user_id=1)
    assert _main_lot_qty(fg) == 3.0
    assert models.get_sales_order_lines(oid)[0]['shipped_qty'] == 3.0
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM stock_move WHERE ref_id=? AND ref_type='shipment'", (sid2,)).fetchone()[0] == 0
    conn.close()
    assert models.get_shipment(sid2)['status'] == '待发货'


def test_ship_consumes_finished_demand_reservations(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=4)
    lot_id = _stock(fg, 4, 'L1')
    models.confirm_sales_order(oid, user_id=1)
    demand = next(d for d in models.get_order_demands(oid) if d['part_id'] == fg)
    assert demand['reserved_qty'] == pytest.approx(4.0)
    line_id = models.get_sales_order_lines(oid)[0]['id']
    sid, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 2}])
    models.ship_shipment(sid, user_id=1)
    d = next(d for d in models.get_order_demands(oid) if d['part_id'] == fg)
    assert d['fulfilled_qty'] == pytest.approx(2.0)
    assert d['reserved_qty'] == pytest.approx(2.0)
    conn = models.get_connection()
    consumed = conn.execute("SELECT COALESCE(SUM(qty),0) FROM reservation WHERE demand_id=? AND status='consumed'", (d['id'],)).fetchone()[0]
    active = conn.execute("SELECT COALESCE(SUM(qty),0) FROM reservation WHERE lot_id=? AND status='active'", (lot_id,)).fetchone()[0]
    conn.close()
    assert consumed == pytest.approx(2.0) and active == pytest.approx(2.0)


def test_shipment_does_not_steal_other_order_reservation(app, make_part):
    # 用无 BOM 的成品：缺口直接生成成品层 demand；第二单交期更早，补入的
    # L2 由 refresh 先预留给第二单，第一单只能用自己预留的 L1 3。
    fg = make_part('FG-SH-NOBOM', item_type='成品')
    cid = models.create_customer('发货客户')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 12.5,
         'due_date': '2027-02-01'},
    ])
    _stock(fg, 3, 'L1')
    models.confirm_sales_order(oid, user_id=1)  # 本订单预留 3，缺口 2
    oid2, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 3, 'unit_price': 5,
         'due_date': '2027-01-01'},
    ])
    models.confirm_sales_order(oid2, user_id=1)  # 无库存预留，缺口
    _stock(fg, 2, 'L2')
    with transaction() as conn:
        models.refresh_demand_reservations(conn)  # 第二单交期更早，预留 2
    line1 = models.get_sales_order_lines(oid)[0]['id']
    # 第一单只能用自己预留的 3，不能用第二单预留的 2
    with pytest.raises(ValueError, match='成品库存不足'):
        models.create_shipment(oid, [{'order_line_id': line1, 'qty': 4}])
    # 发货第一单 2，第二单仍能保留自己的 2
    sid, _ = models.create_shipment(oid, [{'order_line_id': line1, 'qty': 2}])
    models.ship_shipment(sid, user_id=1)
    conn = models.get_connection()
    active_other = conn.execute('''
        SELECT COALESCE(SUM(r.qty),0) FROM reservation r
        JOIN demand d ON d.id = r.demand_id
        WHERE d.order_id=? AND r.status='active'
    ''', (oid2,)).fetchone()[0]
    conn.close()
    assert active_other >= 2.0 - 1e-9


def test_order_update_cancel_blocked_by_shipment_or_outsourcing(app, make_part, make_supplier):
    fg, leaf, cid, oid = _setup(make_part, qty=5)
    models.confirm_sales_order(oid, user_id=1)
    _stock(fg, 5, 'L1')
    line_id = models.get_sales_order_lines(oid)[0]['id']
    sid, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 1}])
    with pytest.raises(ValueError, match='不可修改'):
        models.update_sales_order(oid, cid, [{'product_part_id': fg, 'qty': 2}], user_id=1)
    with pytest.raises(ValueError, match='不可取消'):
        models.cancel_sales_order(oid, user_id=1)
    # 草稿仍可改/取消
    draft_id, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 1}])
    models.update_sales_order(draft_id, cid, [{'product_part_id': fg, 'qty': 2}], user_id=1)
    models.cancel_sales_order(draft_id, user_id=1)
    # 无发货单但存在未取消委外单：不可改
    oid2, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 2}])
    models.confirm_sales_order(oid2, user_id=1)
    sup = make_supplier('加工厂S')
    out_id, _ = models.create_outsourcing_order(sup, fg, 1, sales_order_id=oid2, created_by=1)
    with pytest.raises(ValueError, match='不可修改'):
        models.update_sales_order(oid2, cid, [{'product_part_id': fg, 'qty': 1}], user_id=1)
    with pytest.raises(ValueError, match='不可取消'):
        models.cancel_sales_order(oid2, user_id=1)
    assert models.get_sales_order(oid2)['status'] == '已确认'
    models.cancel_outsourcing_order(out_id, user_id=1)
    models.cancel_sales_order(oid2, user_id=1)
    assert models.get_sales_order(oid2)['status'] == '已取消'


def test_validation_and_out_of_range_ids(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=5)
    with pytest.raises(ValueError, match='不可创建发货单'):
        models.create_shipment(oid, [{'order_line_id': 1, 'qty': 1}])  # 草稿
    models.confirm_sales_order(oid, user_id=1)
    line_id = models.get_sales_order_lines(oid)[0]['id']
    for bad_qty in ('nan', 'inf', 'abc', 0, -1, True, None):
        with pytest.raises(ValueError, match='数量'):
            models.create_shipment(oid, [{'order_line_id': line_id, 'qty': bad_qty}])
    with pytest.raises(ValueError, match='订单行不存在'):
        models.create_shipment(oid, [{'order_line_id': 2 ** 63, 'qty': 1}])
    with pytest.raises(ValueError, match='销售订单不存在'):
        models.create_shipment(2 ** 63, [{'order_line_id': line_id, 'qty': 1}])
    assert models.get_shipment(2 ** 63) is None
    assert models.get_shipments(sales_order_id=2 ** 63) == []


def test_refresh_reservations_includes_partially_shipped_orders(app, make_part):
    # 无 BOM 成品：库存 3 时确认 5 套订单 -> 覆盖 demand 3 + 缺口 demand 2
    fg = make_part('FG-SH-PARTIAL', item_type='成品')
    cid = models.create_customer('部分发货客户')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 10},
    ])
    _stock(fg, 3, 'L1')
    models.confirm_sales_order(oid, user_id=1)
    line_id = models.get_sales_order_lines(oid)[0]['id']
    sid, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 3}])
    models.ship_shipment(sid, user_id=1)
    assert models.get_sales_order(oid)['status'] == '部分发货'

    # 新入 5 个后，部分发货订单的剩余缺口也应自动获得预留（2 个）
    _stock(fg, 5, 'L2')
    with transaction() as conn:
        models.refresh_demand_reservations(conn)
    assert sum(d['reserved_qty'] for d in models.get_order_demands(oid)) == pytest.approx(2.0)

    # 后续订单不能抢走第一单剩余 2 个的预留
    oid2, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 10},
    ])
    models.confirm_sales_order(oid2, user_id=1)
    sid2, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 2}])
    result = models.ship_shipment(sid2, user_id=1)
    assert result['order_status'] == '已完成'
    assert models.get_sales_order(oid)['status'] == '已完成'
