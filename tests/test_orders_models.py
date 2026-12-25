from datetime import date
import pytest
import models


def _product(make_part, pn='P-FG'):
    return make_part(pn, item_type='成品', unit='PCS')


def test_create_and_query_draft_order(app, make_part):
    pid = _product(make_part)
    cid = models.create_customer('客户A')
    oid, no = models.create_sales_order(cid, [
        {'product_part_id': pid, 'qty': 2, 'unit_price': 10.5},
        {'product_part_id': pid, 'qty': 1, 'unit_price': 3},
    ], customer_po_no='CP-001', due_date='2026-12-31', created_by=7)
    assert no.startswith('SO-') and no.endswith('-001')
    order = models.get_sales_order(oid)
    assert order['status'] == '草稿' and order['customer_name'] == '客户A'
    assert order['order_no'] == no and order['customer_po_no'] == 'CP-001'
    assert order['order_date'] == date.today().isoformat()
    lines = models.get_sales_order_lines(oid)
    assert [l['product_part_id'] for l in lines] == [pid, pid]
    assert [l['qty'] for l in lines] == [2.0, 1.0]
    assert [l['amount'] for l in lines] == [21.0, 3.0]
    assert {l['status'] for l in lines} == {'待齐套'}
    assert lines[0]['part_number'] == 'P-FG' and lines[0]['item_type'] == '成品'
    listed = models.get_sales_orders(search='CP-001')
    assert len(listed) == 1 and listed[0]['id'] == oid
    assert listed[0]['line_count'] == 2 and listed[0]['order_amount'] == 24.0
    assert models.get_sales_orders(status='已确认') == []
    assert models.get_sales_orders(customer_id=cid + 1) == []
    assert 'SO-' in no
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='sales_order' AND action='create'").fetchone()[0] == 1
    conn.close()


def test_order_validation_is_atomic(app, make_part):
    pid = _product(make_part)
    raw = make_part('RAW-1')
    cid = models.create_customer('客户A')
    with pytest.raises(ValueError, match='订单至少需要一行产品'):
        models.create_sales_order(cid, [])
    with pytest.raises(ValueError, match='客户不存在'):
        models.create_sales_order(9999, [{'product_part_id': pid, 'qty': 1}])
    for bad_qty in (0, -1, float('nan'), float('inf'), float('-inf'), 'abc', True, None):
        with pytest.raises(ValueError, match='第 1 行：数量必须大于0'):
            models.create_sales_order(cid, [{'product_part_id': pid, 'qty': bad_qty}])
    with pytest.raises(ValueError, match='第 1 行：产品不存在或不是成品/半成品'):
        models.create_sales_order(cid, [{'product_part_id': raw, 'qty': 1}])
    with pytest.raises(ValueError, match='第 1 行：产品不存在或不是成品/半成品'):
        models.create_sales_order(cid, [{'product_part_id': 9999, 'qty': 1}])
    for bad_price in ('abc', 'nan', 'inf', True):
        with pytest.raises(ValueError, match='第 1 行：单价格式错误'):
            models.create_sales_order(cid, [{'product_part_id': pid, 'qty': 1, 'unit_price': bad_price}])
    with pytest.raises(ValueError, match='第 1 行：单价不能为负数'):
        models.create_sales_order(cid, [{'product_part_id': pid, 'qty': 1, 'unit_price': -0.1}])
    assert models.get_sales_orders() == []
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM sales_order_line').fetchone()[0] == 0
    conn.close()


def test_created_by_and_audit_user_are_validated_as_signed_64bit(app, make_part):
    pid = _product(make_part)
    cid = models.create_customer('客户V')
    bad_users = (2 ** 63, -(2 ** 63) - 1, '9' * 100, 'abc', True)
    for bad in bad_users:
        with pytest.raises(ValueError, match='创建人ID无效'):
            models.create_sales_order(cid, [
                {'product_part_id': pid, 'qty': 1},
            ], created_by=bad)
    assert models.get_sales_orders() == []
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM sales_order_line').fetchone()[0] == 0
    conn.close()

    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': pid, 'qty': 1},
    ], created_by=None)
    assert models.get_sales_order(oid)['created_by'] is None
    for bad in bad_users:
        with pytest.raises(ValueError, match='用户ID无效'):
            models.update_sales_order(oid, cid, [
                {'product_part_id': pid, 'qty': 2},
            ], user_id=bad)
        with pytest.raises(ValueError, match='用户ID无效'):
            models.confirm_sales_order(oid, user_id=bad)
        with pytest.raises(ValueError, match='用户ID无效'):
            models.cancel_sales_order(oid, user_id=bad)
    assert models.get_sales_order(oid)['status'] == '草稿'
    assert models.get_sales_order_lines(oid)[0]['qty'] == 1.0
    # 正常 int 仍可用
    models.update_sales_order(oid, cid, [
        {'product_part_id': pid, 'qty': 2},
    ], user_id=1)
    assert models.get_sales_order_lines(oid)[0]['qty'] == 2.0
