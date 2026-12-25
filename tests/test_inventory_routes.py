import models


def _main_wh(app):
    conn = models.get_connection()
    wh_id = conn.execute("SELECT id FROM warehouse WHERE code='WH-MAIN'").fetchone()[0]
    conn.close()
    return wh_id


def test_adjust_in_out_and_error_flash(client, login, make_user, make_part, app):
    make_user()
    login()
    part_id = make_part()
    wh_id = _main_wh(app)
    r = client.post('/stock/adjust', data={
        'part_id': part_id, 'warehouse_id': wh_id, 'direction': 'in',
        'qty': '15', 'notes': '初盘'}, follow_redirects=True)
    assert r.status_code == 200 and '成功' in r.get_data(as_text=True)
    lot = models.get_lots(part_id=part_id)[0]
    assert lot['qty'] == 15 and lot['lot_no'] == '初盘'
    assert models.get_material(part_id)['stock_qty'] == 15

    client.post('/stock/adjust', data={
        'part_id': part_id, 'warehouse_id': wh_id, 'direction': 'out',
        'qty': '5', 'lot_id': str(lot['id'])}, follow_redirects=True)
    assert models.get_lots(part_id=part_id)[0]['qty'] == 10
    assert models.get_material(part_id)['stock_qty'] == 10

    r = client.post('/stock/adjust', data={
        'part_id': part_id, 'warehouse_id': wh_id, 'direction': 'out',
        'qty': '999'}, follow_redirects=True)
    assert '库存不足' in r.get_data(as_text=True)
    assert models.get_lots(part_id=part_id)[0]['qty'] == 10

    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='stock' AND action='adjust'").fetchone()[0] == 2
    conn.close()


def test_stock_and_material_inventory_pages(client, login, make_user, make_part, app):
    make_user()
    login()
    part_id = make_part()
    wh_id = _main_wh(app)
    client.post('/stock/adjust', data={
        'part_id': part_id, 'warehouse_id': wh_id, 'direction': 'in',
        'qty': '7', 'notes': '批次-X'})
    page = client.get('/stock')
    assert page.status_code == 200 and '批次-X' in page.get_data(as_text=True)
    page = client.get(f'/materials/{part_id}/inventory')
    html = page.get_data(as_text=True)
    assert page.status_code == 200 and '库存调整' in html
    resp = client.get('/inventory')
    assert resp.status_code == 302 and resp.headers['Location'].endswith('/stock')
