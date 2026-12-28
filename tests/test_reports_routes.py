import re

import models
from models import transaction


def _lot(part_id, qty=5, lot_no='RPT-LOT'):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        return models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                               move_type='库存调整', lot_no=lot_no, source_type='adjust')


def test_reports_and_trace_require_login(client):
    for path in ('/reports', '/reports/trace', '/reports/trace?lot_id=1'):
        resp = client.get(path)
        assert resp.status_code == 302 and '/login' in resp.headers['Location']


def test_reports_page_renders_sections_filters_and_trace_link(
        app, client, login, make_user, make_part):
    make_user('rptuser', 'pw123456', 'user')
    login('rptuser', 'pw123456')
    fg = make_part('FG-RPT-RT', item_type='成品')
    leaf = make_part('R-RPT-RT')
    models.add_product_bom_line(fg, 'R-RPT-RT', qty=2)
    cid = models.create_customer('报表路由客户')
    oid, order_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 2, 'unit_price': 5},
    ])
    models.confirm_sales_order(oid, 1)
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        old_lot = models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=1,
                                  move_type='库存调整', lot_no='OLD-RPT-RT',
                                  source_type='adjust')
        conn.execute("UPDATE stock_lot SET received_at = '2020-01-01 00:00:00' WHERE id = ?", (old_lot,))
        conn.execute("UPDATE stock_move SET created_at = '2020-01-01 00:00:00' WHERE lot_id = ?", (old_lot,))
        models.refresh_demand_reservations(conn)
    wh_id = models.get_warehouses()[0]['id']

    page = client.get(f'/reports?days=30&warehouse_id={wh_id}')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    for text in ('报表与追溯', '呆滞库存', '缺料汇总', '齐套报表', order_no,
                 'FG-RPT-RT', 'R-RPT-RT', 'OLD-RPT-RT', '部分齐套',
                 f'/reports/trace?lot_id={old_lot}'):
        assert text in html

    bad = client.get('/reports?days=abc&warehouse_id=abc')
    assert bad.status_code == 200
    assert '呆滞天数必须为 0~3650 的整数' in bad.get_data(as_text=True)


def test_trace_page_renders_lot_source_and_moves_and_404s(
        app, client, login, make_user, make_part):
    make_user('rptuser2', 'pw123456', 'user')
    login('rptuser2', 'pw123456')
    part_id = make_part('R-TRACE-RT')
    lot_id = _lot(part_id, qty=7, lot_no='TR-RT-LOT')

    empty = client.get('/reports/trace')
    assert empty.status_code == 200 and '批次追溯' in empty.get_data(as_text=True)
    page = client.get(f'/reports/trace?lot_id={lot_id}')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    for text in ('批次追溯', 'R-TRACE-RT', 'TR-RT-LOT', '库存调整', '库存流水'):
        assert text in html
    assert re.search(r'<strong>来源类型：</strong>\s*库存调整', html)
    for bad in ('abc', str(2 ** 63), '99999999', '9' * 100):
        assert client.get(f'/reports/trace?lot_id={bad}').status_code == 404


def test_stock_page_links_to_lot_trace(client, login, make_user, make_part):
    make_user('rptuser3', 'pw123456', 'user')
    login('rptuser3', 'pw123456')
    part_id = make_part('R-STOCK-LINK')
    lot_id = _lot(part_id, qty=2, lot_no='LINK-LOT')
    html = client.get('/stock').get_data(as_text=True)
    assert '追溯' in html and f'/reports/trace?lot_id={lot_id}' in html


def test_reports_rejects_unicode_and_huge_days_without_500(client, login, make_user):
    make_user('rptuser4', 'pw123456', 'user')
    login('rptuser4', 'pw123456')
    for bad in ('²', '9' * 5000):
        resp = client.get('/reports', query_string={'days': bad})
        assert resp.status_code == 200
        assert '呆滞天数必须为 0~3650 的整数' in resp.get_data(as_text=True)
