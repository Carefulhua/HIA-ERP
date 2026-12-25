import pytest
import models
from models import transaction


def _main_stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def test_phase2_acceptance_order_demand_shortage_and_recalc(app, client, make_part, make_supplier, make_user, login):
    make_user('tester', 'pass123', 'user')
    assert login('tester', 'pass123').status_code == 302
    fg = make_part('FG-ACC', item_type='成品')
    sub = make_part('SUB-ACC', item_type='半成品')
    leaf = make_part('R-ACC')
    models.add_product_bom_line(fg, 'SUB-ACC', qty=1)
    models.add_product_bom_line(sub, 'R-ACC', qty=2, loss_rate=0.1)  # 2.2/套
    _main_stock(leaf, 3, 'L0')
    # 客户经页面创建
    assert client.post('/customers/new', data={
        'name': '验收客户', 'contact_person': '', 'phone': '', 'email': '',
        'address': '', 'payment_terms': '', 'notes': '',
    }).status_code == 302
    cid = models.get_customers(search='验收客户')[0]['id']
    # 订单经页面创建：5 套 -> 需 R-ACC 11，库存仅 3
    resp = client.post('/orders/new', data={
        'customer_id': str(cid), 'customer_po_no': 'ACC-1',
        'order_date': '2026-12-01', 'due_date': '2026-12-31', 'notes': '',
        'product_part_id[]': [str(fg)], 'qty[]': ['5'], 'unit_price[]': ['100'],
        'line_due_date[]': ['2026-12-20'], 'line_notes[]': [''],
    })
    assert resp.status_code == 302
    oid = models.get_sales_orders(search='ACC-1')[0]['id']
    resp = client.post(f'/orders/{oid}/confirm', follow_redirects=True)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '已确认' in html and '部分齐套' in html and 'R-ACC' in html
    demands = models.get_order_demands(oid)
    assert sum(d['qty'] for d in demands) == pytest.approx(11.0)
    assert sum(d['reserved_qty'] for d in demands) == pytest.approx(3.0)
    assert sum(d['open_qty'] for d in demands) == pytest.approx(8.0)
    # 在途 PO 只作提示
    sid = make_supplier('验收供应商')
    po_id, _ = models.create_po(sid, None, [
        {'part_number': 'R-ACC', 'quantity': 10, 'unit_price': 1},
    ], expected_at='2026-12-15')
    models.approve_po(po_id, 1)
    planning = client.get('/planning').get_data(as_text=True)
    assert 'FG-ACC' in planning and '部分齐套' in planning and '10' in planning
    shortage = models.get_shortages(oid)[0]
    assert shortage['gap_qty'] == pytest.approx(8.0)
    assert shortage['in_transit_qty'] == pytest.approx(10.0)
    # 库存增加 8 经 /stock/adjust 自动补预留 -> 齐套
    wh = next(w for w in models.get_warehouses() if w['code'] == 'WH-MAIN')
    resp = client.post('/stock/adjust', data={
        'part_id': str(leaf), 'warehouse_id': str(wh['id']),
        'direction': 'in', 'qty': '8', 'notes': '采购到货',
    })
    assert resp.status_code == 302
    assert models.get_shortages(oid) == []
    detail = client.get(f'/orders/{oid}').get_data(as_text=True)
    assert '已齐套' in detail
    # 已确认改量：5 -> 2，重新展开（4.4，全部预留）
    resp = client.post(f'/orders/{oid}/edit', data={
        'customer_id': str(cid), 'customer_po_no': 'ACC-1',
        'order_date': '2026-12-01', 'due_date': '2026-12-31', 'notes': '',
        'product_part_id[]': [str(fg)], 'qty[]': ['2'], 'unit_price[]': ['100'],
        'line_due_date[]': ['2026-12-20'], 'line_notes[]': [''],
    }, follow_redirects=True)
    assert resp.status_code == 200 and '已齐套' in resp.get_data(as_text=True)
    demands2 = models.get_order_demands(oid)
    assert sum(d['qty'] for d in demands2) == pytest.approx(4.4)
    assert sum(d['reserved_qty'] for d in demands2) == pytest.approx(4.4)
    assert sum(d['open_qty'] for d in demands2) == pytest.approx(0.0)
    # 确认后 BOM 修改不影响既有需求
    make_part('R-NEW')
    models.add_product_bom_line(fg, 'R-NEW', qty=9)
    assert {d['part_number'] for d in models.get_order_demands(oid)} == {'R-ACC'}
    # 取消：释放预留、删除需求，计划页不再出现该订单
    resp = client.post(f'/orders/{oid}/cancel', follow_redirects=True)
    assert resp.status_code == 200 and '已取消' in resp.get_data(as_text=True)
    assert models.get_order_demands(oid) == []
    conn = models.get_connection()
    active = conn.execute('''
        SELECT COUNT(*) FROM reservation r JOIN demand d ON d.id = r.demand_id
        WHERE d.order_id = ? AND r.status = 'active'
    ''', (oid,)).fetchone()[0]
    conn.close()
    assert active == 0
    planning = client.get('/planning').get_data(as_text=True)
    assert 'ACC-1' not in planning
