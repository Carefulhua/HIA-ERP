import models


def test_dashboard_shows_operation_cards_and_shortage_top(
        client, login, make_user, make_part, make_supplier):
    make_user('dashuser', 'pw123456', 'user')
    login('dashuser', 'pw123456')
    fg = make_part('FG-DASH-OPS', item_type='成品')
    leaf = make_part('R-DASH-OPS')
    models.add_product_bom_line(fg, 'R-DASH-OPS', qty=2)
    supplier_id = make_supplier('看板供应商-OPS')
    cid = models.create_customer('看板客户-OPS')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 3, 'unit_price': 1},
    ])
    models.confirm_sales_order(oid, 1)
    models.create_po(supplier_id, None, [
        {'part_number': 'R-DASH-OPS', 'quantity': 2, 'unit_price': 1},
    ])
    models.create_outsourcing_order(supplier_id, fg, 1)

    page = client.get('/dashboard')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    for text in ('待审批采购单', '待齐套订单', '待发委外', '缺料 TOP', 'R-DASH-OPS',
                 '/purchase-orders?status=', '/planning', '/outsourcing?status=', '/reports'):
        assert text in html
    ops = models.get_operations_dashboard()
    assert ops['pending_po_count'] == 1 and ops['pending_outsourcing_count'] == 1
    assert ops['pending_kitting_order_count'] == 1 and ops['shortage_top'][0]['part_id'] == leaf


def test_dashboard_empty_shortage_message(client, login, make_user):
    make_user('dashuser2', 'pw123456', 'user')
    login('dashuser2', 'pw123456')
    html = client.get('/dashboard').get_data(as_text=True)
    assert '暂无缺料' in html
