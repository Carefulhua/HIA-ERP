import pytest
import models


def _confirmed_gap(app, make_part):
    fg = make_part('FG-P3', item_type='成品')
    r_pref = make_part('R-PREF', unit_price=1.5)
    r_avl = make_part('R-AVL', unit_price=2.0)
    r_last = make_part('R-LAST', unit_price=3.0)
    r_none = make_part('R-NONE', unit_price=4.0)
    models.add_product_bom_line(fg, 'R-PREF', qty=2)
    models.add_product_bom_line(fg, 'R-AVL', qty=3)
    models.add_product_bom_line(fg, 'R-LAST', qty=4)
    models.add_product_bom_line(fg, 'R-NONE', qty=5)
    cid = models.create_customer('客户P3')
    o1, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 1}])
    o2, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 2}])
    models.confirm_sales_order(o1, 1)
    models.confirm_sales_order(o2, 1)
    return fg, r_pref, r_avl, r_last, r_none, o1, o2


def test_shortage_draft_supplier_precedence_and_grouping(app, make_part, make_supplier):
    fg, r_pref, r_avl, r_last, r_none, o1, o2 = _confirmed_gap(app, make_part)
    s_pref = make_supplier('供应商优选')
    s_plain = make_supplier('供应商普通')
    s_avl = make_supplier('供应商AVL')
    s_last = make_supplier('供应商历史')
    s_dead = make_supplier('供应商停用')
    s_cancel = make_supplier('供应商已取消')
    models.add_avl(r_pref, s_plain, status='合格')
    models.add_avl(r_pref, s_pref, is_preferred=True, status='合格')
    models.add_avl(r_avl, s_avl, status='合格')
    models.add_avl(r_last, s_dead, status='停用')
    # 历史 PO：旧的非取消单 + 更新的已取消单（取消单不能作为最近建议）
    models.create_po(s_last, None, [{'material_id': r_last, 'quantity': 1}])
    po_cancel, _ = models.create_po(s_cancel, None, [{'material_id': r_last, 'quantity': 1}])
    models.cancel_po(po_cancel, 1)
    draft = models.get_shortage_po_draft()
    groups = {g['group_key']: g for g in draft['groups']}
    assert groups[f'supplier:{s_pref}']['items'][0]['part_id'] == r_pref
    assert groups[f'supplier:{s_avl}']['items'][0]['part_id'] == r_avl
    assert groups[f'supplier:{s_last}']['items'][0]['part_id'] == r_last
    assert groups['unspecified']['items'][0]['part_id'] == r_none
    assert draft['groups'][-1]['group_key'] == 'unspecified'
    assert draft['groups'][-1]['supplier_id'] is None
    assert draft['groups'][-1]['supplier_name'] == '未指定供应商'
    chosen_suppliers = {g['supplier_id'] for g in draft['groups'] if g['supplier_id'] is not None}
    assert s_plain not in chosen_suppliers and s_dead not in chosen_suppliers and s_cancel not in chosen_suppliers


def test_shortage_draft_aggregates_orders_and_ignores_in_transit(app, make_part, make_supplier):
    fg, r_pref, r_avl, r_last, r_none, o1, o2 = _confirmed_gap(app, make_part)
    s_pref = make_supplier('供应商优选')
    models.add_avl(r_pref, s_pref, is_preferred=True)
    po_id, _ = models.create_po(s_pref, None, [
        {'material_id': r_pref, 'quantity': 99, 'unit_price': 1},
    ], expected_at='2026-12-01')
    models.approve_po(po_id, 1)
    draft = models.get_shortage_po_draft()
    group = next(g for g in draft['groups'] if g['group_key'] == f'supplier:{s_pref}')
    item = group['items'][0]
    assert item['quantity'] == pytest.approx(6.0)   # qty (1+2) * BOM 2
    assert item['unit_price'] == 1.5 and item['amount'] == pytest.approx(9.0)
    assert len(item['demands']) == 2
    assert [d['order_no'] for d in item['demands']] == sorted(d['order_no'] for d in item['demands'])
    assert models.get_sales_order(o1)['order_no'] in group['source_ref']
    assert models.get_sales_order(o2)['order_no'] in group['source_ref']
    # 在途 PO 99 不冲减缺口 6
    assert group['source_ref'] == ', '.join(sorted([models.get_sales_order(o1)['order_no'], models.get_sales_order(o2)['order_no']]))
    assert draft['part_count'] == 4
    assert draft['total_qty'] == pytest.approx(6.0 + 9.0 + 12.0 + 15.0)


def test_shortage_draft_empty_when_no_confirmed_gap(app, make_part):
    make_part('FG-NONE', item_type='成品')
    assert models.get_shortage_po_draft() == {'groups': [], 'part_count': 0, 'total_qty': 0.0}


def test_create_shortage_po_drafts_is_atomic_and_totals_correct(app, make_part, make_supplier):
    fg, r_pref, r_avl, r_last, r_none, o1, o2 = _confirmed_gap(app, make_part)
    s_pref = make_supplier('供应商优选')
    s_manual = make_supplier('供应商手工')
    models.add_avl(r_pref, s_pref, is_preferred=True)
    draft = models.get_shortage_po_draft()
    keys = [g['group_key'] for g in draft['groups']]
    assignments = {k: (s_manual if k == 'unspecified' else s_pref) for k in keys}
    prices = {r_pref: '2.5', r_none: '1.25'}  # 其余用主档默认价
    created = models.create_shortage_po_drafts(assignments, prices, user_id=1)
    assert len(created) == len(keys) == 2
    pos, total = models.get_pos(status='待审批')
    assert total == len(keys)
    by_supplier = {po['supplier_id']: po for po in pos}
    fn = models.get_sales_order(o1)['order_no']
    fn2 = models.get_sales_order(o2)['order_no']
    for po in pos:
        assert po['source_type'] == 'shortage'
        assert po['status'] == '待审批'
        assert fn in po['source_ref'] and fn2 in po['source_ref']
    po_pref = by_supplier[s_pref]
    items_pref = {i['material_id']: i for i in models.get_po_items(po_pref['id'])}
    assert set(items_pref) == {r_pref}
    assert items_pref[r_pref]['quantity'] == 6 and items_pref[r_pref]['unit_price'] == 2.5
    assert items_pref[r_pref]['total_price'] == pytest.approx(15.0)
    assert po_pref['total_amount'] == pytest.approx(15.0)
    po_manual = by_supplier[s_manual]
    items_manual = {i['material_id']: i for i in models.get_po_items(po_manual['id'])}
    assert set(items_manual) == {r_avl, r_last, r_none}
    assert items_manual[r_none]['quantity'] == 15 and items_manual[r_none]['unit_price'] == 1.25
    assert items_manual[r_avl]['quantity'] == 9 and items_manual[r_avl]['unit_price'] == 2.0
    assert items_manual[r_last]['quantity'] == 12 and items_manual[r_last]['unit_price'] == 3.0
    assert po_manual['total_amount'] == pytest.approx(18.75 + 18.0 + 36.0)
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='purchase_order' AND action='create'").fetchone()[0] == len(keys)
    conn.close()


def test_create_shortage_po_drafts_rejects_missing_supplier_and_bad_prices(app, make_part, make_supplier):
    fg, r_pref, r_avl, r_last, r_none, o1, o2 = _confirmed_gap(app, make_part)
    s_pref = make_supplier('供应商优选')
    s_manual = make_supplier('供应商手工')
    models.add_avl(r_pref, s_pref, is_preferred=True)
    draft = models.get_shortage_po_draft()
    keys = [g['group_key'] for g in draft['groups']]
    assignments = {k: (s_manual if k == 'unspecified' else s_pref) for k in keys}
    with pytest.raises(ValueError, match='未指定供应商'):
        models.create_shortage_po_drafts({k: v for k, v in assignments.items() if k != 'unspecified'}, user_id=1)
    assert models.get_pos()[1] == 0
    with pytest.raises(ValueError, match='单价格式错误'):
        models.create_shortage_po_drafts(assignments, {r_pref: 'abc'}, user_id=1)
    with pytest.raises(ValueError, match='单价不能为负数'):
        models.create_shortage_po_drafts(assignments, {r_pref: '-1'}, user_id=1)
    with pytest.raises(ValueError, match='单价格式错误'):
        models.create_shortage_po_drafts(assignments, {r_pref: 'nan'}, user_id=1)
    bad = dict(assignments)
    bad[keys[-1]] = 999999999
    with pytest.raises(ValueError, match='供应商不存在'):
        models.create_shortage_po_drafts(bad, user_id=1)
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM purchase_order').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM purchase_order_item').fetchone()[0] == 0
    conn.close()
