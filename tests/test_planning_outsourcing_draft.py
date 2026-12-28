import re
import pytest
import models
from models import transaction


def _setup(make_part, make_supplier):
    fg = make_part('FG-PLAN', item_type='成品')
    leaf = make_part('R-PLAN')
    models.add_product_bom_line(fg, 'R-PLAN', qty=2)
    cid = models.create_customer('计划客户')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 10},
    ])
    models.confirm_sales_order(oid, user_id=1)
    line_id = models.get_sales_order_lines(oid)[0]['id']
    sid = make_supplier('加工厂草稿')
    return fg, leaf, cid, oid, line_id, sid


def _login(make_user, login):
    make_user('planner', 'pw123456', 'user')
    login('planner', 'pw123456')


def _option_selected(html, value):
    return re.search(rf'value="{value}"[^>]*selected', html, re.S) is not None


def test_planning_page_and_draft_form_prefill_and_default_supplier(
        app, client, make_part, make_supplier, make_user, login):
    _login(make_user, login)
    fg, leaf, cid, oid, line_id, sid = _setup(make_part, make_supplier)
    # 最近一张该产品委外单的加工厂作为默认预选
    models.create_outsourcing_order(sid, fg, 1, created_by=1)

    page = client.get('/planning').get_data(as_text=True)
    assert '生成委外加工单' in page and '/planning/outsourcing-draft' in page
    assert f'name="order_line_id" value="{line_id}"' in page
    assert 'csrf_token' in page

    candidate = models.get_outsourcing_draft_candidate(line_id)
    assert candidate['order_id'] == oid and candidate['product_part_id'] == fg
    assert candidate['qty'] == pytest.approx(5.0)
    assert candidate['order_no'] and candidate['product_part_number'] == 'FG-PLAN'

    resp = client.post('/planning/outsourcing-draft',
                       data={'order_line_id': str(line_id)})
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '委外单草稿' in html and 'FG-PLAN' in html and '计划客户' in html
    assert _option_selected(html, fg) and _option_selected(html, oid)
    assert _option_selected(html, sid)
    assert re.search(r'name="qty"[^>]*value="5"', html, re.S)


def test_outsourcing_draft_rejects_invalid_or_ineligible_lines(
        app, client, make_part, make_supplier, make_user, login):
    _login(make_user, login)
    for bad in ('', 'abc', str(2 ** 63), '9' * 100):
        resp = client.post('/planning/outsourcing-draft',
                           data={'order_line_id': bad}, follow_redirects=True)
        assert resp.status_code == 200
        assert '订单行不存在' in resp.get_data(as_text=True)

    # 草稿订单不可生成
    fg = make_part('FG-DRAFT-PLAN', item_type='成品')
    leaf = make_part('R-DRAFT-PLAN')
    models.add_product_bom_line(fg, 'R-DRAFT-PLAN', qty=1)
    cid = models.create_customer('草稿客户')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 2, 'unit_price': 10},
    ])
    line_id = models.get_sales_order_lines(oid)[0]['id']
    resp = client.post('/planning/outsourcing-draft',
                       data={'order_line_id': str(line_id)}, follow_redirects=True)
    assert resp.status_code == 200
    assert '不可生成委外加工单' in resp.get_data(as_text=True)

    # 部分发货订单按未发数量预填；全部发完报错
    fg2 = make_part('FG-PART-PLAN', item_type='成品')
    leaf2 = make_part('R-PART-PLAN')
    models.add_product_bom_line(fg2, 'R-PART-PLAN', qty=1)
    oid2, _ = models.create_sales_order(cid, [
        {'product_part_id': fg2, 'qty': 5, 'unit_price': 10},
    ])
    models.confirm_sales_order(oid2, user_id=1)
    line2 = models.get_sales_order_lines(oid2)[0]['id']
    with transaction() as conn:
        conn.execute("UPDATE sales_order SET status = '部分发货' WHERE id = ?", (oid2,))
        conn.execute('UPDATE sales_order_line SET shipped_qty = 2 WHERE id = ?', (line2,))
    cand = models.get_outsourcing_draft_candidate(line2)
    assert cand['qty'] == pytest.approx(3.0)
    resp = client.post('/planning/outsourcing-draft',
                       data={'order_line_id': str(line2)})
    assert resp.status_code == 200
    assert re.search(r'name="qty"[^>]*value="3"', resp.get_data(as_text=True), re.S)
    with transaction() as conn:
        conn.execute('UPDATE sales_order_line SET shipped_qty = 5 WHERE id = ?', (line2,))
    resp = client.post('/planning/outsourcing-draft',
                       data={'order_line_id': str(line2)}, follow_redirects=True)
    assert resp.status_code == 200
    assert '订单行已无待生产数量' in resp.get_data(as_text=True)


def test_outsourcing_draft_requires_login(client):
    resp = client.post('/planning/outsourcing-draft', data={'order_line_id': '1'})
    assert resp.status_code == 302 and '/login' in resp.headers['Location']


def test_outsourcing_new_query_prefill(
        app, client, make_part, make_supplier, make_user, login):
    _login(make_user, login)
    fg, leaf, cid, oid, line_id, sid = _setup(make_part, make_supplier)
    models.create_outsourcing_order(sid, fg, 1, created_by=1)
    html = client.get(f'/outsourcing/new?sales_order_id={oid}&qty=3.5').get_data(as_text=True)
    assert _option_selected(html, oid) and _option_selected(html, sid)
    assert re.search(r'name="qty"[^>]*value="3.5"', html, re.S)
    bad = client.get('/outsourcing/new?sales_order_id=abc&qty=abc')
    assert bad.status_code == 200 and 'value="abc"' not in bad.get_data(as_text=True)


def test_outsourcing_draft_preserves_quantity_precision(
        app, client, make_part, make_user, login):
    _login(make_user, login)
    fg = make_part('FG-PREC', item_type='成品')
    cid = models.create_customer('精度客户')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 12345.67, 'unit_price': 1},
    ])
    models.confirm_sales_order(oid, user_id=1)
    line_id = models.get_sales_order_lines(oid)[0]['id']
    resp = client.post('/planning/outsourcing-draft',
                       data={'order_line_id': str(line_id)})
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert re.search(r'name="qty"[^>]*value="12345\.67"', html, re.S)


def test_outsourcing_new_prefill_canonicalizes_quantity(
        app, client, make_part, make_supplier, make_user, login):
    _login(make_user, login)
    fg, leaf, cid, oid, line_id, sid = _setup(make_part, make_supplier)
    html = client.get(f'/outsourcing/new?sales_order_id={oid}&qty=1e3').get_data(as_text=True)
    assert re.search(r'name="qty"[^>]*value="1000"', html, re.S)
    assert 'value="1e3"' not in html
    html = client.get('/outsourcing/new?qty=%2B3').get_data(as_text=True)
    assert re.search(r'name="qty"[^>]*value="3"', html, re.S)
    assert 'value="+3"' not in html
    html = client.get('/outsourcing/new?qty=003.50').get_data(as_text=True)
    assert re.search(r'name="qty"[^>]*value="3\.5"', html, re.S)
