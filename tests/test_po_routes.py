import io
from openpyxl import Workbook
import models


def _po(make_part, make_supplier, part_number='R-200', qty=10):
    make_part(part_number)
    sid = make_supplier('S1')
    po_id, _ = models.create_po(sid, None, [{'part_number': part_number, 'quantity': qty, 'unit_price': 2}], created_by=1)
    item = models.get_po_items(po_id)[0]
    return po_id, item, sid


def test_approve_cancel_route_permissions(client, login, make_user, make_part, make_supplier):
    po_id, _, _ = _po(make_part, make_supplier)
    make_user('u1', 'pw123456', 'user')
    make_user('ap', 'pw123456', 'approver')
    login('u1', 'pw123456')
    assert client.post(f'/purchase-orders/{po_id}/approve').status_code == 403
    client.get('/logout')
    login('ap', 'pw123456')
    r = client.post(f'/purchase-orders/{po_id}/approve')
    assert r.status_code == 302 and models.get_po(po_id)['status'] == '已下单'
    assert client.post(f'/purchase-orders/{po_id}/cancel').status_code == 302
    assert models.get_po(po_id)['status'] == '已取消'


def test_receive_route_reads_item_qty_fields(client, login, make_user, make_part, make_supplier):
    po_id, item, _ = _po(make_part, make_supplier, 'R-201')
    models.approve_po(po_id, 1)
    make_user()
    login()
    r = client.post(f'/purchase-orders/{po_id}/receive', data={f'item_qty_{item["id"]}': '4'})
    assert r.status_code == 302
    assert models.get_po(po_id)['status'] == '部分到货'
    assert models.get_po_items(po_id)[0]['received_qty'] == 4
    assert models.get_material(item['material_id'])['stock_qty'] == 4


def test_create_po_route_resolves_part_number(client, login, make_user, make_part, make_supplier):
    make_user()
    login()
    make_part('R-202')
    sid = make_supplier('S1')
    r = client.post('/purchase-orders/create', data={
        'supplier_id': sid, 'part_number[]': ['R-202'], 'description[]': [''],
        'quantity[]': ['2'], 'unit_price[]': ['3']})
    assert r.status_code == 302
    pos, total = models.get_pos()
    assert total == 1 and pos[0]['status'] == '待审批'
    assert models.get_po_items(pos[0]['id'])[0]['material_id'] is not None
    r = client.post('/purchase-orders/create', data={
        'supplier_id': sid, 'part_number[]': ['NOPE'], 'description[]': [''],
        'quantity[]': ['1'], 'unit_price[]': ['1']}, follow_redirects=True)
    assert '未匹配' in r.get_data(as_text=True)
    assert models.get_pos()[1] == 1


def test_material_update_route_ignores_stock_qty(client, login, make_user, make_part):
    make_user('boss', 'pw123456', 'admin')
    login('boss', 'pw123456')
    part_id = make_part('R-203')
    r = client.post(f'/material/{part_id}/update',
                    data={'part_number': 'R-203', 'stock_qty': '999'}, follow_redirects=True)
    assert r.status_code == 200
    assert models.get_material(part_id)['stock_qty'] == 0


def test_import_po_matches_internal_pn_and_reports_bad_row(client, login, make_user, make_part, make_supplier):
    make_user()
    login()
    make_part('R-204', internal_pn='5001000204')
    make_supplier('S1')
    wb = Workbook()
    ws = wb.active
    ws.append(['供应商', '料号', '描述', '数量', '单价', '下单日期'])
    ws.append(['S1', '5001000204', 'ok', 2, 5, '2026-12-25'])
    ws.append(['S1', 'NOPE', 'bad', 1, 1, '2026-12-25'])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    r = client.post('/purchase-orders/import', data={'file': (buf, 'po.xlsx')},
                    content_type='multipart/form-data')
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and 'NOPE' in html and '第3行' in html
    pos, total = models.get_pos()
    assert total == 1
    items = models.get_po_items(pos[0]['id'])
    assert len(items) == 1 and items[0]['material_id'] is not None


def test_manual_po_status_route_removed(client, login, make_user, make_part, make_supplier):
    po_id, _, _ = _po(make_part, make_supplier, 'R-205')
    make_user()
    login()
    assert client.post(f'/purchase-orders/{po_id}/status', data={'status': '已完成'}).status_code == 404
