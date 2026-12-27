import pytest
import models


def _bom(make_part):
    fg = make_part('FG-OS', item_type='成品')
    sub = make_part('SUB-OS', item_type='半成品')
    r1 = make_part('R-OS1')
    r2 = make_part('R-OS2')
    models.add_product_bom_line(fg, 'SUB-OS', qty=1)
    models.add_product_bom_line(fg, 'R-OS2', qty=0.5)
    models.add_product_bom_line(sub, 'R-OS1', qty=2, loss_rate=0.1)  # 2.2 / 套
    return fg, sub, r1, r2


def test_outsourcing_schema_v4_tables_indexes_and_upgrade(app):
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {'outsourcing_order', 'outsourcing_material', 'outsourcing_receipt'} <= tables
    assert {'idx_os_supplier', 'idx_os_product', 'idx_os_sales_order', 'idx_os_status',
            'idx_om_out', 'idx_om_part', 'idx_or_out'} <= indexes
    order_cols = {r[1] for r in conn.execute('PRAGMA table_info(outsourcing_order)')}
    assert {'id', 'out_no', 'supplier_id', 'product_part_id', 'qty', 'sales_order_id',
            'status', 'due_date', 'notes', 'created_by', 'issued_at', 'completed_at',
            'created_at', 'updated_at'} <= order_cols
    material_cols = {r[1] for r in conn.execute('PRAGMA table_info(outsourcing_material)')}
    assert {'id', 'out_id', 'part_id', 'unit_qty', 'required_qty', 'issued_qty', 'loss_qty'} <= material_cols
    receipt_cols = {r[1] for r in conn.execute('PRAGMA table_info(outsourcing_receipt)')}
    assert {'id', 'out_id', 'qty', 'lot_id', 'received_by', 'received_at', 'notes'} <= receipt_cols
    assert 4 in {r[0] for r in conn.execute('SELECT version FROM schema_version')}
    # 模拟旧库升级：删除 Phase 5/4 表与 version 4/5 后重复 init_db
    for table in ('statement_line', 'statement', 'shipment_line', 'shipment',
                  'outsourcing_receipt', 'outsourcing_material', 'outsourcing_order'):
        conn.execute(f'DROP TABLE {table}')
    conn.execute('DELETE FROM schema_version WHERE version IN (4, 5)')
    conn.commit()
    conn.close()
    models.init_db()
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'outsourcing_order', 'outsourcing_material', 'outsourcing_receipt'} <= tables
    assert {'shipment', 'shipment_line', 'statement', 'statement_line'} <= tables
    versions = {r[0] for r in conn.execute('SELECT version FROM schema_version')}
    assert 4 in versions and 5 in versions
    conn.close()
    models.init_db()  # 幂等


def test_create_outsourcing_order_expands_bom_and_queries(app, make_part, make_supplier):
    fg, sub, r1, r2 = _bom(make_part)
    sid = make_supplier('加工厂A')
    out_id, out_no = models.create_outsourcing_order(
        sid, fg, 5, due_date='2027-01-10', notes='首批', created_by=2)
    assert out_no.startswith('OS-') and out_no.endswith('-001')
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '待发料' and order['supplier_name'] == '加工厂A'
    assert order['product_part_number'] == 'FG-OS' and order['qty'] == 5.0
    assert order['received_qty'] == 0.0
    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert set(mats) == {r1, r2}
    assert mats[r1]['unit_qty'] == pytest.approx(2.2)
    assert mats[r1]['required_qty'] == pytest.approx(11.0)
    assert mats[r1]['remaining_qty'] == pytest.approx(11.0)
    assert mats[r2]['unit_qty'] == pytest.approx(0.5)
    assert mats[r2]['required_qty'] == pytest.approx(2.5)
    listed = models.get_outsourcing_orders(search=out_no)
    assert len(listed) == 1 and listed[0]['id'] == out_id
    assert listed[0]['supplier_name'] == '加工厂A'
    assert models.get_outsourcing_orders(status='待发料', supplier_id=sid)[0]['id'] == out_id
    assert models.get_outsourcing_orders(status='已发料') == []
    assert models.get_default_outsourcing_supplier(fg) == sid
    assert models.get_outsourcing_supplier_defaults()[fg] == sid
    _, out_no2 = models.create_outsourcing_order(sid, fg, 1, created_by=2)
    assert out_no2.endswith('-002')
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='outsourcing_order' AND action='create'"
    ).fetchone()[0] == 2
    conn.close()


def test_create_outsourcing_validations_are_atomic(app, make_part, make_supplier):
    fg, sub, r1, r2 = _bom(make_part)
    sid = make_supplier('加工厂A')
    raw = make_part('RAW-X')
    nobom = make_part('FG-NOBOM', item_type='成品')
    with pytest.raises(ValueError, match='供应商不存在'):
        models.create_outsourcing_order(9999, fg, 1)
    with pytest.raises(ValueError, match='产品不存在或不是成品/半成品'):
        models.create_outsourcing_order(sid, raw, 1)
    for bad in (0, -1, 'abc', float('nan'), float('inf'), True, None, ''):
        with pytest.raises(ValueError, match='数量必须是大于 0 的数字'):
            models.create_outsourcing_order(sid, fg, bad)
    with pytest.raises(ValueError, match='产品尚未维护 BOM'):
        models.create_outsourcing_order(sid, nobom, 1)
    with pytest.raises(ValueError, match='销售订单不存在'):
        models.create_outsourcing_order(sid, fg, 1, sales_order_id=9999)
    with pytest.raises(ValueError, match='供应商不存在'):
        models.create_outsourcing_order(2 ** 63, fg, 1)
    with pytest.raises(ValueError, match='产品不存在或不是成品/半成品'):
        models.create_outsourcing_order(sid, 2 ** 63, 1)
    assert models.get_outsourcing_orders() == []
    # 环引用
    c_fg = make_part('FG-CYC', item_type='成品')
    c_sub = make_part('SUB-CYC', item_type='半成品')
    models.add_product_bom_line(c_fg, 'SUB-CYC', qty=1)
    conn = models.get_connection()
    conn.execute('INSERT INTO product_bom_line (product_part_id, child_part_id, qty) VALUES (?, ?, 1)',
                 (c_sub, c_fg))
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match='BOM 存在循环引用'):
        models.create_outsourcing_order(sid, c_fg, 1)
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM outsourcing_order').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM outsourcing_material').fetchone()[0] == 0
    conn.close()
    # 失败不消耗单号
    _, out_no = models.create_outsourcing_order(sid, fg, 1)
    assert out_no.endswith('-001')


def test_cancel_outsourcing_basic(app, make_part, make_supplier):
    fg, sub, r1, r2 = _bom(make_part)
    sid = make_supplier('加工厂A')
    out_id, out_no = models.create_outsourcing_order(sid, fg, 5)
    models.cancel_outsourcing_order(out_id, user_id=2)
    assert models.get_outsourcing_order(out_id)['status'] == '已取消'
    with pytest.raises(ValueError, match='不可取消'):
        models.cancel_outsourcing_order(out_id, user_id=2)
    # 已发料但外协仓无余料可直接取消
    out2, _ = models.create_outsourcing_order(sid, fg, 5)
    conn = models.get_connection()
    conn.execute("UPDATE outsourcing_order SET status='已发料' WHERE id=?", (out2,))
    conn.commit()
    conn.close()
    models.cancel_outsourcing_order(out2, user_id=2)
    assert models.get_outsourcing_order(out2)['status'] == '已取消'
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='outsourcing_order' AND action='cancel'"
    ).fetchone()[0] == 2
    conn.close()
