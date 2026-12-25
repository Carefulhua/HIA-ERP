import pytest
import models


def _shortages_by_part(order_id):
    return {s['part_id']: s['gap_qty'] for s in models.get_shortages(order_id)}


def test_phase3_acceptance_shortage_to_po_receipt_and_kitting(
        app, client, make_part, make_supplier, make_user, login):
    make_user('boss', 'pw123456', 'admin')
    assert login('boss', 'pw123456').status_code == 302

    fg = make_part('FG-P3A', item_type='成品')
    r1 = make_part('R-P3-1', unit_price=2.0)
    r2 = make_part('R-P3-2', unit_price=3.0)
    models.add_product_bom_line(fg, 'R-P3-1', qty=2)
    models.add_product_bom_line(fg, 'R-P3-2', qty=1)
    s1 = make_supplier('优选供应商P3')
    s2 = make_supplier('手工供应商P3')
    models.add_avl(r1, s1, is_preferred=True)
    cid = models.create_customer('验收客户P3')
    oid, order_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 100},
    ], customer_po_no='P3-ACC', order_date='2026-12-01', due_date='2026-12-31')
    models.confirm_sales_order(oid, 1)
    assert _shortages_by_part(oid) == {r1: pytest.approx(10.0), r2: pytest.approx(5.0)}

    # 缺口预览
    resp = client.post('/planning/po-draft')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'R-P3-1' in html and 'R-P3-2' in html
    assert '优选供应商P3' in html and '未指定供应商' in html
    draft = models.get_shortage_po_draft()
    assert len(draft['groups']) == 2
    assignments = {}
    for g in draft['groups']:
        assignments[g['group_key']] = s1 if g['supplier_id'] == s1 else s2
    data = {
        'action': 'save',
        'group_key[]': [g['group_key'] for g in draft['groups']],
        'group_supplier[]': [str(assignments[g['group_key']]) for g in draft['groups']],
        f'unit_price_{r1}': '2.5',
        f'unit_price_{r2}': '1.5',
    }
    resp = client.post('/planning/po-draft', data=data, follow_redirects=True)
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert '已生成 2 张采购订单草稿' in page

    pos, total = models.get_pos(status='待审批')
    assert total == 2
    po_by_leaf = {}
    for po in pos:
        items = models.get_po_items(po['id'])
        leaf_id = items[0]['material_id']
        po_by_leaf[leaf_id] = po
        assert po['source_type'] == 'shortage'
        assert po['status'] == '待审批'
        assert order_no in po['source_ref']
    assert po_by_leaf[r1]['total_amount'] == pytest.approx(25.0)
    assert po_by_leaf[r2]['total_amount'] == pytest.approx(7.5)
    assert po_by_leaf[r1]['supplier_id'] == s1
    assert po_by_leaf[r2]['supplier_id'] == s2

    # 审批并部分收货：缺口减少
    po1 = po_by_leaf[r1]
    item1 = models.get_po_items(po1['id'])[0]
    assert client.post(f'/purchase-orders/{po1["id"]}/approve').status_code == 302
    assert client.post(f'/purchase-orders/{po1["id"]}/receive', data={
        f'item_qty_{item1["id"]}': '4',
    }).status_code == 302
    assert _shortages_by_part(oid)[r1] == pytest.approx(6.0)
    assert _shortages_by_part(oid)[r2] == pytest.approx(5.0)
    # 收满 R1，再收满 R2：缺口清零、订单齐套
    assert client.post(f'/purchase-orders/{po1["id"]}/receive', data={
        f'item_qty_{item1["id"]}': '6',
    }).status_code == 302
    po2 = po_by_leaf[r2]
    assert client.post(f'/purchase-orders/{po2["id"]}/approve').status_code == 302
    item2 = models.get_po_items(po2['id'])[0]
    assert client.post(f'/purchase-orders/{po2["id"]}/receive', data={
        f'item_qty_{item2["id"]}': '5',
    }).status_code == 302
    assert models.get_shortages(oid) == []
    view = models.get_sales_order_view(oid)
    assert view['kitting']['kitting_status'] == '已齐套'
    assert view['lines'][0]['kitting_status'] == '已齐套'
    assert models.get_po(po1['id'])['status'] == '已完成'
    assert models.get_po(po2['id'])['status'] == '已完成'
