import pytest
import models
from models import transaction


def _wh_id(code):
    return next(w['id'] for w in models.get_warehouses() if w['code'] == code)


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def _setup_issued(make_part, make_supplier, tag='RCV', supplier_name='加工厂R'):
    fg = make_part(f'FG-{tag}', item_type='成品')
    r1 = make_part(f'R-{tag}1')
    r2 = make_part(f'R-{tag}2')
    models.add_product_bom_line(fg, f'R-{tag}1', qty=2, loss_rate=0.1)  # 2.2 / 套
    models.add_product_bom_line(fg, f'R-{tag}2', qty=1)                  # 1.0 / 套
    sid = make_supplier(supplier_name)
    _stock(r1, 11, f'{tag}-M1')
    _stock(r2, 5, f'{tag}-M2')
    out_id, out_no = models.create_outsourcing_order(sid, fg, 5, created_by=1)
    models.issue_outsourcing_materials(out_id, None, user_id=1)
    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    return out_id, out_no, fg, r1, r2, sid, mats


def _lot_qty(part_id, warehouse_id):
    conn = models.get_connection()
    row = conn.execute(
        'SELECT COALESCE(SUM(qty), 0) FROM stock_lot WHERE part_id=? AND warehouse_id=?',
        (part_id, warehouse_id),
    ).fetchone()
    conn.close()
    return float(row[0])


def test_receive_partial_and_final_consumes_external_and_tracks_loss(app, make_part, make_supplier):
    out_id, out_no, fg, r1, r2, sid, mats = _setup_issued(make_part, make_supplier)
    uid = models.create_user('rcv', 'pw123456', 'user')
    main_id = _wh_id('WH-MAIN')
    sub_id = _wh_id(f'WH-SUB-{sid}')

    res = models.receive_outsourcing_order(out_id, 2, user_id=uid, notes='首批')
    assert res['status'] == '部分完工' and res['received_qty'] == pytest.approx(2.0)
    assert res['receipt_id'] and res['lot_id']
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '部分完工'
    assert order['received_qty'] == pytest.approx(2.0)
    assert not order['completed_at']
    receipts = models.get_outsourcing_receipts(out_id)
    assert len(receipts) == 1 and receipts[0]['qty'] == pytest.approx(2.0)
    assert receipts[0]['lot_no'] == f'{out_no}-R01'
    assert receipts[0]['received_by_name'] == 'rcv'
    fg_lots = models.get_lots(part_id=fg, warehouse_id=main_id)
    assert len(fg_lots) == 1 and fg_lots[0]['qty'] == pytest.approx(2.0)
    assert fg_lots[0]['source_type'] == 'outsourcing' and fg_lots[0]['source_id'] == out_id
    assert fg_lots[0]['lot_no'] == f'{out_no}-R01'
    assert fg_lots[0]['supplier_id'] == sid
    assert models.get_material(fg)['stock_qty'] == pytest.approx(2.0)
    assert _lot_qty(r1, sub_id) == pytest.approx(6.6)
    assert _lot_qty(r2, sub_id) == pytest.approx(3.0)
    mats_mid = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_mid[r1]['loss_qty'] == pytest.approx(6.6)
    assert mats_mid[r2]['loss_qty'] == pytest.approx(3.0)
    assert mats_mid[r1]['issued_qty'] == pytest.approx(11.0)
    consume = [m for m in models.get_outsourcing_moves(out_id) if m['move_type'] == '委外耗用']
    assert {m['part_id'] for m in consume} == {r1, r2}
    assert all(m['from_warehouse_id'] == sub_id and m['ref_id'] == out_id for m in consume)
    assert any(m['qty'] == pytest.approx(4.4) for m in consume)
    assert any(m['qty'] == pytest.approx(2.0) for m in consume)

    res2 = models.receive_outsourcing_order(out_id, 3, user_id=uid)
    assert res2['status'] == '已完工' and res2['received_qty'] == pytest.approx(5.0)
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '已完工' and order['completed_at']
    assert order['received_qty'] == pytest.approx(5.0)
    fg_lots = models.get_lots(part_id=fg, warehouse_id=main_id)
    assert sum(l['qty'] for l in fg_lots) == pytest.approx(5.0)
    assert {l['lot_no'] for l in fg_lots} == {f'{out_no}-R01', f'{out_no}-R02'}
    assert models.get_material(fg)['stock_qty'] == pytest.approx(5.0)
    assert _lot_qty(r1, sub_id) == pytest.approx(0.0)
    assert _lot_qty(r2, sub_id) == pytest.approx(0.0)
    mats_end = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_end[r1]['loss_qty'] == pytest.approx(0.0, abs=1e-9)
    assert mats_end[r2]['loss_qty'] == pytest.approx(0.0, abs=1e-9)
    receipts = models.get_outsourcing_receipts(out_id)
    assert len(receipts) == 2 and {r['qty'] for r in receipts} == {2.0, 3.0}
    with pytest.raises(ValueError, match='不可收货'):
        models.receive_outsourcing_order(out_id, 1, user_id=uid)
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='outsourcing_order' AND action='receive'"
    ).fetchone()[0] == 2
    conn.close()


def test_receive_validation_and_shortage_rollback(app, make_part, make_supplier):
    # 待发料不可收货
    fg0 = make_part('FG-RCV0', item_type='成品')
    r0 = make_part('R-RCV0')
    models.add_product_bom_line(fg0, 'R-RCV0', qty=1)
    sid0 = make_supplier('加工厂R0')
    o0, _ = models.create_outsourcing_order(sid0, fg0, 2)
    with pytest.raises(ValueError, match='不可收货'):
        models.receive_outsourcing_order(o0, 1)
    assert models.get_outsourcing_receipts(o0) == []

    out_id, out_no, fg, r1, r2, sid, mats = _setup_issued(make_part, make_supplier)
    uid = models.create_user('rcv2', 'pw123456', 'user')
    main_id = _wh_id('WH-MAIN')
    sub_id = _wh_id(f'WH-SUB-{sid}')
    for bad in ('abc', 'nan', 'inf', True, None):
        with pytest.raises(ValueError, match='收货数量格式错误'):
            models.receive_outsourcing_order(out_id, bad, user_id=uid)
    for bad in (0, -1):
        with pytest.raises(ValueError, match='收货数量必须大于0'):
            models.receive_outsourcing_order(out_id, bad, user_id=uid)
    with pytest.raises(ValueError, match='超过委外订单数量'):
        models.receive_outsourcing_order(out_id, 6, user_id=uid)
    assert models.get_outsourcing_receipts(out_id) == []
    assert _lot_qty(r1, sub_id) == pytest.approx(11.0)

    # 第二个物料外协仓被清空：整个收货必须回滚，不消耗第一个物料
    with transaction() as conn:
        models.stock_move_fifo(conn, part_id=r2, warehouse_id=sub_id, qty=5,
                               move_type='库存调整', notes='测试短缺')
    assert _lot_qty(r2, sub_id) == pytest.approx(0.0)
    with pytest.raises(ValueError, match='外协仓物料 R-RCV2 不足'):
        models.receive_outsourcing_order(out_id, 2, user_id=uid)
    assert _lot_qty(r1, sub_id) == pytest.approx(11.0)
    assert models.get_lots(part_id=fg, warehouse_id=main_id) == []
    assert models.get_outsourcing_receipts(out_id) == []
    assert models.get_outsourcing_order(out_id)['status'] == '已发料'
    mats_after = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_after[r1]['loss_qty'] == pytest.approx(11.0)
    assert mats_after[r2]['loss_qty'] == pytest.approx(5.0)


def test_cancel_blocked_by_external_stock_until_cleared(app, make_part, make_supplier):
    out_id, out_no, fg, r1, r2, sid, mats = _setup_issued(make_part, make_supplier)
    sub_id = _wh_id(f'WH-SUB-{sid}')
    with pytest.raises(ValueError, match='外协仓仍有物料'):
        models.cancel_outsourcing_order(out_id, user_id=1)
    with transaction() as conn:
        models.stock_move_fifo(conn, part_id=r1, warehouse_id=sub_id, qty=11,
                               move_type='委外损耗核销', notes='核销')
        models.stock_move_fifo(conn, part_id=r2, warehouse_id=sub_id, qty=5,
                               move_type='委外损耗核销', notes='核销')
    models.cancel_outsourcing_order(out_id, user_id=1)
    assert models.get_outsourcing_order(out_id)['status'] == '已取消'

    # 部分完工状态不可取消
    out2, out_no2, fg2, r21, r22, sid2, _ = _setup_issued(
        make_part, make_supplier, tag='RCV2', supplier_name='加工厂R2')
    models.receive_outsourcing_order(out2, 2, user_id=1)
    assert models.get_outsourcing_order(out2)['status'] == '部分完工'
    with pytest.raises(ValueError, match='不可取消'):
        models.cancel_outsourcing_order(out2, user_id=1)
