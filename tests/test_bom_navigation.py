import models


def _login_admin(make_user, login):
    make_user('boss', 'pw123456', 'admin')
    assert login('boss', 'pw123456').status_code == 302


def _seed_project_bom(project_id, root_id, leaf_id):
    with models.transaction() as conn:
        conn.execute(
            "INSERT INTO bom_line (part_id, project_id, item_no, level, quantity, is_active) "
            "VALUES (?, ?, '1', '0', 1, 1)",
            (root_id, project_id),
        )
        conn.execute(
            "INSERT INTO bom_line (part_id, project_id, item_no, level, quantity, is_active) "
            "VALUES (?, ?, '2', '.1', 2, 1)",
            (leaf_id, project_id),
        )


def test_bom_hub_has_single_nav_entry_and_tabs(app, client, make_user, login):
    _login_admin(make_user, login)

    html = client.get('/projects').get_data(as_text=True)
    assert client.get('/projects').status_code == 200
    assert html.count('BOM 管理') == 1
    assert '项目 BOM' in html
    assert '产品 BOM' in html
    assert 'href="/products"' in html
    assert '产品与 BOM' not in html
    assert '所有项目' not in html

    html = client.get('/products').get_data(as_text=True)
    assert '项目 BOM' in html
    assert '产品 BOM' in html
    assert 'href="/projects"' in html
    assert '产品与 BOM' not in html


def test_non_admin_bom_hub_hides_product_tab(app, client, make_user, login):
    make_user('worker', 'pw123456', 'user')
    assert login('worker', 'pw123456').status_code == 302

    html = client.get('/projects').get_data(as_text=True)
    assert 'BOM 管理' in html
    assert '项目 BOM' in html
    assert '产品 BOM' not in html
    assert 'href="/products"' not in html
    assert client.get('/products').status_code == 403


def test_project_detail_links_to_root_product_bom(app, client, make_user, login, make_part):
    _login_admin(make_user, login)
    root_id = make_part('FG-NAV', item_type='成品')
    leaf_id = make_part('R-NAV')
    project_id = models.create_project('导航项目', '')
    _seed_project_bom(project_id, root_id, leaf_id)

    html = client.get(f'/project/{project_id}').get_data(as_text=True)
    assert '查看产品 BOM' in html
    assert f'/products/{root_id}' in html


def test_product_detail_links_back_to_source_project(app, client, make_user, login, make_part):
    _login_admin(make_user, login)
    project_id = models.create_project('来源项目', '')
    product_id = make_part('FG-SRC', item_type='成品')
    with models.transaction() as conn:
        conn.execute(
            "INSERT INTO product_bom (product_part_id, source_type, project_id) "
            "VALUES (?, 'project', ?)",
            (product_id, project_id),
        )

    html = client.get(f'/products/{product_id}').get_data(as_text=True)
    assert '查看来源项目' in html
    assert f'/project/{project_id}' in html

    custom_id = make_part('FG-CUSTOM', item_type='成品')
    make_part('R-CUSTOM')
    models.add_product_bom_line(custom_id, 'R-CUSTOM', qty=1, user_id=1)
    html = client.get(f'/products/{custom_id}').get_data(as_text=True)
    assert '查看来源项目' not in html
