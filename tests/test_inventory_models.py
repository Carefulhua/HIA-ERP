import pytest
import models
from models import transaction


def test_stock_in_creates_lot_move_and_updates_main_cache(app, make_part):
    part_id = make_part()
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        lot_id = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=100,
                                 move_type='采购入库', lot_no='L1', source_type='purchase',
                                 source_id=1, ref_type='purchase_order', ref_id=1,
                                 operator_id=1)
    lot = models.get_lots(part_id=part_id)[0]
    assert lot['id'] == lot_id and lot['qty'] == 100 and lot['lot_no'] == 'L1'
    assert models.get_material(part_id)['stock_qty'] == 100
    moves, total = models.get_stock_moves(part_id=part_id)
    assert total == 1 and moves[0]['move_type'] == '采购入库'
    assert moves[0]['to_warehouse_id'] == wh and moves[0]['lot_id'] == lot_id


def test_stock_out_rejects_insufficient_and_updates_cache(app, make_part):
    part_id = make_part()
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        lot_id = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=100,
                                 move_type='期初', lot_no='L1')
        models.stock_out(conn, lot_id=lot_id, qty=40, move_type='库存调整')
    assert models.get_lots(part_id=part_id)[0]['qty'] == 60
    assert models.get_material(part_id)['stock_qty'] == 60
    with pytest.raises(ValueError, match='库存不足'):
        with transaction() as conn:
            models.stock_out(conn, lot_id=lot_id, qty=70, move_type='库存调整')
    assert models.get_lots(part_id=part_id)[0]['qty'] == 60
    assert models.get_material(part_id)['stock_qty'] == 60


def test_stock_move_fifo_uses_oldest_lots_and_explicit_order(app, make_part):
    part_id = make_part()
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        lot1 = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=30,
                               move_type='期初', lot_no='A')
        lot2 = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=50,
                               move_type='期初', lot_no='B')
        alloc = models.stock_move_fifo(conn, part_id=part_id, warehouse_id=wh, qty=40,
                                       move_type='库存调整')
        assert alloc == [(lot1, 30.0), (lot2, 10.0)]
        alloc2 = models.stock_move_fifo(conn, part_id=part_id, warehouse_id=wh, qty=5,
                                        move_type='库存调整', lot_ids=[lot2])
        assert alloc2 == [(lot2, 5.0)]
    exhausted = models.get_lots(part_id=part_id, include_zero=True)
    assert exhausted[0]['qty'] == 0
    assert exhausted[1]['qty'] == 35
    default_lots = models.get_lots(part_id=part_id)
    assert len(default_lots) == 1 and default_lots[0]['id'] == lot2
    assert default_lots[0]['qty'] == 35
    assert models.get_material(part_id)['stock_qty'] == 35


def test_initial_stock_migration_is_idempotent(app, make_part):
    part_id = make_part()
    conn = models.get_connection()
    conn.execute('UPDATE part SET stock_qty = 25 WHERE id = ?', (part_id,))
    conn.commit()
    conn.close()
    with transaction() as conn:
        models.migrate_initial_stock(conn)
        models.migrate_initial_stock(conn)
    lots = models.get_lots(part_id=part_id)
    assert len(lots) == 1 and lots[0]['qty'] == 25
    assert lots[0]['source_type'] == 'initial' and lots[0]['lot_no'] == '期初'
    moves, total = models.get_stock_moves(part_id=part_id)
    assert total == 1 and moves[0]['move_type'] == '期初'


def test_subcontract_warehouse_is_not_in_main_cache(app, make_part, make_supplier):
    part_id = make_part()
    supplier_id = make_supplier('加工厂 A')
    with transaction() as conn:
        wh1 = models.get_or_create_subcontract_warehouse(conn, supplier_id)
        wh2 = models.get_or_create_subcontract_warehouse(conn, supplier_id)
        assert wh1 == wh2
        models.stock_in(conn, part_id=part_id, warehouse_id=wh1, qty=12,
                        move_type='委外发料', lot_no='S1')
    wh = next(w for w in models.get_warehouses() if w['id'] == wh1)
    assert wh['type'] == 'subcontract' and wh['supplier_id'] == supplier_id
    assert models.get_material(part_id)['stock_qty'] == 0
    assert models.get_lots(part_id=part_id, warehouse_id=wh1)[0]['qty'] == 12


def test_inventory_primitives_reject_non_finite_quantities(app, make_part):
    part_id = make_part()
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        lot_id = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=10,
                                 move_type='期初', lot_no='L1')
    for bad_qty in (float('nan'), float('inf'), float('-inf')):
        with pytest.raises(ValueError, match='数量无效'):
            with transaction() as conn:
                models.stock_in(conn, part_id=part_id, warehouse_id=wh,
                                qty=bad_qty, move_type='库存调整')
        with pytest.raises(ValueError, match='数量无效'):
            with transaction() as conn:
                models.stock_out(conn, lot_id=lot_id, qty=bad_qty,
                                 move_type='库存调整')
        with pytest.raises(ValueError, match='数量无效'):
            with transaction() as conn:
                models.stock_move_fifo(conn, part_id=part_id, warehouse_id=wh,
                                       qty=bad_qty, move_type='库存调整')
    assert models.get_lots(part_id=part_id)[0]['qty'] == 10
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM stock_lot').fetchone()[0] == 1
    assert conn.execute('SELECT COUNT(*) FROM stock_move').fetchone()[0] == 1
    conn.close()


def test_stock_move_fifo_insufficient_still_reports_stock_shortage(app, make_part):
    part_id = make_part()
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=10,
                        move_type='期初', lot_no='L1')
    with pytest.raises(ValueError, match='库存不足'):
        with transaction() as conn:
            models.stock_move_fifo(conn, part_id=part_id, warehouse_id=wh, qty=11,
                                   move_type='库存调整')


def test_update_material_cannot_write_stock_qty(app, make_part):
    part_id = make_part()
    models.update_material(part_id, {'stock_qty': 999, 'moq': 5})
    material = models.get_material(part_id)
    assert material['stock_qty'] == 0 and material['moq'] == 5
