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


def _ship(make_part, qty, price, ship_date='2026-12-15'):
    fg = make_part(f'FG-ST-{qty}', item_type='成品')
    matches = models.get_customers(search='对账客户')
    cid = matches[0]['id'] if matches else models.create_customer('对账客户')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': qty, 'unit_price': price}])
    models.confirm_sales_order(oid, user_id=1)
    _stock(fg, qty, f'L-{fg}')
    line_id = models.get_sales_order_lines(oid)[0]['id']
    sid, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': qty}])
    models.ship_shipment(sid, user_id=1)
    if ship_date:
        conn = models.get_connection()
        conn.execute('UPDATE shipment SET ship_date=? WHERE id=?', (ship_date, sid))
        conn.commit()
        conn.close()
    return cid, oid, sid, line_id


def test_generate_statement_snapshots_period_lines(app, make_part):
    cid, oid, sid, line1 = _ship(make_part, 2, 10.5, '2026-12-15')
    fg2 = make_part('FG-ST2', item_type='成品')
    make_part('R-ST2')
    models.add_product_bom_line(fg2, 'R-ST2', qty=1)
    # 第二行同一订单，发 3
    oid2, _ = models.create_sales_order(cid, [{'product_part_id': fg2, 'qty': 3, 'unit_price': 4}], )
    models.confirm_sales_order(oid2, user_id=1)
    _stock(fg2, 3, 'L-ST2')
    line2 = models.get_sales_order_lines(oid2)[0]['id']
    s2, _ = models.create_shipment(oid2, [{'order_line_id': line2, 'qty': 3}])
    models.ship_shipment(s2, user_id=1)
    conn = models.get_connection()
    conn.execute("UPDATE shipment SET ship_date='2026-12-20' WHERE id=?", (s2,))
    conn.commit()
    conn.close()
    # 其他月份/其他客户不应计入
    cid2 = models.create_customer('对账客户B')
    fg3 = make_part('FG-ST3', item_type='成品')
    oid3, _ = models.create_sales_order(cid2, [{'product_part_id': fg3, 'qty': 1, 'unit_price': 99}])
    models.confirm_sales_order(oid3, user_id=1)
    _stock(fg3, 1, 'L-ST3')
    l3 = models.get_sales_order_lines(oid3)[0]['id']
    s3, _ = models.create_shipment(oid3, [{'order_line_id': l3, 'qty': 1}])
    models.ship_shipment(s3, user_id=1)
    conn = models.get_connection()
    conn.execute("UPDATE shipment SET ship_date='2026-11-30' WHERE id=?", (s3,))
    conn.commit()
    conn.close()

    stmt_id, no = models.generate_statement(cid, '2026-12', notes='月结', user_id=2)
    assert no.startswith('ST-202612-') and no.endswith('-001')
    stmt = models.get_statement(stmt_id)
    assert stmt['status'] == '待确认' and stmt['customer_name'] == '对账客户'
    assert stmt['period'] == '2026-12'
    assert stmt['qty'] == pytest.approx(5.0)
    assert stmt['amount'] == pytest.approx(2 * 10.5 + 3 * 4.0)
    lines = models.get_statement_lines(stmt_id)
    assert len(lines) == 2
    assert lines[0]['order_line_id'] == line1 and lines[0]['qty'] == 2.0
    assert lines[0]['unit_price'] == 10.5 and lines[0]['amount'] == 21.0
    assert lines[0]['part_number'].startswith('FG-ST')
    _, no2 = models.generate_statement(cid2, '2026-11', user_id=2)
    assert no2 == 'ST-202611-001'
    with pytest.raises(ValueError, match='没有已发货记录'):
        models.generate_statement(cid, '2026-10', user_id=2)
    with pytest.raises(ValueError, match='月份格式'):
        models.generate_statement(cid, '2026-13')
    with pytest.raises(ValueError, match='客户不存在'):
        models.generate_statement(9999, '2026-12')
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='statement' AND action='generate'").fetchone()[0] == 2
    conn.close()


def test_statement_snapshot_frozen_after_order_change(app, make_part):
    cid, oid, sid, line_id = _ship(make_part, 5, 10, '2026-12-20')
    stmt_id, _ = models.generate_statement(cid, '2026-12', user_id=1)
    # 改订单行单价/金额后，已生成对账快照保持不变
    conn = models.get_connection()
    conn.execute("UPDATE sales_order_line SET unit_price = 999, amount = 999 WHERE id = ?", (line_id,))
    conn.commit()
    conn.close()
    after = models.get_statement_lines(stmt_id)
    assert [(l['qty'], l['unit_price'], l['amount']) for l in after] == [(5.0, 10.0, 50.0)]
    assert models.get_statement(stmt_id)['amount'] == pytest.approx(50.0)
    # 同期间再次生成是新快照（未确认前允许），金额仍按新单价? 现规格：当前订单行单价快照，仅验证旧单不变
    assert models.get_statement(stmt_id)['amount'] == pytest.approx(50.0)


def test_confirm_statement_admin_lock_and_workbook(app, make_part):
    cid, oid, sid, line_id = _ship(make_part, 2, 12.5, '2026-12-05')
    stmt_id, no = models.generate_statement(cid, '2026-12', user_id=1)
    with pytest.raises(ValueError, match='用户ID无效'):
        models.confirm_statement(stmt_id, user_id=2 ** 63)
    result = models.confirm_statement(stmt_id, user_id=1)
    assert result == {'status': '已确认'}
    stmt = models.get_statement(stmt_id)
    assert stmt['status'] == '已确认' and stmt['confirmed_at']
    with pytest.raises(ValueError, match='不可确认'):
        models.confirm_statement(stmt_id, user_id=1)
    with pytest.raises(ValueError, match='已确认'):
        models.generate_statement(cid, '2026-12', user_id=1)
    with pytest.raises(ValueError, match='对账单不存在'):
        models.confirm_statement(2 ** 63, user_id=1)
    assert models.get_statement(2 ** 63) is None
    assert models.get_statements(customer_id=2 ** 63) == []
    buffer, filename = models.build_statement_workbook(stmt_id)
    assert filename == f'{no}.xlsx'
    wb = load_workbook(buffer)
    ws = wb['对账单']
    values = [[c.value for c in row] for row in ws.iter_rows()]
    flat = ' '.join(str(v) for row in values for v in row if v is not None)
    assert no in flat and '订单号' in flat and '小计' in flat and '25' in flat
    with pytest.raises(ValueError, match='对账单不存在'):
        models.build_statement_workbook(2 ** 63)
