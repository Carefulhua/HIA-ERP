import pytest
import models
from models import transaction


def _stock_in(part_id, qty, lot_no, source_type='adjust'):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        return models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                               move_type='库存调整', lot_no=lot_no,
                               source_type=source_type)


def test_stagnant_stock_days_warehouse_and_validation(app, make_part):
    part_id = make_part('R-IDLE-T')
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        old_id = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=5,
                                 move_type='库存调整', lot_no='OLD', source_type='adjust')
        recent_id = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=3,
                                    move_type='库存调整', lot_no='RECENT', source_type='adjust')
        gone_id = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=4,
                                  move_type='库存调整', lot_no='GONE', source_type='adjust')
        conn.execute("UPDATE stock_lot SET received_at = '2026-11-01 00:00:00' WHERE id = ?", (old_id,))
        conn.execute("UPDATE stock_move SET created_at = '2026-11-01 00:00:00' WHERE lot_id = ?", (old_id,))
        conn.execute("UPDATE stock_lot SET received_at = '2026-12-20 00:00:00' WHERE id = ?", (recent_id,))
        conn.execute("UPDATE stock_move SET created_at = '2026-12-20 00:00:00' WHERE lot_id = ?", (recent_id,))
        models.stock_out(conn, lot_id=gone_id, qty=4, move_type='库存调整')
    rows = models.get_stagnant_stock(days=30, as_of='2026-12-31')
    assert [r['id'] for r in rows] == [old_id]
    assert rows[0]['idle_days'] == 60 and rows[0]['qty'] == 5.0
    assert rows[0]['lot_no'] == 'OLD' and rows[0]['warehouse_code'] == 'WH-MAIN'
    ids0 = [r['id'] for r in models.get_stagnant_stock(days=0, as_of='2026-12-31')]
    assert ids0 == [old_id, recent_id]
    assert models.get_stagnant_stock(days=0, as_of='2026-12-31', warehouse_id=99999) == []
    for bad in (-1, True, 'abc', 1.5, None):
        with pytest.raises(ValueError, match='呆滞天数必须为非负整数'):
            models.get_stagnant_stock(days=bad)
    with pytest.raises(ValueError, match='日期格式无效'):
        models.get_stagnant_stock(days=1, as_of='not-a-date')


def test_shortage_report_aggregates_parts_and_matches_shortages(app, make_part):
    fg = make_part('FG-RPT-T', item_type='成品')
    r1 = make_part('R-RPT1-T')
    r2 = make_part('R-RPT2-T')
    models.add_product_bom_line(fg, 'R-RPT1-T', qty=2)
    models.add_product_bom_line(fg, 'R-RPT2-T', qty=1)
    cid = models.create_customer('报表客户-T')
    o1, no1 = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 5, 'unit_price': 1}])
    o2, no2 = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 2, 'unit_price': 1}])
    models.confirm_sales_order(o1, 1)
    models.confirm_sales_order(o2, 1)

    rows = models.get_shortage_report()
    assert [r['part_id'] for r in rows] == [r1, r2]
    r1_row = rows[0]
    assert r1_row['gap_qty'] == pytest.approx(14.0)
    assert r1_row['demand_count'] == 2 and r1_row['order_count'] == 2
    assert no1 in r1_row['order_nos'] and no2 in r1_row['order_nos']
    assert r1_row['gap_qty'] == pytest.approx(sum(
        s['gap_qty'] for s in models.get_shortages() if s['part_id'] == r1))


def test_shortage_report_empty(app):
    assert models.get_shortage_report() == []


def test_kitting_report_tracks_partial_full_and_excludes_draft_cancelled(app, make_part):
    fg = make_part('FG-KIT-T', item_type='成品')
    leaf = make_part('R-KIT-T')
    models.add_product_bom_line(fg, 'R-KIT-T', qty=2)
    cid = models.create_customer('齐套客户-T')
    oid, order_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 3, 'unit_price': 10},
    ])
    models.confirm_sales_order(oid, 1)
    draft_id, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 1, 'unit_price': 10},
    ])

    rows = models.get_kitting_report()
    assert [r['order_id'] for r in rows] == [oid]
    row = rows[0]
    assert row['order_no'] == order_no and row['line_count'] == 1
    assert row['kitting_status'] == '待齐套'
    assert row['required_qty'] == pytest.approx(6.0)
    assert row['covered_qty'] == pytest.approx(0.0)
    assert row['gap_qty'] == pytest.approx(6.0)

    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=2,
                        move_type='库存调整', lot_no='K1', source_type='adjust')
        models.refresh_demand_reservations(conn)
    row = models.get_kitting_report()[0]
    assert row['kitting_status'] == '部分齐套'
    assert row['covered_qty'] == pytest.approx(2.0)
    assert row['gap_qty'] == pytest.approx(4.0)
    assert models.get_sales_order_view(oid)['kitting']['kitting_status'] == '部分齐套'

    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=4,
                        move_type='库存调整', lot_no='K2', source_type='adjust')
        models.refresh_demand_reservations(conn)
    row = models.get_kitting_report()[0]
    assert row['kitting_status'] == '已齐套' and row['gap_qty'] == pytest.approx(0.0)

    with transaction() as conn:
        conn.execute("UPDATE sales_order SET status = '已取消' WHERE id = ?", (draft_id,))
    assert [r['order_id'] for r in models.get_kitting_report()] == [oid]


def test_operations_dashboard_counts_and_shortage_top(app, make_part, make_supplier):
    fg = make_part('FG-OPS-T', item_type='成品')
    leaf = make_part('R-OPS-T')
    models.add_product_bom_line(fg, 'R-OPS-T', qty=2)
    supplier_id = make_supplier('看板供应商-T')
    cid = models.create_customer('看板客户-T')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 3, 'unit_price': 1},
    ])
    models.confirm_sales_order(oid, 1)
    models.create_po(supplier_id, None, [
        {'part_number': 'R-OPS-T', 'quantity': 2, 'unit_price': 1},
    ])
    models.create_outsourcing_order(supplier_id, fg, 1)

    ops = models.get_operations_dashboard()
    assert ops['pending_po_count'] == 1
    assert ops['pending_kitting_order_count'] == 1
    assert ops['pending_outsourcing_count'] == 1
    assert len(ops['shortage_top']) == 1
    top = ops['shortage_top'][0]
    assert top['part_id'] == leaf and top['gap_qty'] == pytest.approx(6.0)
    assert top['part_number'] == 'R-OPS-T'


@pytest.mark.parametrize('bad', ['²', '9' * 5000])
def test_stagnant_stock_rejects_non_ascii_or_huge_digit_strings(app, bad):
    with pytest.raises(ValueError, match='呆滞天数必须为非负整数'):
        models.get_stagnant_stock(days=bad)


def test_stagnant_stock_falls_back_to_received_at_without_moves(app, make_part):
    part_id = make_part('R-IDLE-NOMOVE')
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        cursor = conn.execute(
            "INSERT INTO stock_lot (part_id, warehouse_id, lot_no, qty, source_type, received_at) "
            "VALUES (?, ?, 'NOMOVE-LOT', 2, 'initial', '2026-01-01 00:00:00')",
            (part_id, wh),
        )
        lot_id = cursor.lastrowid
    rows = models.get_stagnant_stock(days=30, as_of='2026-02-01')
    target = next(r for r in rows if r['id'] == lot_id)
    assert target['lot_no'] == 'NOMOVE-LOT'
    assert target['idle_days'] == 31
    assert models.get_stagnant_stock(
        days=30, as_of='2026-02-01', warehouse_id=10 ** 100) == []


def test_kitting_report_status_filter_includes_production_and_partial(app, make_part):
    fg = make_part('FG-KIT-STATUS', item_type='成品')
    cid = models.create_customer('齐套状态客户')
    ids = {}
    for status in ('草稿', '已确认', '生产中', '部分发货', '已完成', '已取消'):
        order_id, _ = models.create_sales_order(cid, [
            {'product_part_id': fg, 'qty': 1, 'unit_price': 1},
        ])
        with transaction() as conn:
            conn.execute('UPDATE sales_order SET status = ? WHERE id = ?', (status, order_id))
        ids[status] = order_id
    rows = models.get_kitting_report()
    assert {r['order_id'] for r in rows} == {
        ids['已确认'], ids['生产中'], ids['部分发货'],
    }
