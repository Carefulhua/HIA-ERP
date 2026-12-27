import re
import pytest
import models
from models import transaction


def test_phase6_1_planning_outsourcing_production_end_to_end(
        app, client, make_part, make_supplier, make_user, login):
    uid = make_user('p61user', 'pw123456', 'user')
    assert login('p61user', 'pw123456').status_code == 302
    fg = make_part('FG-P61', item_type='成品')
    leaf = make_part('R-P61')
    models.add_product_bom_line(fg, 'R-P61', qty=2)
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=10,
                        move_type='期初', lot_no='P61-LOT')
    cid = models.create_customer('验收客户P61')
    oid, order_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 10},
    ])
    models.confirm_sales_order(oid, user_id=uid)
    line_id = models.get_sales_order_lines(oid)[0]['id']
    assert models.get_order_demands(oid)[0]['reserved_qty'] == pytest.approx(10.0)

    planning = client.get('/planning').get_data(as_text=True)
    assert '生成委外加工单' in planning and '/planning/outsourcing-draft' in planning
    resp = client.post('/planning/outsourcing-draft',
                       data={'order_line_id': str(line_id)})
    assert resp.status_code == 200
    form_html = resp.get_data(as_text=True)
    assert '委外单草稿' in form_html and 'FG-P61' in form_html and '验收客户P61' in form_html
    assert re.search(rf'value="{oid}"[^>]*selected', form_html, re.S)
    assert re.search(r'name="qty"[^>]*value="5"', form_html, re.S)

    sid = make_supplier('加工厂P61')
    resp = client.post('/outsourcing/new', data={
        'supplier_id': str(sid), 'product_part_id': str(fg), 'qty': '5',
        'sales_order_id': str(oid), 'due_date': '2027-01-31', 'notes': '计划联动验收',
    })
    assert resp.status_code == 302
    out_id = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    out = models.get_outsourcing_order(out_id)
    assert out['sales_order_id'] == oid and out['status'] == '待发料'
    assert models.get_sales_order(oid)['status'] == '已确认'

    detail = client.get(f'/orders/{oid}').get_data(as_text=True)
    assert '委外单' in detail and out['out_no'] in detail and '暂无委外单' not in detail
    detail_link = f'/outsourcing/{out_id}'
    assert detail_link in detail

    mate = models.get_outsourcing_materials(out_id)[0]
    resp = client.post(f'/outsourcing/{out_id}/issue', data={
        f'issue_qty_{mate["id"]}': '10',
    })
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '已发料'
    assert models.get_sales_order(oid)['status'] == '生产中'
    assert models.get_sales_order_lines(oid)[0]['status'] == '生产中'
    demand = models.get_order_demands(oid)[0]
    assert demand['fulfilled_qty'] == pytest.approx(10.0)
    assert demand['reserved_qty'] == pytest.approx(0.0)
    assert demand['open_qty'] == pytest.approx(0.0)
    detail_after = client.get(f'/orders/{oid}').get_data(as_text=True)
    assert '生产中' in detail_after and out['out_no'] in detail_after
    planning_after = client.get('/planning').get_data(as_text=True)
    assert order_no not in planning_after

    resp = client.post(f'/outsourcing/{out_id}/receive', data={'qty': '5', 'notes': '完工'})
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '已完工'
    assert models.get_material(fg)['stock_qty'] == pytest.approx(5.0)
