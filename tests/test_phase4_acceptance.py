import pytest
import models
from models import transaction


def _main_wh():
    return next(w for w in models.get_warehouses() if w['code'] == 'WH-MAIN')


def _sub_wh(supplier_id):
    return next(w for w in models.get_warehouses() if w['code'] == f'WH-SUB-{supplier_id}')


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def _lot_qty(part_id, warehouse_id):
    conn = models.get_connection()
    row = conn.execute(
        'SELECT COALESCE(SUM(qty), 0) FROM stock_lot WHERE part_id=? AND warehouse_id=?',
        (part_id, warehouse_id),
    ).fetchone()
    conn.close()
    return float(row[0])


def test_phase4_acceptance_outsourcing_end_to_end(app, client, make_part, make_supplier, make_user, login):
    user_id = make_user('worker', 'pw123456', 'user')
    assert login('worker', 'pw123456').status_code == 302

    fg = make_part('FG-ACC', item_type='成品')
    r1 = make_part('R-ACC1')
    r2 = make_part('R-ACC2')
    models.add_product_bom_line(fg, 'R-ACC1', qty=2, loss_rate=0.1)  # 2.2 / 套
    models.add_product_bom_line(fg, 'R-ACC2', qty=1)                  # 1.0 / 套
    sid = make_supplier('验收加工厂')
    _stock(r1, 12, 'A1')
    _stock(r2, 6, 'A2')

    # 可选来源销售订单（草稿）
    cid = models.create_customer('验收客户')
    so_id, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 5}])

    resp = client.post('/outsourcing/new', data={
        'supplier_id': str(sid), 'product_part_id': str(fg), 'qty': '5',
        'sales_order_id': str(so_id), 'due_date': '2027-02-01', 'notes': '验收委外',
    })
    assert resp.status_code == 302
    out_id = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    out_no = models.get_outsourcing_order(out_id)['out_no']
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '待发料' and order['created_by'] == user_id
    assert order['sales_order_no'] == models.get_sales_order(so_id)['order_no']

    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats[r1]['unit_qty'] == pytest.approx(2.2)
    assert mats[r1]['required_qty'] == pytest.approx(11.0)
    assert mats[r2]['unit_qty'] == pytest.approx(1.0)
    assert mats[r2]['required_qty'] == pytest.approx(5.0)

    m1, m2 = mats[r1]['id'], mats[r2]['id']
    resp = client.post(f'/outsourcing/{out_id}/issue', data={
        f'issue_qty_{m1}': '4', f'issue_qty_{m2}': '0',
    })
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '待发料'
    assert _lot_qty(r1, _main_wh()['id']) == pytest.approx(8.0)
    assert _lot_qty(r1, _sub_wh(sid)['id']) == pytest.approx(4.0)

    resp = client.post(f'/outsourcing/{out_id}/issue', data={
        f'issue_qty_{m1}': '7', f'issue_qty_{m2}': '5',
    })
    assert resp.status_code == 302
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '已发料' and order['issued_at']
    assert _lot_qty(r1, _main_wh()['id']) == pytest.approx(1.0)
    assert _lot_qty(r2, _main_wh()['id']) == pytest.approx(1.0)
    assert _lot_qty(r1, _sub_wh(sid)['id']) == pytest.approx(11.0)
    assert _lot_qty(r2, _sub_wh(sid)['id']) == pytest.approx(5.0)
    assert models.get_material(r1)['stock_qty'] == pytest.approx(1.0)
    assert models.get_material(r2)['stock_qty'] == pytest.approx(1.0)

    # 外协仓页面可见
    stock_html = client.get(f'/stock?warehouse_id={_sub_wh(sid)["id"]}').get_data(as_text=True)
    assert '外协仓-验收加工厂' in stock_html and 'R-ACC1' in stock_html

    resp = client.post(f'/outsourcing/{out_id}/receive', data={'qty': '2', 'notes': '首批完工'})
    assert resp.status_code == 302
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '部分完工' and order['received_qty'] == pytest.approx(2.0)
    mats_mid = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_mid[r1]['loss_qty'] == pytest.approx(6.6)
    assert mats_mid[r2]['loss_qty'] == pytest.approx(3.0)
    assert _lot_qty(r1, _sub_wh(sid)['id']) == pytest.approx(6.6)
    assert _lot_qty(r2, _sub_wh(sid)['id']) == pytest.approx(3.0)
    finished = models.get_lots(part_id=fg, warehouse_id=_main_wh()['id'])
    assert len(finished) == 1 and finished[0]['qty'] == pytest.approx(2.0)
    assert finished[0]['source_type'] == 'outsourcing' and finished[0]['source_id'] == out_id

    resp = client.post(f'/outsourcing/{out_id}/receive', data={'qty': '3', 'notes': ''})
    assert resp.status_code == 302
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '已完工' and order['completed_at']
    assert order['received_qty'] == pytest.approx(5.0)
    done_lots = models.get_lots(part_id=fg, warehouse_id=_main_wh()['id'])
    assert sum(l['qty'] for l in done_lots) == pytest.approx(5.0)
    assert {l['lot_no'] for l in done_lots} == {f'{out_no}-R01', f'{out_no}-R02'}
    assert models.get_material(fg)['stock_qty'] == pytest.approx(5.0)
    assert _lot_qty(r1, _sub_wh(sid)['id']) == pytest.approx(0.0)
    assert _lot_qty(r2, _sub_wh(sid)['id']) == pytest.approx(0.0)
    mats_end = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_end[r1]['loss_qty'] == pytest.approx(0.0, abs=1e-9)
    assert mats_end[r2]['loss_qty'] == pytest.approx(0.0, abs=1e-9)

    receipts = models.get_outsourcing_receipts(out_id)
    assert len(receipts) == 2 and {r['qty'] for r in receipts} == {2.0, 3.0}
    assert {r['lot_no'] for r in receipts} == {f'{out_no}-R01', f'{out_no}-R02'}
    moves = models.get_outsourcing_moves(out_id)
    assert {m['move_type'] for m in moves} == {'委外发料', '委外入库', '委外耗用'}
    assert len([m for m in moves if m['move_type'] == '委外发料']) == 6  # 首次 1 物料 + 第二次 2 物料，各主出/外入
    assert len([m for m in moves if m['move_type'] == '委外耗用']) == 5  # 2 物料 × 2 次收货 + 首次 R-ACC1 跨两批 1 条

    page = client.get(f'/outsourcing/{out_id}').get_data(as_text=True)
    assert out_no in page and '已完工' in page and '首批完工' in page
    list_html = client.get('/outsourcing?search=' + out_no).get_data(as_text=True)
    assert out_no in list_html and '已完工' in list_html

    conn = models.get_connection()
    actions = {r[0] for r in conn.execute(
        "SELECT action FROM audit_log WHERE entity_type='outsourcing_order' AND entity_id=?",
        (out_id,))}
    conn.close()
    assert {'create', 'issue', 'receive'} <= actions
