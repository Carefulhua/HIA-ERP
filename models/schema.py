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
