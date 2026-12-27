def ensure_columns(conn, table: str, columns: dict[str, str]) -> None:
    """Add any missing columns to an existing table using PRAGMA table_info."""
    existing = {row[1] for row in conn.execute(f'PRAGMA table_info({table})').fetchall()}
    for name, ddl in columns.items():
        if name not in existing:
            conn.execute(f'ALTER TABLE {table} ADD COLUMN {name} {ddl}')


def init_phase0_schema(conn) -> None:
    """Create phase-0 tables/columns and seed baseline rows. Idempotent inside caller transaction."""
    conn.execute('''
        CREATE TABLE IF NOT EXISTS warehouse (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            type TEXT NOT NULL DEFAULT 'main',
            supplier_id INTEGER,
            is_active INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (supplier_id) REFERENCES supplier(id)
        )
    ''')

    conn.execute('''
        CREATE TABLE IF NOT EXISTS stock_lot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            part_id INTEGER NOT NULL,
            warehouse_id INTEGER NOT NULL,
            lot_no TEXT DEFAULT '',
            qty REAL NOT NULL DEFAULT 0,
            supplier_id INTEGER,
            source_type TEXT DEFAULT '',
            source_id INTEGER,
            received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            notes TEXT DEFAULT '',
            FOREIGN KEY (part_id) REFERENCES part(id),
            FOREIGN KEY (warehouse_id) REFERENCES warehouse(id)
        )
    ''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_lot_part ON stock_lot(part_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_lot_wh ON stock_lot(warehouse_id)')
    ensure_columns(conn, 'stock_lot', {'notes': "TEXT DEFAULT ''"})

    conn.execute('''
        CREATE TABLE IF NOT EXISTS stock_move (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            part_id INTEGER NOT NULL,
            lot_id INTEGER,
            move_type TEXT NOT NULL,
            qty REAL NOT NULL,
            from_warehouse_id INTEGER,
            to_warehouse_id INTEGER,
            ref_type TEXT DEFAULT '',
            ref_id INTEGER,
            operator_id INTEGER,
            notes TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (part_id) REFERENCES part(id)
        )
    ''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_move_part ON stock_move(part_id)')

    conn.execute('''
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            entity_type TEXT NOT NULL,
            entity_id INTEGER,
            action TEXT NOT NULL,
            detail_json TEXT DEFAULT '{}',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    conn.execute('''
        CREATE TABLE IF NOT EXISTS sequence (
            name TEXT PRIMARY KEY,
            value INTEGER NOT NULL DEFAULT 0
        )
    ''')

    conn.execute('''
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    ensure_columns(conn, 'purchase_order', {
        'approved_by': 'INTEGER',
        'approved_at': 'TIMESTAMP',
        'source_type': "TEXT DEFAULT ''",
        'source_ref': "TEXT DEFAULT ''",
        'created_by': 'INTEGER',
    })

    conn.execute(
        "INSERT OR IGNORE INTO warehouse (code, name, type) VALUES ('WH-MAIN', '主仓', 'main')"
    )
    conn.execute('INSERT OR IGNORE INTO schema_version (version) VALUES (1)')

    from .inventory import migrate_initial_stock
    migrate_initial_stock(conn)


def init_phase1_schema(conn) -> None:
    """Create phase-1 tables/columns, migrate AICM item types, record version 2. Idempotent inside caller transaction."""
    ensure_columns(conn, 'part', {'item_type': "TEXT NOT NULL DEFAULT '原材料'"})

    conn.execute('''
        CREATE TABLE IF NOT EXISTS product_bom (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_part_id INTEGER NOT NULL UNIQUE,
            source_type TEXT NOT NULL,
            project_id INTEGER,
            notes TEXT DEFAULT '',
            updated_by INTEGER,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (product_part_id) REFERENCES part(id),
            FOREIGN KEY (project_id) REFERENCES project(id)
        )
    ''')

    conn.execute('''
        CREATE TABLE IF NOT EXISTS product_bom_line (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_part_id INTEGER NOT NULL,
            child_part_id INTEGER NOT NULL,
            qty REAL NOT NULL DEFAULT 1,
            loss_rate REAL NOT NULL DEFAULT 0,
            notes TEXT DEFAULT '',
            sort_order INTEGER DEFAULT 0,
            source_bom_line_id INTEGER,
            FOREIGN KEY (product_part_id) REFERENCES part(id),
            FOREIGN KEY (child_part_id) REFERENCES part(id)
        )
    ''')
    conn.execute(
        'CREATE UNIQUE INDEX IF NOT EXISTS uq_pbom_line '
        'ON product_bom_line(product_part_id, child_part_id)'
    )

    aicm = conn.execute("SELECT id FROM project WHERE name = 'AICM'").fetchone()
    if aicm:
        project_id = aicm[0]
        conn.execute('''
            UPDATE part SET item_type = '成品'
            WHERE id IN (
                SELECT part_id FROM bom_line
                WHERE project_id = ? AND is_active = 1 AND level = '0'
            )
        ''', (project_id,))
        conn.execute('''
            UPDATE part SET item_type = '半成品'
            WHERE id IN (
                SELECT part_id FROM bom_line
                WHERE project_id = ? AND is_active = 1 AND level = '..2'
            )
        ''', (project_id,))

    conn.execute('INSERT OR IGNORE INTO schema_version (version) VALUES (2)')


def init_phase2_schema(conn) -> None:
    """Create phase-2 sales/demand tables and indexes, record version 3. Idempotent inside caller transaction."""
    conn.execute('''
        CREATE TABLE IF NOT EXISTS customer (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            contact_person TEXT DEFAULT '',
            phone TEXT DEFAULT '',
            email TEXT DEFAULT '',
            address TEXT DEFAULT '',
            payment_terms TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            is_active INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    conn.execute('''
        CREATE TABLE IF NOT EXISTS sales_order (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_no TEXT NOT NULL UNIQUE,
            customer_id INTEGER NOT NULL,
            customer_po_no TEXT DEFAULT '',
            order_date TEXT DEFAULT '',
            due_date TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT '草稿',
            notes TEXT DEFAULT '',
            created_by INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (customer_id) REFERENCES customer(id)
        )
    ''')

    conn.execute('''
        CREATE TABLE IF NOT EXISTS sales_order_line (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            product_part_id INTEGER NOT NULL,
            qty REAL NOT NULL,
            unit_price REAL DEFAULT 0,
            amount REAL DEFAULT 0,
            due_date TEXT DEFAULT '',
            shipped_qty REAL DEFAULT 0,
            status TEXT NOT NULL DEFAULT '待齐套',
            notes TEXT DEFAULT '',
            FOREIGN KEY (order_id) REFERENCES sales_order(id) ON DELETE CASCADE,
            FOREIGN KEY (product_part_id) REFERENCES part(id)
        )
    ''')

    conn.execute('''
        CREATE TABLE IF NOT EXISTS demand (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            order_line_id INTEGER NOT NULL,
            part_id INTEGER NOT NULL,
            qty REAL NOT NULL,
            fulfilled_qty REAL NOT NULL DEFAULT 0,
            required_date TEXT DEFAULT '',
            level INTEGER DEFAULT 0,
            path TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (order_id) REFERENCES sales_order(id) ON DELETE CASCADE,
            FOREIGN KEY (order_line_id) REFERENCES sales_order_line(id) ON DELETE CASCADE,
            FOREIGN KEY (part_id) REFERENCES part(id)
        )
    ''')

    conn.execute('''
        CREATE TABLE IF NOT EXISTS reservation (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            demand_id INTEGER NOT NULL,
            lot_id INTEGER,
            qty REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (demand_id) REFERENCES demand(id) ON DELETE CASCADE
        )
    ''')

    conn.execute('CREATE INDEX IF NOT EXISTS idx_so_customer ON sales_order(customer_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_sol_order ON sales_order_line(order_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_demand_order ON demand(order_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_demand_line ON demand(order_line_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_demand_part ON demand(part_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_resv_demand ON reservation(demand_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_resv_lot ON reservation(lot_id)')

    conn.execute('INSERT OR IGNORE INTO schema_version (version) VALUES (3)')


def init_phase4_schema(conn) -> None:
    """Create phase-4 outsourcing tables and indexes, record version 4. Idempotent."""
    conn.execute('''
        CREATE TABLE IF NOT EXISTS outsourcing_order (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            out_no TEXT NOT NULL UNIQUE,
            supplier_id INTEGER NOT NULL,
            product_part_id INTEGER NOT NULL,
            qty REAL NOT NULL,
            sales_order_id INTEGER,
            status TEXT NOT NULL DEFAULT '待发料',
            due_date TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            created_by INTEGER,
            issued_at TIMESTAMP,
            completed_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (supplier_id) REFERENCES supplier(id),
            FOREIGN KEY (product_part_id) REFERENCES part(id),
            FOREIGN KEY (sales_order_id) REFERENCES sales_order(id)
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS outsourcing_material (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            out_id INTEGER NOT NULL,
            part_id INTEGER NOT NULL,
            unit_qty REAL NOT NULL DEFAULT 0,
            required_qty REAL NOT NULL DEFAULT 0,
            issued_qty REAL NOT NULL DEFAULT 0,
            loss_qty REAL NOT NULL DEFAULT 0,
            FOREIGN KEY (out_id) REFERENCES outsourcing_order(id) ON DELETE CASCADE,
            FOREIGN KEY (part_id) REFERENCES part(id)
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS outsourcing_receipt (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            out_id INTEGER NOT NULL,
            qty REAL NOT NULL,
            lot_id INTEGER,
            received_by INTEGER,
            received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            notes TEXT DEFAULT '',
            FOREIGN KEY (out_id) REFERENCES outsourcing_order(id) ON DELETE CASCADE
        )
    ''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_os_supplier ON outsourcing_order(supplier_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_os_product ON outsourcing_order(product_part_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_os_sales_order ON outsourcing_order(sales_order_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_os_status ON outsourcing_order(status)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_om_out ON outsourcing_material(out_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_om_part ON outsourcing_material(part_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_or_out ON outsourcing_receipt(out_id)')
    conn.execute('INSERT OR IGNORE INTO schema_version (version) VALUES (4)')


def init_phase5_schema(conn) -> None:
    """Create phase-5 shipment/statement tables and indexes, record version 5. Idempotent."""
    conn.execute('''
        CREATE TABLE IF NOT EXISTS shipment (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shipment_no TEXT NOT NULL UNIQUE,
            sales_order_id INTEGER NOT NULL,
            customer_id INTEGER NOT NULL,
            ship_date TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT '待发货',
            notes TEXT DEFAULT '',
            created_by INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (sales_order_id) REFERENCES sales_order(id),
            FOREIGN KEY (customer_id) REFERENCES customer(id)
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS shipment_line (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shipment_id INTEGER NOT NULL,
            order_line_id INTEGER NOT NULL,
            qty REAL NOT NULL,
            lot_id INTEGER NOT NULL,
            FOREIGN KEY (shipment_id) REFERENCES shipment(id) ON DELETE CASCADE,
            FOREIGN KEY (order_line_id) REFERENCES sales_order_line(id)
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS statement (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            statement_no TEXT NOT NULL UNIQUE,
            customer_id INTEGER NOT NULL,
            period TEXT NOT NULL,
            qty REAL DEFAULT 0,
            amount REAL DEFAULT 0,
            status TEXT NOT NULL DEFAULT '待确认',
            notes TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            confirmed_at TIMESTAMP,
            FOREIGN KEY (customer_id) REFERENCES customer(id)
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS statement_line (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            statement_id INTEGER NOT NULL,
            order_line_id INTEGER NOT NULL,
            order_no TEXT NOT NULL,
            product_part_id INTEGER NOT NULL,
            qty REAL NOT NULL,
            unit_price REAL NOT NULL DEFAULT 0,
            amount REAL NOT NULL DEFAULT 0,
            FOREIGN KEY (statement_id) REFERENCES statement(id) ON DELETE CASCADE,
            FOREIGN KEY (order_line_id) REFERENCES sales_order_line(id)
        )
    ''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_sh_sales_order ON shipment(sales_order_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_sh_customer ON shipment(customer_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_sh_status ON shipment(status)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_shl_shipment ON shipment_line(shipment_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_shl_order_line ON shipment_line(order_line_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_stmt_customer ON statement(customer_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_stmt_period ON statement(period)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_stmtl_statement ON statement_line(statement_id)')
    conn.execute('INSERT OR IGNORE INTO schema_version (version) VALUES (5)')
