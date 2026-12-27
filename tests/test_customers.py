import pytest
import models


def test_phase2_schema_tables_version_and_idempotent_upgrade(app):
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ('customer', 'sales_order', 'sales_order_line', 'demand', 'reservation'):
        assert table in tables
    assert 3 in {r[0] for r in conn.execute('SELECT version FROM schema_version')}
    # 模拟从 Phase 1 库升级：删除 Phase 5/4/2 表与 version 3/4/5，再跑 init_db
    for table in ('statement_line', 'statement', 'shipment_line', 'shipment',
                  'outsourcing_receipt', 'outsourcing_material', 'outsourcing_order',
                  'reservation', 'demand', 'sales_order_line', 'sales_order', 'customer'):
        conn.execute(f'DROP TABLE {table}')
    conn.execute('DELETE FROM schema_version WHERE version IN (3, 4, 5)')
    conn.commit()
    conn.close()
    models.init_db()
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ('customer', 'sales_order', 'sales_order_line', 'demand', 'reservation',
                  'outsourcing_order', 'outsourcing_material', 'outsourcing_receipt',
                  'shipment', 'shipment_line', 'statement', 'statement_line'):
        assert table in tables
    versions = {r[0] for r in conn.execute('SELECT version FROM schema_version')}
    assert 3 in versions and 4 in versions and 5 in versions
    conn.close()
    models.init_db()  # 幂等重复启动


def test_phase2_schema_foreign_keys_and_indexes(app):
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ('customer', 'sales_order', 'sales_order_line', 'demand', 'reservation'):
        assert table in tables

    def fks(table):
        return {
            (r['from'], r['table'], r['on_delete'])
            for r in conn.execute(f'PRAGMA foreign_key_list({table})')
        }

    assert ('customer_id', 'customer', 'NO ACTION') in fks('sales_order')
    assert ('order_id', 'sales_order', 'CASCADE') in fks('sales_order_line')
    assert ('product_part_id', 'part', 'NO ACTION') in fks('sales_order_line')
    assert ('order_id', 'sales_order', 'CASCADE') in fks('demand')
    assert ('order_line_id', 'sales_order_line', 'CASCADE') in fks('demand')
    assert ('part_id', 'part', 'NO ACTION') in fks('demand')
    assert ('demand_id', 'demand', 'CASCADE') in fks('reservation')
    assert all(r['from'] != 'lot_id' for r in conn.execute('PRAGMA foreign_key_list(reservation)'))

    indexes = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
    }
    for index in ('idx_so_customer', 'idx_sol_order', 'idx_demand_order',
                  'idx_demand_line', 'idx_demand_part', 'idx_resv_demand',
                  'idx_resv_lot'):
        assert index in indexes
    conn.close()


def test_phase2_tables_columns_and_defaults(app):
    conn = models.get_connection()
    expected = {
        'customer': {
            'id', 'name', 'contact_person', 'phone', 'email', 'address',
            'payment_terms', 'notes', 'is_active', 'created_at',
        },
        'sales_order': {
            'id', 'order_no', 'customer_id', 'customer_po_no', 'order_date',
            'due_date', 'status', 'notes', 'created_by', 'created_at', 'updated_at',
        },
        'sales_order_line': {
            'id', 'order_id', 'product_part_id', 'qty', 'unit_price', 'amount',
            'due_date', 'shipped_qty', 'status', 'notes',
        },
        'demand': {
            'id', 'order_id', 'order_line_id', 'part_id', 'qty', 'fulfilled_qty',
            'required_date', 'level', 'path', 'created_at',
        },
        'reservation': {
            'id', 'demand_id', 'lot_id', 'qty', 'status', 'created_at',
        },
    }
    for table, cols in expected.items():
        actual = {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
        assert cols == actual

    conn.execute("INSERT INTO customer (name) VALUES ('默认值客户')")
    customer = dict(conn.execute(
        'SELECT * FROM customer WHERE name = ?', ('默认值客户',)
    ).fetchone())
    assert customer['is_active'] == 1
    assert customer['payment_terms'] == ''
    conn.execute(
        'INSERT INTO sales_order (order_no, customer_id) VALUES (?, ?)',
        ('SO-20261225-001', customer['id']),
    )
    order = dict(conn.execute(
        'SELECT * FROM sales_order WHERE order_no = ?', ('SO-20261225-001',)
    ).fetchone())
    assert order['status'] == '草稿'
    conn.rollback()
    conn.close()


def test_customer_crud_search_and_validation(app):
    cid = models.create_customer('客户甲', contact_person='张三', phone='123')
    assert models.get_customer(cid)['name'] == '客户甲'
    assert models.get_customer(cid)['contact_person'] == '张三'
    with pytest.raises(ValueError, match='客户名称不能为空'):
        models.create_customer('   ')
    with pytest.raises(ValueError, match='客户名称已存在'):
        models.create_customer('客户甲')
    models.create_customer('客户乙')
    assert [c['name'] for c in models.get_customers(search='甲')] == ['客户甲']
    models.update_customer(cid, '客户甲改', contact_person='李四', phone='456',
                           email='a@b.com', address='上海', payment_terms='月结30天', notes='重点')
    updated = models.get_customer(cid)
    assert updated['name'] == '客户甲改' and updated['phone'] == '456'
    assert updated['payment_terms'] == '月结30天'
    with pytest.raises(ValueError, match='客户不存在'):
        models.update_customer(9999, 'X')
    with pytest.raises(ValueError, match='客户名称已存在'):
        models.update_customer(cid, '客户乙')


def test_customer_search_fields_active_only_and_ordering(app):
    first = models.create_customer(
        '甲一', contact_person='联系人A', phone='138', email='a@x.com')
    second = models.create_customer(
        '乙二', contact_person='联系人B', phone='139', email='b@y.com')
    conn = models.get_connection()
    conn.execute('UPDATE customer SET is_active = 0 WHERE id = ?', (first,))
    conn.commit()
    conn.close()

    assert [c['id'] for c in models.get_customers()] == [second, first]
    assert [c['id'] for c in models.get_customers(active_only=True)] == [second]
    assert [c['id'] for c in models.get_customers(search='联系人A')] == [first]
    assert [c['id'] for c in models.get_customers(search='139')] == [second]
    assert [c['id'] for c in models.get_customers(search='a@x.com')] == [first]
    assert models.get_customers(search='不存在') == []


def test_customer_id_out_of_sqlite_range_is_safe(app):
    cid = models.create_customer('客户范围')
    too_big = 2 ** 63
    too_small = -(2 ** 63) - 1
    assert models.get_customer(too_big) is None
    assert models.get_customer(too_small) is None
    with pytest.raises(ValueError, match='客户不存在'):
        models.update_customer(too_big, 'X')
    with pytest.raises(ValueError, match='客户不存在'):
        models.update_customer(too_small, 'X')
    assert models.get_customer(cid)['name'] == '客户范围'


def test_customer_duplicate_name_caught_on_whitespace_variant(app):
    models.create_customer('客户甲')
    with pytest.raises(ValueError, match='客户名称已存在'):
        models.create_customer('  客户甲  ')
