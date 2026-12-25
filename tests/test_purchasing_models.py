import pytest
import models


def test_create_po_resolves_parts_and_numbers(app, make_part, make_supplier):
    p1 = make_part('R-001')
    p2 = make_part('R-002', internal_pn='5001000099')
    sid = make_supplier()
    po_id, num = models.create_po(sid, None, [
        {'part_number': 'R-001', 'quantity': 2, 'unit_price': 1.5},
        {'part_number': '5001000099', 'quantity': 3, 'unit_price': 2},
    ], created_by=1)
    assert num.startswith('PO-') and num.endswith('-001')
    po = models.get_po(po_id)
    assert po['status'] == '待审批' and po['total_amount'] == 9.0
    items = models.get_po_items(po_id)
    assert [i['material_id'] for i in items] == [p1, p2]
    _, num2 = models.create_po(sid, None, [{'part_number': 'R-001', 'quantity': 1}])
    assert num2.endswith('-002')
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='purchase_order' AND action='create'").fetchone()[0] == 2
    conn.close()


def test_create_po_is_atomic_on_unresolved_or_invalid_items(app, make_part, make_supplier):
    make_part('R-001')
    sid = make_supplier()
    with pytest.raises(ValueError, match='未匹配'):
        models.create_po(sid, None, [
            {'part_number': 'R-001', 'quantity': 2, 'unit_price': 1},
            {'part_number': 'NOPE', 'quantity': 1},
        ])
    with pytest.raises(ValueError):
        models.create_po(sid, None, [{'part_number': 'R-001', 'quantity': 0}])
    with pytest.raises(ValueError):
        models.create_po(sid, None, [])
    assert models.get_pos()[1] == 0
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM purchase_order_item').fetchone()[0] == 0
    conn.close()


def test_resolve_po_part(app, make_part):
    pid = make_part('R-010', internal_pn='5001000010')
    assert models.resolve_po_part('R-010')['id'] == pid
    assert models.resolve_po_part('5001000010')['id'] == pid
    assert models.resolve_po_part('NOPE') is None
    make_part('R-010')
    with pytest.raises(ValueError, match='多个物料主档，请改用内部料号'):
        models.resolve_po_part('R-010')


def test_approve_and_cancel_rules(app, make_part, make_supplier):
    make_part('R-001')
    sid = make_supplier()
    po_id, _ = models.create_po(sid, None, [{'part_number': 'R-001', 'quantity': 1}])
    models.approve_po(po_id, 2)
    po = models.get_po(po_id)
    assert po['status'] == '已下单' and po['approved_by'] == 2 and po['approved_at']
    with pytest.raises(ValueError):
        models.approve_po(po_id, 2)
    models.cancel_po(po_id, 2)
    assert models.get_po(po_id)['status'] == '已取消'
    po2, _ = models.create_po(sid, None, [{'part_number': 'R-001', 'quantity': 1}])
    conn = models.get_connection()
    conn.execute("UPDATE purchase_order SET status='已完成' WHERE id=?", (po2,))
    conn.commit()
    conn.close()
    with pytest.raises(ValueError):
        models.cancel_po(po2, 2)
    with pytest.raises(ValueError):
        models.approve_po(9999, 2)


def test_create_po_validates_supplier_and_row_details(app, make_part, make_supplier):
    pid = make_part('R-020', description='主档描述')
    sid = make_supplier()
    with pytest.raises(ValueError, match='供应商'):
        models.create_po(9999, None, [{'part_number': 'R-020', 'quantity': 1}])
    with pytest.raises(ValueError, match='第 1 行'):
        models.create_po(sid, None, [{'part_number': 'R-020', 'quantity': 1, 'unit_price': -1}])
    po_id, _ = models.create_po(sid, None, [
        {'material_id': pid, 'quantity': 2, 'unit_price': 3, 'description': ''},
        {'part_number': 'R-020', 'quantity': 1, 'unit_price': 0, 'description': '自定义描述'},
    ])
    po = models.get_po(po_id)
    assert po['total_amount'] == 6.0
    items = models.get_po_items(po_id)
    assert items[0]['part_number'] == 'R-020' and items[0]['description'] == '主档描述'
    assert items[0]['total_price'] == 6.0
    assert items[1]['description'] == '自定义描述'


def test_create_po_rejects_non_finite_numbers(app, make_part, make_supplier):
    make_part('R-030')
    sid = make_supplier()
    for item in (
        {'part_number': 'R-030', 'quantity': 'nan'},
        {'part_number': 'R-030', 'quantity': 1, 'unit_price': 'inf'},
        {'part_number': 'R-030', 'quantity': 1, 'unit_price': '-inf'},
        {'part_number': 'R-030', 'quantity': float('nan')},
    ):
        with pytest.raises(ValueError):
            models.create_po(sid, None, [item])
    assert models.get_pos()[1] == 0
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM purchase_order_item').fetchone()[0] == 0
    conn.close()
