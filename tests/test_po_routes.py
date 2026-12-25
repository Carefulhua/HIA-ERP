import io
import re
from pathlib import Path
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


def _upload_excel(client, rows):
    wb = Workbook()
    ws = wb.active
    ws.append(['供应商', '料号', '描述', '数量', '单价', '下单日期'])
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return client.post(
        '/purchase-orders/import',
        data={'file': (buf, 'po.xlsx')},
        content_type='multipart/form-data',
    )


def test_import_po_validates_quantities_and_prices_per_row(
        client, login, make_user, make_part, make_supplier):
    make_user()
    login()
    make_part('R-300')
    make_part('R-301')
    make_part('R-302')
    make_supplier('S1')
    r = _upload_excel(client, [
        ['S1', 'R-300', 'fractional', 2.5, 4, '2026-12-25'],
        ['S1', 'R-301', 'bad qty abc', 'abc', 1, '2026-12-25'],
        ['S1', 'R-301', 'negative qty', -5, 1, '2026-12-25'],
        ['S1', 'R-301', 'nan qty', 'nan', 1, '2026-12-25'],
        ['S1', 'R-301', 'negative price', 1, -2, '2026-12-25'],
        ['S1', 'R-301', 'inf price', 1, 'inf', '2026-12-25'],
        ['S1', 'R-302', 'blanks', None, None, '2026-12-25'],
        ['S1', 'R-302', 'bad price abc', 2, 'abc', '2026-12-25'],
    ])
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    for prefix in ('第3行 数量无效', '第4行 数量无效', '第5行 数量无效'):
        assert prefix in html
    for prefix in ('第6行 单价无效', '第7行 单价无效', '第9行 单价无效'):
        assert prefix in html
    pos, total = models.get_pos()
    assert total == 1
    items = models.get_po_items(pos[0]['id'])
    by_number = {item['part_number']: item for item in items}
    assert len(items) == 2
    assert by_number['R-300']['quantity'] == 2.5
    assert by_number['R-300']['total_price'] == 10.0
    assert by_number['R-302']['quantity'] == 1
    assert by_number['R-302']['unit_price'] == 0.0


def test_create_po_route_duplicate_part_number_guidance(
        client, login, make_user, make_part, make_supplier):
    make_user()
    login()
    make_part('DUP-1')
    make_part('DUP-1', internal_pn='5001000301')
    sid = make_supplier('S1')
    data = {
        'supplier_id': sid, 'part_number[]': ['DUP-1'], 'description[]': [''],
        'quantity[]': ['1'], 'unit_price[]': ['1']}
    r = client.post('/purchase-orders/create', data=data, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert '多个物料主档，请改用内部料号' in html
    assert models.get_pos()[1] == 0
    r = client.post('/purchase-orders/create', data={
        **data, 'part_number[]': ['5001000301']})
    assert r.status_code == 302
    pos, total = models.get_pos()
    assert total == 1
    item = models.get_po_items(pos[0]['id'])[0]
    assert item['internal_pn'] == '5001000301'


def test_import_po_distinguishes_duplicate_name_from_no_match(
        client, login, make_user, make_part, make_supplier):
    make_user()
    login()
    make_part('DUP-2')
    make_part('DUP-2')
    make_part('R-303')
    make_supplier('S1')
    r = _upload_excel(client, [
        ['S1', 'DUP-2', 'duplicate', 1, 1, '2026-12-25'],
        ['S1', 'NOPE', 'missing', 1, 1, '2026-12-25'],
        ['S1', 'R-303', 'valid', 1, 1, '2026-12-25'],
    ])
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert '第2行 料号 DUP-2 匹配到多个物料主档，请改用内部料号' in html
    assert '第3行 料号 NOPE 未匹配到物料主档' in html
    pos, total = models.get_pos()
    assert total == 1
    items = models.get_po_items(pos[0]['id'])
    assert len(items) == 1 and items[0]['part_number'] == 'R-303'


def test_create_po_route_rejects_invalid_supplier_and_project_ids(
        client, login, make_user, make_part, make_supplier):
    make_user()
    login()
    make_part('R-304')
    sid = make_supplier('S1')
    pid = models.create_project('P1')
    item = {
        'part_number[]': ['R-304'], 'description[]': [''],
        'quantity[]': ['1'], 'unit_price[]': ['1']}

    invalid_cases = [
        (item, '请选择供应商'),
        ({**item, 'supplier_id': 'abc'}, '供应商ID无效'),
        ({**item, 'supplier_id': sid, 'project_id': 'abc'}, '项目ID无效'),
        ({**item, 'supplier_id': sid, 'project_id': '9999'}, '项目不存在'),
    ]
    for data, expected in invalid_cases:
        redirect = client.post('/purchase-orders/create', data=data)
        assert redirect.status_code == 302
        r = client.post('/purchase-orders/create', data=data, follow_redirects=True)
        assert r.status_code == 200
        assert expected in r.get_data(as_text=True)
        assert models.get_pos()[1] == 0

    r = client.post('/purchase-orders/create', data={
        **item, 'supplier_id': sid, 'project_id': pid})
    assert r.status_code == 302
    pos, total = models.get_pos()
    assert total == 1 and pos[0]['project_id'] == pid


def test_po_form_allows_fractional_quantity_and_uses_parse_float():
    html = Path('templates/po_form.html').read_text(encoding='utf-8')
    assert 'step="any"' in html
    assert "parseFloat(tr.querySelector('.qty').value)" in html
    assert "parseFloat(tr.querySelector('.price').value)" in html
    assert not re.search(r'parseInt\([^)]*qty', html)


def test_create_po_route_accepts_fractional_quantity(
        client, login, make_user, make_part, make_supplier):
    make_user()
    login()
    make_part('R-305')
    sid = make_supplier('S1')
    r = client.post('/purchase-orders/create', data={
        'supplier_id': sid, 'part_number[]': ['R-305'], 'description[]': [''],
        'quantity[]': ['2.5'], 'unit_price[]': ['4']})
    assert r.status_code == 302
    pos, total = models.get_pos()
    assert total == 1
    item = models.get_po_items(pos[0]['id'])[0]
    assert item['quantity'] == 2.5 and item['total_price'] == 10.0
