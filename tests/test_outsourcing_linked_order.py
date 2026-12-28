import pytest
import models
from models import transaction


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def _demands(order_id):
    return {d['part_id']: d for d in models.get_order_demands(order_id)}


def _reservation_sums(demand_id):
    conn = models.get_connection()
    rows = conn.execute(
        'SELECT status, COALESCE(SUM(qty), 0) FROM reservation '
        'WHERE demand_id = ? GROUP BY status',
        (demand_id,),
    ).fetchall()
    conn.close()
    return {row[0]: float(row[1]) for row in rows}


def test_issue_advances_order_and_consumes_leaf_reservations(
        app, make_part, make_supplier, make_user):
    uid = make_user('issuer', 'pw123456', 'user')
    fg = make_part('FG-LINK', item_type='成品')
    r1 = make_part('R-LINK1')
    r2 = make_part('R-LINK2')
    models.add_product_bom_line(fg, 'R-LINK1', qty=2)
    models.add_product_bom_line(fg, 'R-LINK2', qty=1)
    _stock(r1, 10, 'L1')
    _stock(r2, 5, 'L2')
    cid = models.create_customer('关联客户')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 10},
    ])
    models.confirm_sales_order(oid, user_id=1)
    assert models.get_sales_order(oid)['status'] == '已确认'
    sid = make_supplier('关联加工厂')
    out_id, _ = models.create_outsourcing_order(sid, fg, 5, sales_order_id=oid, created_by=uid)
    # 创建阶段保持已确认，发料才推进生产
    assert models.get_sales_order(oid)['status'] == '已确认'
    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    m1, m2 = mats[r1]['id'], mats[r2]['id']

    models.issue_outsourcing_materials(out_id, {m1: 4}, user_id=uid)
    assert models.get_outsourcing_order(out_id)['status'] == '待发料'
    assert models.get_sales_order(oid)['status'] == '生产中'
    assert models.get_sales_order_lines(oid)[0]['status'] == '生产中'
    d = _demands(oid)
    assert d[r1]['qty'] == pytest.approx(10.0)
    assert d[r1]['fulfilled_qty'] == pytest.approx(4.0)
    assert d[r1]['reserved_qty'] == pytest.approx(6.0)
    assert d[r1]['open_qty'] == pytest.approx(0.0)
    assert d[r2]['fulfilled_qty'] == pytest.approx(0.0)
    assert d[r2]['reserved_qty'] == pytest.approx(5.0)
    assert _reservation_sums(d[r1]['id']) == {'active': pytest.approx(6.0), 'consumed': pytest.approx(4.0)}
    assert _reservation_sums(d[r2]['id']) == {'active': pytest.approx(5.0)}
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='sales_order' AND entity_id=? AND action='start_production'",
        (oid,)).fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='outsourcing_order' AND entity_id=? AND action='issue'",
        (out_id,)).fetchone()[0] == 1
    conn.close()

    models.issue_outsourcing_materials(out_id, {m1: 6, m2: 5}, user_id=uid)
    assert models.get_outsourcing_order(out_id)['status'] == '已发料'
    assert models.get_sales_order(oid)['status'] == '生产中'
    d = _demands(oid)
    assert d[r1]['fulfilled_qty'] == pytest.approx(10.0)
    assert d[r1]['reserved_qty'] == pytest.approx(0.0)
    assert d[r1]['open_qty'] == pytest.approx(0.0)
    assert d[r2]['fulfilled_qty'] == pytest.approx(5.0)
    assert d[r2]['reserved_qty'] == pytest.approx(0.0)
    assert _reservation_sums(d[r1]['id']) == {'consumed': pytest.approx(10.0)}
    assert _reservation_sums(d[r2]['id']) == {'consumed': pytest.approx(5.0)}
    assert models.get_material(r1)['stock_qty'] == pytest.approx(0.0)
    assert models.get_material(r2)['stock_qty'] == pytest.approx(0.0)
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='sales_order' AND entity_id=? AND action='start_production'",
        (oid,)).fetchone()[0] == 1
    conn.close()


def test_issue_consumption_isolated_to_linked_order_and_product(
        app, make_part, make_supplier, make_user):
    uid = make_user('issuer2', 'pw123456', 'user')
    leaf = make_part('R-SHARE')
    fg_a = make_part('FG-SHARE-A', item_type='成品')
    fg_b = make_part('FG-SHARE-B', item_type='成品')
    models.add_product_bom_line(fg_a, 'R-SHARE', qty=1)
    models.add_product_bom_line(fg_b, 'R-SHARE', qty=1)
    _stock(leaf, 5, 'LS')
    cid = models.create_customer('隔离客户')
    oid_a, _ = models.create_sales_order(cid, [
        {'product_part_id': fg_a, 'qty': 2, 'unit_price': 5},
    ])
    oid_b, _ = models.create_sales_order(cid, [
        {'product_part_id': fg_b, 'qty': 3, 'unit_price': 5},
    ])
    models.confirm_sales_order(oid_a, user_id=1)
    models.confirm_sales_order(oid_b, user_id=1)
    sid = make_supplier('隔离加工厂')
    out_id, _ = models.create_outsourcing_order(sid, fg_a, 2, sales_order_id=oid_a, created_by=uid)
    models.issue_outsourcing_materials(out_id, None, user_id=uid)

    da = _demands(oid_a)
    db = _demands(oid_b)
    assert da[leaf]['fulfilled_qty'] == pytest.approx(2.0)
    assert da[leaf]['reserved_qty'] == pytest.approx(0.0)
    assert da[leaf]['open_qty'] == pytest.approx(0.0)
    assert db[leaf]['fulfilled_qty'] == pytest.approx(0.0)
    assert db[leaf]['reserved_qty'] == pytest.approx(3.0)
    assert db[leaf]['open_qty'] == pytest.approx(0.0)
    assert models.get_sales_order(oid_a)['status'] == '生产中'
    assert models.get_sales_order(oid_b)['status'] == '已确认'
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='sales_order' AND entity_id=? AND action='start_production'",
        (oid_b,)).fetchone()[0] == 0
    conn.close()


def test_issue_linked_draft_order_does_not_advance_status(
        app, make_part, make_supplier, make_user):
    uid = make_user('issuer3', 'pw123456', 'user')
    fg = make_part('FG-DRAFT-LINK', item_type='成品')
    leaf = make_part('R-DRAFT-LINK')
    models.add_product_bom_line(fg, 'R-DRAFT-LINK', qty=1)
    _stock(leaf, 2, 'LD')
    cid = models.create_customer('草稿客户L')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 2, 'unit_price': 5},
    ])  # 草稿
    sid = make_supplier('草稿加工厂')
    out_id, _ = models.create_outsourcing_order(sid, fg, 2, sales_order_id=oid, created_by=uid)
    models.issue_outsourcing_materials(out_id, None, user_id=uid)
    assert models.get_sales_order(oid)['status'] == '草稿'
    assert models.get_outsourcing_order(out_id)['status'] == '已发料'
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='sales_order' AND entity_id=? AND action='start_production'",
        (oid,)).fetchone()[0] == 0
    conn.close()


def test_issue_does_not_advance_order_without_matching_product_line(
        app, make_part, make_supplier, make_user):
    uid = make_user('issuer4', 'pw123456', 'user')
    ordered_fg = make_part('FG-ORDERED', item_type='成品')
    other_fg = make_part('FG-OTHER', item_type='成品')
    leaf = make_part('R-OTHER')
    models.add_product_bom_line(other_fg, 'R-OTHER', qty=1)
    _stock(leaf, 2, 'LOTH')
    cid = models.create_customer('无匹配行客户')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': ordered_fg, 'qty': 2, 'unit_price': 5},
    ])
    models.confirm_sales_order(oid, user_id=1)
    sid = make_supplier('无匹配行加工厂')
    out_id, _ = models.create_outsourcing_order(
        sid, other_fg, 2, sales_order_id=oid, created_by=uid)
    models.issue_outsourcing_materials(out_id, None, user_id=uid)
    assert models.get_outsourcing_order(out_id)['status'] == '已发料'
    assert models.get_sales_order(oid)['status'] == '已确认'
    assert models.get_sales_order_lines(oid)[0]['status'] == '待齐套'
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='sales_order' AND entity_id=? AND action='start_production'",
        (oid,)).fetchone()[0] == 0
    conn.close()
