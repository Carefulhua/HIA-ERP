import json
import secrets
import sqlite3
import os
from datetime import datetime
from config import Config
from werkzeug.security import generate_password_hash

# Procurement status enum (seven states)
PROCUREMENT_STATUS = [
    '未采购',
    '询价中',
    '已报价',
    '已下单',
    '在途',
    '已到货',
    '已质检',
]

# Lifecycle status values
LIFECYCLE_STATUS = ['工作中', '已发布', '变更中', '预发布']


def get_connection():
    """Get database connection with row_factory set"""
    db_path = Config.DB_PATH
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def validate_status(status):
    """Validate procurement status value"""
    return status in PROCUREMENT_STATUS


def validate_lifecycle(status):
    """Validate lifecycle status value"""
    return status in LIFECYCLE_STATUS


def init_db():
    """Initialize database tables"""
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS project (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT DEFAULT '',
            bom_file_path TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS material_document (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            material_id INTEGER NOT NULL,
            filename TEXT NOT NULL,
            original_name TEXT NOT NULL,
            file_size INTEGER DEFAULT 0,
            file_type TEXT DEFAULT '',
            description TEXT DEFAULT '',
            uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (material_id) REFERENCES part(id) ON DELETE CASCADE
        )
    ''')
    cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_doc_material
        ON material_document(material_id)
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS part (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            internal_pn TEXT UNIQUE,
            part_number TEXT DEFAULT '',
            description TEXT DEFAULT '',
            mpn TEXT DEFAULT '',
            category TEXT DEFAULT '',
            manufacturer TEXT DEFAULT '',
            unit TEXT DEFAULT 'PCS',
            lifecycle_status TEXT DEFAULT '工作中',
            procurement_status TEXT DEFAULT '未采购',
            stock_qty INTEGER DEFAULT 0,
            unit_price REAL DEFAULT 0.0,
            total_price REAL DEFAULT 0.0,
            lead_time_days INTEGER DEFAULT 0,
            moq INTEGER DEFAULT 0,
            alternative_parts TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            datasheet_link TEXT DEFAULT '',
            symbol_name TEXT DEFAULT '',
            footprint TEXT DEFAULT '',
            symbol_lib TEXT DEFAULT '',
            footprint_lib TEXT DEFAULT '',
            object_type TEXT DEFAULT '',
            property TEXT DEFAULT '',
            project_name TEXT DEFAULT '',
            is_active INTEGER DEFAULT 1,
            source TEXT DEFAULT '',
            approval_status TEXT DEFAULT 'approved',
            reviewed_by INTEGER,
            review_comment TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            reviewed_at TIMESTAMP
        )
    ''')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_part_internal_pn ON part(internal_pn)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_part_category ON part(category)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_part_mpn ON part(mpn)')
    part_cols = [r[1] for r in cursor.execute('PRAGMA table_info(part)').fetchall()]
    if 'approval_status' not in part_cols:
        cursor.execute("ALTER TABLE part ADD COLUMN approval_status TEXT DEFAULT 'approved'")
        cursor.execute('ALTER TABLE part ADD COLUMN reviewed_by INTEGER')
        cursor.execute("ALTER TABLE part ADD COLUMN review_comment TEXT DEFAULT ''")
        cursor.execute('ALTER TABLE part ADD COLUMN reviewed_at TIMESTAMP')
        cursor.execute("UPDATE part SET approval_status = 'approved'")
    if 'created_by' not in part_cols:
        cursor.execute('ALTER TABLE part ADD COLUMN created_by INTEGER')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS bom_line (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            part_id INTEGER NOT NULL,
            project_id INTEGER NOT NULL,
            item_no TEXT DEFAULT '',
            sub_item_no TEXT DEFAULT '',
            level TEXT DEFAULT '',
            rev TEXT DEFAULT '',
            reference TEXT DEFAULT '',
            quantity INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (part_id) REFERENCES part(id),
            FOREIGN KEY (project_id) REFERENCES project(id)
        )
    ''')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_bl_part ON bom_line(part_id)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_bl_project ON bom_line(project_id)')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS category (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            big_code TEXT NOT NULL,
            big_name TEXT DEFAULT '',
            mid_code TEXT NOT NULL,
            mid_name TEXT DEFAULT '',
            sub_code TEXT NOT NULL,
            sub_name TEXT DEFAULT '',
            prefix TEXT DEFAULT '',
            example TEXT DEFAULT '',
            has_attr INTEGER DEFAULT 0,
            last_seq INTEGER DEFAULT 0,
            UNIQUE (big_code, mid_code, sub_code)
        )
    ''')
    cat_cols = [r[1] for r in cursor.execute('PRAGMA table_info(category)').fetchall()]
    if 'last_seq' not in cat_cols:
        cursor.execute('ALTER TABLE category ADD COLUMN last_seq INTEGER DEFAULT 0')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS avl (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            part_id INTEGER NOT NULL,
            supplier_id INTEGER NOT NULL,
            supplier_pn TEXT DEFAULT '',
            is_preferred INTEGER DEFAULT 0,
            status TEXT DEFAULT '合格',
            UNIQUE (part_id, supplier_id),
            FOREIGN KEY (part_id) REFERENCES part(id),
            FOREIGN KEY (supplier_id) REFERENCES supplier(id)
        )
    ''')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_avl_part ON avl(part_id)')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS ecr (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ecr_number TEXT UNIQUE,
            request_type TEXT NOT NULL,
            part_id INTEGER,
            project_id INTEGER,
            reason TEXT DEFAULT '',
            changes_json TEXT DEFAULT '{}',
            impact_json TEXT DEFAULT '{}',
            status TEXT DEFAULT 'pending',
            requested_by INTEGER NOT NULL,
            reviewed_by INTEGER,
            review_comment TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            reviewed_at TIMESTAMP,
            FOREIGN KEY (part_id) REFERENCES part(id),
            FOREIGN KEY (project_id) REFERENCES project(id),
            FOREIGN KEY (requested_by) REFERENCES users(id),
            FOREIGN KEY (reviewed_by) REFERENCES users(id)
        )
    ''')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_ecr_status ON ecr(status)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_ecr_part ON ecr(part_id)')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS eco (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            eco_number TEXT UNIQUE,
            ecr_id INTEGER NOT NULL,
            project_id INTEGER,
            status TEXT DEFAULT 'open',
            action_json TEXT DEFAULT '{}',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (ecr_id) REFERENCES ecr(id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS bom_version (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL,
            version_number INTEGER NOT NULL,
            file_name TEXT DEFAULT '',
            material_count INTEGER DEFAULT 0,
            changes_json TEXT DEFAULT '{}',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (project_id) REFERENCES project(id) ON DELETE CASCADE
        )
    ''')
    cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_version_project
        ON bom_version(project_id)
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS bom_change (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL,
            change_date TEXT DEFAULT '',
            description TEXT DEFAULT '',
            revision TEXT DEFAULT '',
            changed_by TEXT DEFAULT '',
            comment TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (project_id) REFERENCES project(id) ON DELETE CASCADE
        )
    ''')
    cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_bom_change_project
        ON bom_change(project_id)
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS supplier (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            contact_person TEXT DEFAULT '',
            phone TEXT DEFAULT '',
            email TEXT DEFAULT '',
            address TEXT DEFAULT '',
            payment_terms TEXT DEFAULT '',
            rating INTEGER DEFAULT 0,
            notes TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cursor.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_supplier_name ON supplier(name)')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS purchase_order (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_number TEXT NOT NULL UNIQUE,
            supplier_id INTEGER,
            project_id INTEGER,
            status TEXT DEFAULT '待审批',
            total_amount REAL DEFAULT 0.0,
            notes TEXT DEFAULT '',
            ordered_at TIMESTAMP,
            expected_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (supplier_id) REFERENCES supplier(id),
            FOREIGN KEY (project_id) REFERENCES project(id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS purchase_order_item (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            po_id INTEGER NOT NULL,
            material_id INTEGER,
            part_number TEXT DEFAULT '',
            description TEXT DEFAULT '',
            quantity INTEGER DEFAULT 1,
            unit_price REAL DEFAULT 0.0,
            total_price REAL DEFAULT 0.0,
            received_qty INTEGER DEFAULT 0,
            notes TEXT DEFAULT '',
            FOREIGN KEY (po_id) REFERENCES purchase_order(id) ON DELETE CASCADE
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS inventory_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            material_id INTEGER NOT NULL,
            project_id INTEGER NOT NULL,
            change_qty INTEGER NOT NULL,
            balance_before INTEGER DEFAULT 0,
            balance_after INTEGER DEFAULT 0,
            type TEXT DEFAULT '调整',
            reference TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (material_id) REFERENCES part(id) ON DELETE CASCADE
        )
    ''')

    cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_inv_mat
        ON inventory_log(material_id)
    ''')

    # Create indexes for common queries
    cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_po_supplier
        ON purchase_order(supplier_id)
    ''')
    cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_po_status
        ON purchase_order(status)
    ''')
    cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_poi_po
        ON purchase_order_item(po_id)
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'user',
            is_active INTEGER DEFAULT 1,
            email TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS pn_allocation (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            internal_pn TEXT NOT NULL UNIQUE,
            category TEXT DEFAULT '',
            prefix TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'issued',
            purpose TEXT DEFAULT '',
            allocated_by INTEGER NOT NULL,
            reviewed_by INTEGER,
            review_comment TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            reviewed_at TIMESTAMP,
            FOREIGN KEY (allocated_by) REFERENCES users(id),
            FOREIGN KEY (reviewed_by) REFERENCES users(id)
        )
    ''')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_pn_alloc_user ON pn_allocation(allocated_by)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_pn_alloc_status ON pn_allocation(status)')
    alloc_cols = [r[1] for r in cursor.execute('PRAGMA table_info(pn_allocation)').fetchall()]
    if 'reviewed_by' not in alloc_cols:
        cursor.execute('ALTER TABLE pn_allocation ADD COLUMN reviewed_by INTEGER')
        cursor.execute("ALTER TABLE pn_allocation ADD COLUMN review_comment TEXT DEFAULT ''")
        cursor.execute('ALTER TABLE pn_allocation ADD COLUMN reviewed_at TIMESTAMP')
        cursor.execute("UPDATE pn_allocation SET status = 'approved' WHERE status = 'issued'")

    conn.commit()
    conn.close()
    ensure_admin_seeded()
    sync_categories()
    sync_suppliers_from_manufacturers()


def create_project(name, description='', bom_file_path=''):
    """Create a new project and return its id"""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        'INSERT INTO project (name, description, bom_file_path) VALUES (?, ?, ?)',
        (name, description, bom_file_path)
    )
    conn.commit()
    project_id = cursor.lastrowid
    conn.close()
    return project_id


def get_projects():
    """Get all projects"""
    conn = get_connection()
    projects = conn.execute(
        'SELECT *, (SELECT COUNT(*) FROM bom_line WHERE project_id = project.id) as material_count FROM project ORDER BY id'
    ).fetchall()
    conn.close()
    return [dict(p) for p in projects]


def get_project(project_id):
    """Get a single project by id"""
    conn = get_connection()
    project = conn.execute('SELECT * FROM project WHERE id = ?', (project_id,)).fetchone()
    conn.close()
    return dict(project) if project else None


def _get_part_id_by_internal_pn(pn):
    """Find part id by internal_pn, creating a placeholder part if missing"""
    conn = get_connection()
    row = conn.execute('SELECT id FROM part WHERE internal_pn = ?', (pn,)).fetchone()
    if row:
        conn.close()
        return row['id']
    cur = conn.execute(
        'INSERT INTO part (internal_pn, part_number, source, lifecycle_status, unit) '
        "VALUES (?, pn, 'material-bom', '工作中', 'PCS')",
        (pn,))
    pid = cur.lastrowid
    conn.commit()
    conn.close()
    return pid


def insert_materials(project_id, materials):
    """Batch insert BOM rows. Materials with internal_pn link to existing parts;
    others get a placeholder part created."""
    conn = get_connection()
    cursor = conn.cursor()
    for m in materials:
        pn = m.get('internal_pn', '')
        part_id = None
        if pn:
            row = conn.execute('SELECT id FROM part WHERE internal_pn = ?', (pn,)).fetchone()
            if row:
                part_id = row['id']
        if part_id is None:
            cursor.execute('''
                INSERT INTO part (internal_pn, part_number, description, category,
                                  manufacturer, unit, lifecycle_status, source)
                VALUES (?, ?, ?, ?, ?, ?, '工作中', 'material-bom')
            ''', (
                pn,
                m.get('part_number', ''),
                m.get('description', ''),
                m.get('category', ''),
                m.get('supplier', ''),
                m.get('unit', 'PCS'),
            ))
            part_id = cursor.lastrowid
        cursor.execute('''
            INSERT INTO bom_line (
                part_id, project_id, item_no, quantity, reference,
                sub_item_no, level, rev, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
        ''', (
            part_id,
            project_id,
            m.get('item_no', ''),
            int(m.get('quantity', 0)),
            m.get('reference', ''),
            m.get('sub_item_no', ''),
            m.get('level', ''),
            m.get('rev', ''),
        ))
    conn.commit()
    conn.close()


def insert_bom_changes(project_id, change_list):
    """Insert BOM change list entries for a project"""
    if not change_list:
        return
    conn = get_connection()
    cursor = conn.cursor()
    for c in change_list:
        cursor.execute('''
            INSERT INTO bom_change (project_id, change_date, description, revision, changed_by, comment)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (
            project_id,
            c.get('change_date', ''),
            c.get('description', ''),
            c.get('revision', ''),
            c.get('changed_by', ''),
            c.get('comment', ''),
        ))
    conn.commit()
    conn.close()


def get_bom_changes(project_id):
    """Get BOM change list entries for a project, newest first"""
    conn = get_connection()
    rows = conn.execute(
        'SELECT * FROM bom_change WHERE project_id = ? ORDER BY id DESC',
        (project_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def material_count(project_id=None):
    """Count parts (主档), optionally filtered by project (该项目的 BOM 行数)"""
    conn = get_connection()
    if project_id:
        count = conn.execute(
            'SELECT COUNT(*) FROM bom_line WHERE project_id = ?',
            (project_id,)
        ).fetchone()[0]
    else:
        count = conn.execute('SELECT COUNT(*) FROM part').fetchone()[0]
    conn.close()
    return count


# part 表查询时的兼容列（BOM 行字段来自 bom_line）
_BL_FIELDS = ('bl.id AS bom_line_id', 'bl.part_id', 'bl.project_id',
              'bl.item_no', 'bl.sub_item_no', 'bl.level', 'bl.rev',
              'bl.reference', 'bl.quantity AS quantity')


def get_materials(project_id=None, status=None, supplier=None,
                  lifecycle=None, search=None, category=None, page=1,
                  per_page=50, include_inactive=False):
    """Get materials with optional filters and pagination.

    project_id 给出时返回该项目 BOM 视图（bom_line ⋈ part）；
    否则返回物料主档视图（part 全部，BOM 字段为空）。
    返回行均含旧 material 兼容字段名。
    """
    conn = get_connection()
    conditions = []
    params = []

    if not include_inactive:
        conditions.append('p.is_active = 1')
    if status:
        conditions.append('p.procurement_status = ?')
        params.append(status)
    if supplier:
        conditions.append('p.manufacturer LIKE ?')
        params.append(f'%{supplier}%')
    if lifecycle:
        conditions.append('p.lifecycle_status = ?')
        params.append(lifecycle)
    if category:
        conditions.append('p.category = ?')
        params.append(category)
    if search:
        conditions.append(
            '(p.part_number LIKE ? OR p.description LIKE ? '
            'OR p.manufacturer LIKE ? OR p.internal_pn LIKE ?)'
        )
        search_term = f'%{search}%'
        params.extend([search_term, search_term, search_term, search_term])

    if project_id:
        conditions.append('bl.project_id = ?')
        params.append(project_id)
        count_query = (
            f'SELECT COUNT(*) FROM bom_line bl '
            f'JOIN part p ON bl.part_id = p.id '
            f'WHERE {" AND ".join(conditions)}'
        )
        query = f'''
            SELECT {', '.join(_BL_FIELDS)},
                   p.*, p.manufacturer AS supplier, p.mpn AS supplier_pn,
                   p.object_type AS part, pr.name AS project_name
            FROM bom_line bl
            JOIN part p ON bl.part_id = p.id
            LEFT JOIN project pr ON bl.project_id = pr.id
            WHERE {" AND ".join(conditions)}
            ORDER BY bl.id
            LIMIT ? OFFSET ?
        '''
    else:
        count_query = (
            f'SELECT COUNT(*) FROM part p '
            f'WHERE {" AND ".join(conditions)}'
        )
        query = f'''
            SELECT p.id AS material_id, p.id AS part_id, p.id AS id,
                   NULL AS project_id, '' AS item_no, '' AS sub_item_no,
                   '' AS level, '' AS rev, '' AS reference,
                   0 AS quantity, '' AS project_name,
                   p.*, p.manufacturer AS supplier, p.mpn AS supplier_pn,
                   p.object_type AS part
            FROM part p
            WHERE {" AND ".join(conditions)}
            ORDER BY p.id
            LIMIT ? OFFSET ?
        '''

    total = conn.execute(count_query, params).fetchone()[0]
    offset = (page - 1) * per_page
    rows = conn.execute(query, params + [per_page, offset]).fetchall()
    conn.close()
    return [dict(r) for r in rows], total


def get_material(material_id):
    """Get a single material (part 主档) by id"""
    conn = get_connection()
    row = conn.execute('''
        SELECT p.id AS material_id, p.id AS part_id, p.id AS id,
               p.*, p.manufacturer AS supplier, p.mpn AS supplier_pn,
               p.object_type AS part, '' AS project_name
        FROM part p
        WHERE p.id = ?
    ''', (material_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_part_by_internal_pn(internal_pn):
    """按内部料号查主档（取号建料查重用）"""
    conn = get_connection()
    row = conn.execute(
        'SELECT id, part_number FROM part WHERE internal_pn = ?',
        (internal_pn,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_material_by_part_number(project_id, part_number):
    """Get a material by project_id and part_number (BOM 行匹配)"""
    conn = get_connection()
    row = conn.execute('''
        SELECT {fields}, p.*, p.manufacturer AS supplier, p.mpn AS supplier_pn,
               pr.name AS project_name
        FROM bom_line bl
        JOIN part p ON bl.part_id = p.id
        LEFT JOIN project pr ON bl.project_id = pr.id
        WHERE bl.project_id = ? AND p.part_number = ? AND bl.is_active = 1
    '''.format(fields=', '.join(_BL_FIELDS)), (project_id, part_number)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_bom_applications(part_number):
    """Get all project applications (BOM 行) for a part_number"""
    conn = get_connection()
    rows = conn.execute('''
        SELECT bl.part_id AS id, bl.part_id AS material_id, bl.id AS bom_line_id,
               bl.item_no, bl.quantity, bl.reference, bl.sub_item_no,
               bl.level, bl.rev, p.description, p.procurement_status, p.unit,
               p.internal_pn, bl.project_id, pr.name as project_name
        FROM bom_line bl
        JOIN part p ON bl.part_id = p.id
        LEFT JOIN project pr ON bl.project_id = pr.id
        WHERE p.part_number = ? AND bl.is_active = 1
        ORDER BY bl.project_id, bl.id
    ''', (part_number,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# 主档字段写 part，BOM 行字段写 bom_line
_PART_UPDATE_FIELDS = {
    'procurement_status', 'stock_qty', 'unit_price', 'total_price',
    'lead_time_days', 'moq', 'lifecycle_status', 'alternative_parts',
    'notes', 'datasheet_link', 'description', 'part_number', 'unit',
    'category', 'internal_pn', 'symbol_name', 'footprint',
    'symbol_lib', 'footprint_lib', 'mpn', 'manufacturer',
}
_BOM_UPDATE_FIELDS = {'reference', 'quantity', 'sub_item_no', 'level', 'rev', 'item_no'}


def update_material(material_id, fields):
    """Update material fields. fields is a dict of column: value.
    主档字段 → part 表；BOM 行字段 → 引用该 part 的项目 BOM 行
    （若 fields 含 project_id 则仅更新该项目行）。"""
    part_updates = {}
    bom_updates = {}
    for k, v in fields.items():
        if v is None:
            continue
        if k == 'supplier':
            part_updates['manufacturer'] = v
        elif k == 'supplier_pn':
            part_updates['mpn'] = v
        elif k in _PART_UPDATE_FIELDS:
            part_updates[k] = v
        elif k in _BOM_UPDATE_FIELDS:
            bom_updates[k] = v

    conn = get_connection()
    changed = False
    if part_updates:
        part_updates['updated_at'] = datetime.now().isoformat()
        set_clause = ', '.join(f'{k} = ?' for k in part_updates)
        cur = conn.execute(
            f'UPDATE part SET {set_clause} WHERE id = ?',
            list(part_updates.values()) + [material_id]
        )
        changed = changed or cur.rowcount > 0
    if bom_updates:
        target_ids = []
        if 'project_id' in fields and fields['project_id']:
            target_ids = [
                r['id'] for r in conn.execute(
                    'SELECT id FROM bom_line WHERE part_id = ? AND project_id = ? AND is_active = 1',
                    (material_id, fields['project_id'])
                ).fetchall()
            ]
        else:
            target_ids = [
                r['id'] for r in conn.execute(
                    'SELECT id FROM bom_line WHERE part_id = ? AND is_active = 1',
                    (material_id,)
                ).fetchall()
            ]
        if target_ids:
            bom_updates['updated_at'] = datetime.now().isoformat()
            set_clause = ', '.join(f'{k} = ?' for k in bom_updates)
            for bid in target_ids:
                conn.execute(
                    f'UPDATE bom_line SET {set_clause} WHERE id = ?',
                    list(bom_updates.values()) + [bid]
                )
            changed = True
    conn.commit()
    conn.close()
    return changed


def delete_project_materials(project_id):
    """Delete all BOM lines for a project (part 主档保留)"""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM bom_line WHERE project_id = ?', (project_id,))
    conn.commit()
    count = cursor.rowcount
    conn.close()
    return count


def sync_categories():
    """将命名规则 Excel 的分类规则灌入 category 表（幂等镜像）。返回规则数。

    以 (big_code, mid_code) 为稳定键更新：Excel 中 sub_code 变化
    （如 00→18）走 UPDATE 而非 INSERT，避免残留旧 sub_code 行；
    Excel 中已不存在的 (big_code, mid_code) 行删除，保证与规则表镜像。
    last_seq 保持原值，由 generate_internal_pn 首次使用时
    从 part 表最大流水初始化。
    """
    from naming_rules import load_naming_rules
    rules = load_naming_rules()
    if not rules:
        return 0
    conn = get_connection()
    try:
        conn.execute('BEGIN')
        rule_keys = {(r.big_code, r.mid_code) for r in rules}
        # 清理 Excel 中已不存在的行（旧 sub_code 残留）
        for row in conn.execute(
                'SELECT id, big_code, mid_code FROM category').fetchall():
            if (row['big_code'], row['mid_code']) not in rule_keys:
                conn.execute('DELETE FROM category WHERE id = ?', (row['id'],))
        for r in rules:
            existing = conn.execute(
                'SELECT id FROM category WHERE big_code = ? AND mid_code = ?',
                (r.big_code, r.mid_code)).fetchone()
            if existing:
                conn.execute('''
                    UPDATE category SET big_name=?, mid_name=?, sub_code=?,
                           sub_name=?, prefix=?, example=?, has_attr=?
                    WHERE id = ?
                ''', (r.big_name, r.mid_name, r.sub_code, r.sub_name,
                      r.prefix, r.example, 1 if r.has_attr else 0,
                      existing['id']))
            else:
                conn.execute('''
                    INSERT INTO category (big_code, big_name, mid_code, mid_name,
                                          sub_code, sub_name, prefix, example, has_attr)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (r.big_code, r.big_name, r.mid_code, r.mid_name,
                      r.sub_code, r.sub_name, r.prefix, r.example,
                      1 if r.has_attr else 0))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return len(rules)


def get_categories():
    """返回 category 表全部分类（形状兼容 naming_rules.NamingRule.to_dict）。

    分类名 == mid_name（已验证 40 条规则全等），故 category 取 mid_name。
    """
    conn = get_connection()
    rows = conn.execute('''
        SELECT big_code, big_name, mid_code, mid_name, sub_code, sub_name,
               prefix, example, has_attr
        FROM category ORDER BY big_code, mid_code, sub_code
    ''').fetchall()
    conn.close()
    return [{
        'category': r['mid_name'],
        'big_code': r['big_code'], 'big_name': r['big_name'],
        'mid_code': r['mid_code'], 'mid_name': r['mid_name'],
        'sub_code': r['sub_code'], 'sub_name': r['sub_name'],
        'prefix': r['prefix'], 'example': r['example'],
        'has_attr': r['has_attr'],
    } for r in rows]


def get_category_mid_names():
    """返回 category 表去重的 mid_name 列表，用于下拉过滤"""
    conn = get_connection()
    rows = conn.execute(
        'SELECT DISTINCT mid_name FROM category WHERE mid_name != "" ORDER BY mid_name'
    ).fetchall()
    conn.close()
    return [r['mid_name'] for r in rows]


def _current_seq(conn, category):
    """读分类流水计数（须在写事务内调用）。

    last_seq==0（未初始化）时按 part 表同前缀最大流水推算，保证与存量不冲突。
    返回 (prefix, seq) 或 None（分类不存在）。
    """
    row = conn.execute(
        'SELECT prefix, last_seq FROM category WHERE mid_name = ?',
        (category,)).fetchone()
    if not row:
        return None
    prefix = row['prefix']
    seq = row['last_seq']
    if seq == 0:
        m = conn.execute(
            "SELECT internal_pn FROM part "
            "WHERE internal_pn LIKE ? AND internal_pn != '' "
            "ORDER BY internal_pn DESC LIMIT 1",
            (f'{prefix}%',)).fetchone()
        max_seq = 0
        if m and len(m['internal_pn']) == 10:
            try:
                max_seq = int(m['internal_pn'][6:])
            except ValueError:
                max_seq = 0
        seq = max_seq
    return prefix, seq


def generate_internal_pn(category):
    """按分类生成内部料号：BEGIN IMMEDIATE 事务内 last_seq 原子递增，并发不重复。"""
    conn = get_connection()
    try:
        conn.execute('BEGIN IMMEDIATE')
        r = _current_seq(conn, category)
        if not r:
            conn.execute('ROLLBACK')
            return ''
        prefix, seq = r
        seq += 1
        conn.execute('UPDATE category SET last_seq = ? WHERE mid_name = ?',
                     (seq, category))
        conn.execute('COMMIT')
        return f'{prefix}{seq:04d}'
    except Exception:
        conn.execute('ROLLBACK')
        raise
    finally:
        conn.close()


def allocate_pns(category, count, allocated_by, purpose=''):
    """批量取号：事务内 last_seq 连续递增并写入 pn_allocation 记录。

    返回 [{'id': 记录id, 'internal_pn': 料号}, ...]；分类不存在返回 None；
    数量非法抛 ValueError。释放的号码不回收（标准 ERP 实践，允许断号）。
    """
    if not isinstance(count, int) or count < 1 or count > 50:
        raise ValueError('取号数量须在 1-50 之间')
    conn = get_connection()
    try:
        conn.execute('BEGIN IMMEDIATE')
        r = _current_seq(conn, category)
        if not r:
            conn.execute('ROLLBACK')
            return None
        prefix, seq = r
        records = []
        for _ in range(count):
            seq += 1
            pn = f'{prefix}{seq:04d}'
            cursor = conn.execute(
                'INSERT INTO pn_allocation (internal_pn, category, prefix, status, purpose, allocated_by) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                (pn, category, prefix, 'issued', purpose, allocated_by))
            records.append({'id': cursor.lastrowid, 'internal_pn': pn})
        conn.execute('UPDATE category SET last_seq = ? WHERE mid_name = ?',
                     (seq, category))
        conn.execute('COMMIT')
        return records
    except Exception:
        conn.execute('ROLLBACK')
        raise
    finally:
        conn.close()


def list_pn_allocations(user_id=None, status=None, page=1, per_page=20):
    """取号记录列表。建料状态实时派生：part 已有同料号 → is_used=1。"""
    conn = get_connection()
    where, params = [], []
    if user_id is not None:
        where.append('a.allocated_by = ?')
        params.append(user_id)
    if status:
        where.append('a.status = ?')
        params.append(status)
    where_sql = ('WHERE ' + ' AND '.join(where)) if where else ''
    total = conn.execute(
        f'SELECT COUNT(*) FROM pn_allocation a {where_sql}', params).fetchone()[0]
    offset = (page - 1) * per_page
    rows = conn.execute(f'''
        SELECT a.*, u.username AS allocated_by_name,
               r.username AS reviewed_by_name,
               (p.id IS NOT NULL) AS is_used
        FROM pn_allocation a
        LEFT JOIN users u ON a.allocated_by = u.id
        LEFT JOIN users r ON a.reviewed_by = r.id
        LEFT JOIN part p ON a.internal_pn = p.internal_pn
        {where_sql}
        ORDER BY a.id DESC LIMIT ? OFFSET ?
    ''', params + [per_page, offset]).fetchall()
    conn.close()
    return [dict(r) for r in rows], total


def get_pn_allocation(internal_pn):
    """按内部料号查取号记录，无则 None（建料审批校验用）"""
    conn = get_connection()
    row = conn.execute(
        'SELECT * FROM pn_allocation WHERE internal_pn = ?', (internal_pn,)).fetchone()
    conn.close()
    return dict(row) if row else None


def review_pn_allocation(alloc_id, approve, reviewed_by, review_comment=''):
    """审批取号：issued(待审批) → approved(已批准) / rejected(已驳回)。

    仅待审批记录可审批；批准后可建料，驳回后号码作废不回收。
    """
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM pn_allocation WHERE id = ? AND status = 'issued'",
        (alloc_id,)).fetchone()
    if not row:
        conn.close()
        return False
    conn.execute('''
        UPDATE pn_allocation SET status = ?, reviewed_by = ?, review_comment = ?,
               reviewed_at = CURRENT_TIMESTAMP WHERE id = ?
    ''', ('approved' if approve else 'rejected', reviewed_by,
          review_comment, alloc_id))
    conn.commit()
    conn.close()
    return True


def release_pn_allocation(alloc_id, user_id, is_admin=False):
    """释放取号：仅本人或 admin，且该号未建料、状态为 issued/approved。号码不回收。

    issued（审批前撤回）与 approved（批准后放弃）均可释放；
    已驳回/已释放/已建料不可释放。
    """
    conn = get_connection()
    row = conn.execute('SELECT * FROM pn_allocation WHERE id = ?', (alloc_id,)).fetchone()
    if not row or row['status'] not in ('issued', 'approved'):
        conn.close()
        return False
    if not is_admin and row['allocated_by'] != user_id:
        conn.close()
        return False
    used = conn.execute(
        'SELECT 1 FROM part WHERE internal_pn = ?', (row['internal_pn'],)).fetchone()
    if used:
        conn.close()
        return False
    conn.execute("UPDATE pn_allocation SET status = 'released' WHERE id = ?", (alloc_id,))
    conn.commit()
    conn.close()
    return True


def review_part(part_id, approve, reviewed_by, review_comment=''):
    """审批新建物料：pending(待审批) → approved(已批准) / rejected(已驳回+作废)。

    驳回时同时置 is_active=0（物料作废，不参与业务）。
    """
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM part WHERE id = ? AND approval_status = 'pending'",
        (part_id,)).fetchone()
    if not row:
        conn.close()
        return False
    conn.execute('''
        UPDATE part SET approval_status = ?, reviewed_by = ?, review_comment = ?,
               reviewed_at = CURRENT_TIMESTAMP,
               is_active = CASE WHEN ? = 1 THEN 1 ELSE 0 END
        WHERE id = ?
    ''', ('approved' if approve else 'rejected', reviewed_by,
          review_comment, 1 if approve else 0, part_id))
    conn.commit()
    conn.close()
    return True


def list_pending_materials(page=1, per_page=20):
    """待审批新建物料列表（含申请人），供审批中心展示。"""
    conn = get_connection()
    total = conn.execute(
        "SELECT COUNT(*) FROM part WHERE approval_status = 'pending'"
    ).fetchone()[0]
    offset = (page - 1) * per_page
    rows = conn.execute('''
        SELECT p.*, u.username AS created_by_name
        FROM part p
        LEFT JOIN users u ON p.created_by = u.id
        WHERE p.approval_status = 'pending'
        ORDER BY p.id DESC LIMIT ? OFFSET ?
    ''', (per_page, offset)).fetchall()
    conn.close()
    return [dict(r) for r in rows], total


def list_my_materials(user_id, page=1, per_page=20):
    """当前用户提交的建料/取号记录（按 created_by 过滤），含审批人、审批意见。

    返回 (rows, total)，rows 按创建时间倒序，供「我的申请」页展示。
    """
    conn = get_connection()
    total = conn.execute(
        'SELECT COUNT(*) FROM part WHERE created_by = ?', (user_id,)
    ).fetchone()[0]
    offset = (page - 1) * per_page
    rows = conn.execute('''
        SELECT p.*, u.username AS reviewed_by_name
        FROM part p
        LEFT JOIN users u ON p.reviewed_by = u.id
        WHERE p.created_by = ?
        ORDER BY p.id DESC LIMIT ? OFFSET ?
    ''', (user_id, per_page, offset)).fetchall()
    conn.close()
    return [dict(r) for r in rows], total


def create_material(project_id, fields):
    """Create a new part (主档), returns new part id.
    若 project_id 有效且唯一，同时创建该项目 BOM 行。"""
    allowed = {
        'item_no', 'quantity', 'reference', 'part_number', 'supplier',
        'description', 'unit', 'internal_pn', 'project_name',
        'procurement_status', 'stock_qty', 'unit_price', 'total_price',
        'lead_time_days', 'moq', 'lifecycle_status', 'alternative_parts',
        'notes', 'datasheet_link', 'category', 'supplier_pn',
        'symbol_name', 'footprint', 'symbol_lib', 'footprint_lib',
        'approval_status', 'created_by',
    }
    data = {k: v for k, v in fields.items() if k in allowed and v is not None}
    data.setdefault('unit', 'PCS')
    data.setdefault('procurement_status', '未采购')
    data.setdefault('lifecycle_status', '工作中')
    data.setdefault('stock_qty', 0)
    data.setdefault('unit_price', 0.0)
    data.setdefault('total_price', 0.0)
    data.setdefault('internal_pn', '')
    data['approval_status'] = fields.get('approval_status', 'pending')

    if 'supplier' in data:
        data['manufacturer'] = data.pop('supplier')

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO part (internal_pn, part_number, description, category,
                          manufacturer, unit, lifecycle_status, procurement_status,
                          stock_qty, unit_price, total_price, lead_time_days,
                          moq, alternative_parts, notes, datasheet_link,
                          symbol_name, footprint, symbol_lib, footprint_lib,
                          project_name, source, is_active, approval_status, created_by)
        VALUES (:internal_pn, :part_number, :description, :category,
                :manufacturer, :unit, :lifecycle_status, :procurement_status,
                :stock_qty, :unit_price, :total_price, :lead_time_days,
                :moq, :alternative_parts, :notes, :datasheet_link,
                :symbol_name, :footprint, :symbol_lib, :footprint_lib,
                :project_name, 'manual', 1, :approval_status, :created_by)
    ''', {
        'internal_pn': data.get('internal_pn', ''),
        'part_number': data.get('part_number', ''),
        'description': data.get('description', ''),
        'category': data.get('category', ''),
        'manufacturer': data.get('manufacturer', ''),
        'unit': data.get('unit', 'PCS'),
        'lifecycle_status': data.get('lifecycle_status', '工作中'),
        'procurement_status': data.get('procurement_status', '未采购'),
        'stock_qty': data.get('stock_qty', 0),
        'unit_price': data.get('unit_price', 0.0),
        'total_price': data.get('total_price', 0.0),
        'lead_time_days': data.get('lead_time_days', 0),
        'moq': data.get('moq', 0),
        'alternative_parts': data.get('alternative_parts', ''),
        'notes': data.get('notes', ''),
        'datasheet_link': data.get('datasheet_link', ''),
        'symbol_name': data.get('symbol_name', ''),
        'footprint': data.get('footprint', ''),
        'symbol_lib': data.get('symbol_lib', ''),
        'footprint_lib': data.get('footprint_lib', ''),
        'project_name': data.get('project_name', ''),
        'approval_status': data.get('approval_status', 'pending'),
        'created_by': data.get('created_by'),
    })
    new_id = cursor.lastrowid

    # 若带项目上下文，写入 BOM 行（避免同一项目内重复料号）
    if project_id:
        dup = conn.execute(
            'SELECT 1 FROM bom_line bl JOIN part p ON bl.part_id = p.id '
            'WHERE bl.project_id = ? AND p.part_number = ? AND bl.is_active = 1',
            (project_id, data.get('part_number', ''))
        ).fetchone()
        if not dup and data.get('part_number'):
            cursor.execute('''
                INSERT INTO bom_line (part_id, project_id, item_no, quantity,
                                      reference, sub_item_no, level, rev, is_active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
            ''', (
                new_id, project_id,
                data.get('item_no', ''), int(data.get('quantity', 0)),
                data.get('reference', ''), data.get('sub_item_no', ''),
                data.get('level', ''), data.get('rev', ''),
            ))
    conn.commit()
    conn.close()
    return new_id


def set_material_active(material_id, is_active):
    """Set part active state. is_active=0 marks as obsolete, 1 reactivates."""
    conn = get_connection()
    conn.execute(
        'UPDATE part SET is_active = ? WHERE id = ?',
        (1 if is_active else 0, material_id)
    )
    conn.commit()
    conn.close()


def get_dashboard_stats():
    """Get dashboard statistics"""
    conn = get_connection()
    stats = {}

    # Total materials (主档)
    stats['total_materials'] = conn.execute(
        'SELECT COUNT(*) FROM part WHERE is_active = 1'
    ).fetchone()[0]

    # By procurement status
    rows = conn.execute(
        'SELECT procurement_status, COUNT(*) as cnt '
        'FROM part WHERE is_active = 1 GROUP BY procurement_status'
    ).fetchall()
    stats['status_distribution'] = {r['procurement_status']: r['cnt']
                                    for r in rows}

    # Pending procurement (未采购 + 询价中)
    stats['pending_count'] = conn.execute(
        "SELECT COUNT(*) FROM part "
        "WHERE is_active = 1 AND procurement_status IN ('未采购', '询价中')"
    ).fetchone()[0]

    # Received (已到货 + 已质检)
    stats['received_count'] = conn.execute(
        "SELECT COUNT(*) FROM part "
        "WHERE is_active = 1 AND procurement_status IN ('已到货', '已质检')"
    ).fetchone()[0]

    # By project (BOM 行视角)
    rows = conn.execute(
        'SELECT p.name, COUNT(*) as cnt '
        'FROM bom_line bl JOIN project p ON bl.project_id = p.id '
        'WHERE bl.is_active = 1 '
        'GROUP BY p.name'
    ).fetchall()
    stats['project_distribution'] = {r['name']: r['cnt'] for r in rows}

    # Low stock (stock_qty < moq and moq > 0)
    stats['low_stock_count'] = conn.execute(
        'SELECT COUNT(*) FROM part WHERE is_active = 1 AND moq > 0 AND stock_qty < moq'
    ).fetchone()[0]

    # Top suppliers
    rows = conn.execute(
        'SELECT manufacturer, COUNT(*) as cnt FROM part '
        'WHERE is_active = 1 AND manufacturer != "" GROUP BY manufacturer ORDER BY cnt DESC LIMIT 10'
    ).fetchall()
    stats['top_suppliers'] = [{'name': r['manufacturer'], 'count': r['cnt']}
                               for r in rows]

    # Recent updates
    rows = conn.execute(
        'SELECT p.id, p.part_number, p.description, p.updated_at, '
        '(SELECT pr.name FROM bom_line bl '
        '  JOIN project pr ON bl.project_id = pr.id '
        '  WHERE bl.part_id = p.id AND bl.is_active = 1 LIMIT 1) AS project_name '
        'FROM part p WHERE p.is_active = 1 '
        'ORDER BY p.updated_at DESC LIMIT 5'
    ).fetchall()
    stats['recent_updates'] = [dict(r) for r in rows]

    conn.close()
    return stats


def create_version(project_id, version_number, file_name='', material_count=0, changes_json=None):
    """Create a new BOM version record"""
    if changes_json is None:
        changes_json = {}
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        'INSERT INTO bom_version (project_id, version_number, file_name, material_count, changes_json) '
        'VALUES (?, ?, ?, ?, ?)',
        (project_id, version_number, file_name, material_count, json.dumps(changes_json, ensure_ascii=False))
    )
    conn.commit()
    version_id = cursor.lastrowid
    conn.close()
    return version_id


def get_versions(project_id, limit=10):
    """Get version history for a project, newest first"""
    conn = get_connection()
    rows = conn.execute(
        'SELECT * FROM bom_version WHERE project_id = ? ORDER BY version_number DESC LIMIT ?',
        (project_id, limit)
    ).fetchall()
    conn.close()
    versions = []
    for r in rows:
        v = dict(r)
        try:
            v['changes_json'] = json.loads(v['changes_json'])
        except (ValueError, TypeError):
            v['changes_json'] = {}
        versions.append(v)
    return versions


def get_version(version_id):
    """Get a single version by id"""
    conn = get_connection()
    row = conn.execute('SELECT * FROM bom_version WHERE id = ?', (version_id,)).fetchone()
    conn.close()
    if not row:
        return None
    v = dict(row)
    try:
        v['changes_json'] = json.loads(v['changes_json'])
    except (ValueError, TypeError):
        v['changes_json'] = {}
    return v


def get_latest_version_number(project_id):
    """Get the latest version number for a project, or 0 if none"""
    conn = get_connection()
    row = conn.execute(
        'SELECT COALESCE(MAX(version_number), 0) as max_ver FROM bom_version WHERE project_id = ?',
        (project_id,)
    ).fetchone()
    conn.close()
    return row['max_ver']


def update_material_by_part_number(project_id, part_number, fields):
    """Update a material by project_id + part_number. fields is a dict of column: value."""
    allowed_fields = {
        'procurement_status', 'stock_qty', 'unit_price', 'total_price',
        'lead_time_days', 'moq', 'lifecycle_status', 'alternative_parts',
        'notes', 'datasheet_link', 'reference', 'quantity', 'description',
        'supplier', 'part_number'
    }
    updates = {k: v for k, v in fields.items()
               if k in allowed_fields and v is not None}
    if not updates:
        return False

    conn = get_connection()
    row = conn.execute('''
        SELECT bl.id AS bl_id, p.id AS part_id
        FROM bom_line bl JOIN part p ON bl.part_id = p.id
        WHERE bl.project_id = ? AND p.part_number = ? AND bl.is_active = 1
    ''', (project_id, part_number)).fetchone()
    if not row:
        conn.close()
        return False

    changed = False
    part_updates = {}
    bom_updates = {}
    for k, v in updates.items():
        if k == 'supplier':
            part_updates['manufacturer'] = v
        elif k in ('procurement_status', 'stock_qty', 'unit_price', 'total_price',
                   'lead_time_days', 'moq', 'lifecycle_status', 'alternative_parts',
                   'notes', 'datasheet_link', 'description', 'part_number'):
            part_updates[k] = v
        else:
            bom_updates[k] = v
    if part_updates:
        part_updates['updated_at'] = datetime.now().isoformat()
        set_clause = ', '.join(f'{k} = ?' for k in part_updates)
        cur = conn.execute(
            f'UPDATE part SET {set_clause} WHERE id = ?',
            list(part_updates.values()) + [row['part_id']]
        )
        changed = changed or cur.rowcount > 0
    if bom_updates:
        bom_updates['updated_at'] = datetime.now().isoformat()
        set_clause = ', '.join(f'{k} = ?' for k in bom_updates)
        cur = conn.execute(
            f'UPDATE bom_line SET {set_clause} WHERE id = ?',
            list(bom_updates.values()) + [row['bl_id']]
        )
        changed = changed or cur.rowcount > 0
    conn.commit()
    conn.close()
    return changed


def get_material_snapshot(project_id):
    """Get a snapshot dict of current BOM lines keyed by part_number"""
    conn = get_connection()
    rows = conn.execute(
        'SELECT p.part_number, p.description, bl.quantity, p.manufacturer, '
        'bl.reference, bl.sub_item_no, bl.level, p.category, p.mpn, '
        'p.internal_pn '
        'FROM bom_line bl JOIN part p ON bl.part_id = p.id '
        'WHERE bl.project_id = ?',
        (project_id,)
    ).fetchall()
    conn.close()
    snapshot = {}
    for r in rows:
        snapshot[r['part_number']] = {
            'description': r['description'],
            'quantity': r['quantity'],
            'supplier': r['manufacturer'],
            'reference': r['reference'],
            'sub_item_no': r['sub_item_no'],
            'level': r['level'],
            'category': r['category'],
            'supplier_pn': r['mpn'],
            'internal_pn': r['internal_pn'],
        }
    return snapshot


def diff_material_snapshots(old_snapshot, new_snapshot):
    """Compare two material snapshots and return changes dict"""
    old_pns = set(old_snapshot.keys())
    new_pns = set(new_snapshot.keys())

    added_pns = new_pns - old_pns
    removed_pns = old_pns - new_pns
    common_pns = new_pns & old_pns

    modified = []
    for pn in sorted(common_pns):
        old_m = old_snapshot[pn]
        new_m = new_snapshot[pn]
        changed_fields = {}
        for key in ('description', 'quantity', 'supplier', 'reference',
                    'sub_item_no', 'level', 'category', 'supplier_pn', 'internal_pn'):
            if str(old_m.get(key, '')) != str(new_m.get(key, '')):
                changed_fields[key] = {'old': old_m.get(key, ''), 'new': new_m.get(key, '')}
        if changed_fields:
            modified.append({'part_number': pn, 'changes': changed_fields})

    return {
        'added': sorted(added_pns),
        'removed': sorted(removed_pns),
        'modified': modified,
        'added_count': len(added_pns),
        'removed_count': len(removed_pns),
        'modified_count': len(modified),
    }


def get_materials_for_export(project_id=None, status=None):
    """Get materials for export (no pagination).
    project_id 给出 → BOM 行视角；否则主档视角"""
    conn = get_connection()
    conditions = ['p.is_active = 1']
    params = []

    if status:
        conditions.append('p.procurement_status = ?')
        params.append(status)

    if project_id:
        conditions.append('bl.project_id = ?')
        params.append(project_id)
        query = f'''
            SELECT {', '.join(_BL_FIELDS)}, p.*, p.manufacturer AS supplier,
                   p.mpn AS supplier_pn, p.object_type AS part, pr.name as project_name
            FROM bom_line bl
            JOIN part p ON bl.part_id = p.id
            LEFT JOIN project pr ON bl.project_id = pr.id
            WHERE {" AND ".join(conditions)}
            ORDER BY bl.project_id, bl.id
        '''
    else:
        query = f'''
            SELECT p.id AS material_id, NULL AS project_id, '' AS item_no,
                   '' AS sub_item_no, '' AS level, '' AS rev, '' AS reference,
                   0 AS quantity, p.*, p.manufacturer AS supplier,
                   p.mpn AS supplier_pn, '' as project_name
            FROM part p
            WHERE {" AND ".join(conditions)}
            ORDER BY p.id
        '''
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ─── Supplier ────────────────────────────────────────────────

def get_suppliers(search=None):
    conn = get_connection()
    if search:
        rows = conn.execute(
            "SELECT * FROM supplier WHERE name LIKE ? OR contact_person LIKE ? ORDER BY name",
            (f'%{search}%', f'%{search}%')
        ).fetchall()
    else:
        rows = conn.execute('SELECT * FROM supplier ORDER BY name').fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_supplier(supplier_id):
    conn = get_connection()
    row = conn.execute('SELECT * FROM supplier WHERE id = ?', (supplier_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def create_supplier(name, contact_person='', phone='', email='', address='', payment_terms='', rating=0, notes=''):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        'INSERT INTO supplier (name, contact_person, phone, email, address, payment_terms, rating, notes) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        (name, contact_person, phone, email, address, payment_terms, rating, notes)
    )
    conn.commit()
    sid = cursor.lastrowid
    conn.close()
    return sid


def update_supplier(supplier_id, fields):
    allowed = {'name', 'contact_person', 'phone', 'email', 'address', 'payment_terms', 'rating', 'notes'}
    updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not updates:
        return False
    updates['updated_at'] = datetime.now().isoformat()
    set_clause = ', '.join(f'{k} = ?' for k in updates)
    values = list(updates.values()) + [supplier_id]
    conn = get_connection()
    conn.execute(f'UPDATE supplier SET {set_clause} WHERE id = ?', values)
    conn.commit()
    conn.close()
    return True


def delete_supplier(supplier_id):
    conn = get_connection()
    conn.execute('DELETE FROM supplier WHERE id = ?', (supplier_id,))
    conn.commit()
    conn.close()


# ─── Purchase Order ──────────────────────────────────────────

def get_next_order_number():
    today = datetime.now().strftime('%Y%m%d')
    conn = get_connection()
    row = conn.execute(
        "SELECT order_number FROM purchase_order WHERE order_number LIKE ? ORDER BY id DESC LIMIT 1",
        (f'PO-{today}-%',)
    ).fetchone()
    conn.close()
    if row:
        seq = int(row['order_number'].split('-')[-1]) + 1
    else:
        seq = 1
    return f'PO-{today}-{seq:03d}'


PO_STATUSES = ['待审批', '已下单', '部分到货', '已完成', '已取消']


def create_po(supplier_id, project_id, items, notes='', ordered_at=None, expected_at=None):
    conn = get_connection()
    cursor = conn.cursor()
    order_number = get_next_order_number()
    total = sum((i.get('unit_price', 0) or 0) * (i.get('quantity', 0) or 0) for i in items)
    cursor.execute(
        'INSERT INTO purchase_order (order_number, supplier_id, project_id, total_amount, notes, ordered_at, expected_at) '
        'VALUES (?, ?, ?, ?, ?, ?, ?)',
        (order_number, supplier_id, project_id, total, notes, ordered_at, expected_at)
    )
    po_id = cursor.lastrowid
    for item in items:
        cursor.execute(
            'INSERT INTO purchase_order_item (po_id, material_id, part_number, description, quantity, unit_price, total_price, notes) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (po_id, item.get('material_id'), item.get('part_number', ''), item.get('description', ''),
             item.get('quantity', 1), item.get('unit_price', 0),
             (item.get('unit_price', 0) or 0) * (item.get('quantity', 0) or 1),
             item.get('notes', ''))
        )
    conn.commit()
    conn.close()
    return po_id, order_number


def get_pos(project_id=None, supplier_id=None, status=None, page=1, per_page=50):
    conn = get_connection()
    conditions = []
    params = []
    if project_id:
        conditions.append('po.project_id = ?')
        params.append(project_id)
    if supplier_id:
        conditions.append('po.supplier_id = ?')
        params.append(supplier_id)
    if status:
        conditions.append('po.status = ?')
        params.append(status)
    where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
    total = conn.execute(f'SELECT COUNT(*) FROM purchase_order po{where}', params).fetchone()[0]
    offset = (page - 1) * per_page
    rows = conn.execute(
        f'''SELECT po.*, s.name as supplier_name, p.name as project_name
            FROM purchase_order po
            LEFT JOIN supplier s ON po.supplier_id = s.id
            LEFT JOIN project p ON po.project_id = p.id
            {where}
            ORDER BY po.id DESC LIMIT ? OFFSET ?''',
        params + [per_page, offset]
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows], total


def get_po(po_id):
    conn = get_connection()
    row = conn.execute(
        '''SELECT po.*, s.name as supplier_name, p.name as project_name
           FROM purchase_order po
           LEFT JOIN supplier s ON po.supplier_id = s.id
           LEFT JOIN project p ON po.project_id = p.id
           WHERE po.id = ?''',
        (po_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_po_items(po_id):
    conn = get_connection()
    rows = conn.execute(
        'SELECT * FROM purchase_order_item WHERE po_id = ? ORDER BY id',
        (po_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_po_status(po_id, status):
    conn = get_connection()
    conn.execute(
        "UPDATE purchase_order SET status = ?, updated_at = ? WHERE id = ?",
        (status, datetime.now().isoformat(), po_id)
    )
    conn.commit()
    conn.close()


def update_po_item_received(po_item_id, received_qty):
    conn = get_connection()
    conn.execute(
        "UPDATE purchase_order_item SET received_qty = ? WHERE id = ?",
        (received_qty, po_item_id)
    )
    conn.commit()
    conn.close()


# ─── Inventory Log ────────────────────────────────────────────

INVENTORY_LOG_TYPES = ['入库', '出库', '盘点调整', '采购入库', '采购退货']


def add_inventory_log(material_id, project_id, change_qty, balance_before, balance_after, log_type='调整', reference=''):
    conn = get_connection()
    conn.execute(
        'INSERT INTO inventory_log (material_id, project_id, change_qty, balance_before, balance_after, type, reference) '
        'VALUES (?, ?, ?, ?, ?, ?, ?)',
        (material_id, project_id, change_qty, balance_before, balance_after, log_type, reference)
    )
    conn.commit()
    conn.close()


def get_inventory_logs(material_id, limit=50):
    conn = get_connection()
    rows = conn.execute(
        'SELECT * FROM inventory_log WHERE material_id = ? ORDER BY id DESC LIMIT ?',
        (material_id, limit)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ─── PLM Parts ────────────────────────────────────────────────


def plm_part_count():
    conn = get_connection()
    count = conn.execute('SELECT COUNT(*) FROM part').fetchone()[0]
    conn.close()
    return count


def get_plm_parts(search='', category='', page=1, per_page=200):
    conn = get_connection()
    conditions = []
    params = []
    if search:
        conditions.append('(mpn LIKE ? OR internal_pn LIKE ? OR part_number LIKE ? OR manufacturer LIKE ? OR description LIKE ?)')
        s = f'%{search}%'
        params.extend([s, s, s, s, s])
    if category:
        conditions.append('category = ?')
        params.append(category)
    where = 'WHERE ' + ' AND '.join(conditions) if conditions else ''
    total = conn.execute(f'SELECT COUNT(*) FROM part {where}', params).fetchone()[0]
    offset = (page - 1) * per_page
    rows = conn.execute(
        f'''SELECT p.*, p.part_number AS name, p.description AS spec,
                   p.manufacturer AS supplier, p.lifecycle_status AS status
            FROM part p {where} ORDER BY p.id LIMIT ? OFFSET ?''',
        params + [per_page, offset]
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows], total


def get_plm_part(part_id):
    conn = get_connection()
    row = conn.execute(
        '''SELECT *, part_number AS name, description AS spec,
           manufacturer AS supplier, lifecycle_status AS status
           FROM part WHERE id = ?''',
        (part_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_plm_by_mpn(mpn):
    conn = get_connection()
    row = conn.execute('SELECT * FROM part WHERE mpn = ?', (mpn,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_plm_categories():
    conn = get_connection()
    rows = conn.execute(
        'SELECT category, COUNT(*) as cnt FROM part WHERE category != "" AND category != "None" GROUP BY category ORDER BY cnt DESC'
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def sync_lifecycle_from_plm():
    """Sync part lifecycle_status: invalid/empty values reset to 工作中"""
    conn = get_connection()
    rows = conn.execute(
        "SELECT id, lifecycle_status FROM part WHERE lifecycle_status IS NULL OR lifecycle_status = ''"
    ).fetchall()
    updated = 0
    valid_statuses = set(LIFECYCLE_STATUS)
    for r in rows:
        if r['lifecycle_status'] in valid_statuses:
            continue
        conn.execute(
            'UPDATE part SET lifecycle_status = ? WHERE id = ?',
            ('工作中', r['id'])
        )
        updated += 1
    conn.commit()
    conn.close()
    return updated


def import_plm_to_db():
    """Load PLM Excel 主数据到 part 表（internal_pn/mpn 已存在则跳过）"""
    from bom_parser import PLM_PATH, load_plm
    plm = load_plm()
    if not plm:
        return 0

    conn = get_connection()
    existing = set()
    for r in conn.execute('SELECT internal_pn, mpn FROM part').fetchall():
        if r['internal_pn']:
            existing.add(r['internal_pn'])
        if r['mpn']:
            existing.add(r['mpn'])
    now = datetime.now().isoformat()
    imported = 0
    for mpn, p in plm.items():
        pn = p.get('internal_pn', '') or ''
        if mpn in existing or (pn and pn in existing):
            continue
        if pn:
            existing.add(pn)
        if mpn:
            existing.add(mpn)
        conn.execute('''
            INSERT INTO part (internal_pn, part_number, description, mpn, category,
                              manufacturer, lifecycle_status, notes, source,
                              created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'plm', ?, ?)
        ''', (
            pn,
            p.get('name', ''),
            p.get('spec', ''),
            mpn,
            p.get('category', ''),
            p.get('manufacturer', ''),
            p.get('status', '') or '工作中',
            p.get('notes', ''),
            now, now,
        ))
        imported += 1
    conn.commit()
    conn.close()
    return imported


# ─── Material Documents ────────────────────────────────────────


def get_material_documents(material_id):
    conn = get_connection()
    rows = conn.execute(
        'SELECT * FROM material_document WHERE material_id = ? ORDER BY uploaded_at DESC',
        (material_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_material_document(material_id, filename, original_name, file_size=0, file_type='', description=''):
    conn = get_connection()
    conn.execute(
        'INSERT INTO material_document (material_id, filename, original_name, file_size, file_type, description) '
        'VALUES (?, ?, ?, ?, ?, ?)',
        (material_id, filename, original_name, file_size, file_type, description)
    )
    conn.commit()
    conn.close()


def delete_material_document(doc_id):
    conn = get_connection()
    conn.execute('DELETE FROM material_document WHERE id = ?', (doc_id,))
    conn.commit()
    conn.close()


# ─── Users ─────────────────────────────────────────────────────


def ensure_admin_seeded():
    """首次启动无任何用户时创建管理员 admin 并打印随机初始密码"""
    conn = get_connection()
    count = conn.execute('SELECT COUNT(*) FROM users').fetchone()[0]
    if count == 0:
        password = secrets.token_urlsafe(12)
        conn.execute(
            'INSERT INTO users (username, password_hash, role, is_active) VALUES (?, ?, ?, 1)',
            ('admin', generate_password_hash(password), 'admin')
        )
        conn.commit()
        print(f'[material-manager] 已创建管理员账号 admin，初始密码：{password}（请登录后修改）')
    conn.close()


def create_user(username, password, role='user', email=''):
    conn = get_connection()
    try:
        cur = conn.execute(
            'INSERT INTO users (username, password_hash, role, is_active, email) VALUES (?, ?, ?, 1, ?)',
            (username, generate_password_hash(password), role, email)
        )
        conn.commit()
        return cur.lastrowid
    except sqlite3.IntegrityError:
        return None
    finally:
        conn.close()


def get_user_by_username(username):
    conn = get_connection()
    row = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_user(user_id):
    conn = get_connection()
    row = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def list_users():
    conn = get_connection()
    rows = conn.execute('SELECT * FROM users ORDER BY id').fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_user_password(user_id, new_password):
    conn = get_connection()
    conn.execute('UPDATE users SET password_hash = ? WHERE id = ?',
                 (generate_password_hash(new_password), user_id))
    conn.commit()
    conn.close()


def set_user_active(user_id, is_active):
    conn = get_connection()
    conn.execute('UPDATE users SET is_active = ? WHERE id = ?', (1 if is_active else 0, user_id))
    conn.commit()
    conn.close()


def update_user_role(user_id, role):
    """修改用户角色（user / approver / admin）。"""
    if role not in ('user', 'approver', 'admin'):
        return False
    conn = get_connection()
    conn.execute('UPDATE users SET role = ? WHERE id = ?', (role, user_id))
    conn.commit()
    conn.close()
    return True


ECR_TYPES = {'replace': '替换料', 'upgrade': 'BOM升版'}


def get_bom_line(bom_line_id):
    """取单条 BOM 行（含 part 信息），供 ECR 表单/校验用"""
    conn = get_connection()
    row = conn.execute('''
        SELECT bl.id AS bom_line_id, bl.part_id, bl.project_id, bl.item_no,
               bl.sub_item_no, bl.level, bl.rev, bl.reference, bl.quantity,
               p.part_number, p.description AS part_desc, p.internal_pn,
               pr.name AS project_name
        FROM bom_line bl
        JOIN part p ON bl.part_id = p.id
        LEFT JOIN project pr ON bl.project_id = pr.id
        WHERE bl.id = ? AND bl.is_active = 1
    ''', (bom_line_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def search_parts(q, limit=20):
    """主档物料搜索（ECR 加料/替换料选择用）"""
    conn = get_connection()
    like = f'%{q}%'
    rows = conn.execute('''
        SELECT id, part_number, internal_pn, description, category, manufacturer
        FROM part
        WHERE is_active = 1 AND (part_number LIKE ? OR internal_pn LIKE ?
                                 OR description LIKE ? OR mpn LIKE ?)
        ORDER BY id LIMIT ?
    ''', (like, like, like, like, limit)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def compute_part_impact(part_id):
    """工程变更影响分析：BOM 使用分布、库存、未到货采购量"""
    conn = get_connection()
    usage = conn.execute('''
        SELECT bl.id AS bom_line_id, bl.project_id, pr.name AS project_name,
               bl.quantity
        FROM bom_line bl
        LEFT JOIN project pr ON bl.project_id = pr.id
        WHERE bl.part_id = ? AND bl.is_active = 1
        ORDER BY bl.project_id
    ''', (part_id,)).fetchall()
    stock = conn.execute('SELECT stock_qty FROM part WHERE id = ?', (part_id,)).fetchone()
    open_po = conn.execute('''
        SELECT COALESCE(SUM(CASE WHEN i.quantity > i.received_qty
                            THEN i.quantity - i.received_qty ELSE 0 END), 0)
        FROM purchase_order_item i
        JOIN purchase_order po ON i.po_id = po.id
        WHERE i.material_id = ? AND po.status IN ('待审批', '已下单', '部分到货')
    ''', (part_id,)).fetchone()
    conn.close()
    return {
        'usage': [dict(u) for u in usage],
        'usage_count': len(usage),
        'stock_qty': stock['stock_qty'] if stock else 0,
        'open_po_qty': open_po[0],
    }


def has_pending_ecr(project_id, part_id):
    """同一 (project, part) 是否已有待审批 ECR（锁料）"""
    conn = get_connection()
    row = conn.execute(
        "SELECT 1 FROM ecr WHERE project_id = ? AND part_id = ? "
        "AND status = 'pending' LIMIT 1",
        (project_id, part_id)).fetchone()
    conn.close()
    return row is not None


def has_pending_project_ecr(project_id):
    """该项目是否已有待审批 ECR（升版/任何变更锁项目）"""
    conn = get_connection()
    row = conn.execute(
        "SELECT 1 FROM ecr WHERE project_id = ? "
        "AND status = 'pending' LIMIT 1",
        (project_id,)).fetchone()
    conn.close()
    return row is not None


def create_ecr(request_type, requested_by, part_id=None, project_id=None,
               reason='', changes_json=None):
    """创建工程变更申请。自动编号 ECR-YYYYMMDD-NNN + 影响分析。返回 ecr id。"""
    if request_type not in ECR_TYPES:
        raise ValueError(f'未知 ECR 类型: {request_type}')
    impact = compute_part_impact(part_id) if part_id else {}
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO ecr (request_type, part_id, project_id, reason, changes_json,
                         impact_json, status, requested_by)
        VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
    ''', (request_type, part_id, project_id, reason,
          json.dumps(changes_json or {}, ensure_ascii=False),
          json.dumps(impact, ensure_ascii=False), requested_by))
    ecr_id = cursor.lastrowid
    ecr_number = f"ECR-{datetime.now().strftime('%Y%m%d')}-{ecr_id:03d}"
    cursor.execute('UPDATE ecr SET ecr_number = ? WHERE id = ?', (ecr_number, ecr_id))
    conn.commit()
    conn.close()
    return ecr_id


def get_ecr(ecr_id):
    conn = get_connection()
    row = conn.execute('''
        SELECT e.*, u.username AS requested_by_name, r.username AS reviewed_by_name,
               p.part_number, p.description AS part_desc, p.internal_pn,
               pr.name AS project_name,
               (SELECT o.id FROM eco o WHERE o.ecr_id = e.id LIMIT 1) AS eco_id,
               (SELECT o.eco_number FROM eco o WHERE o.ecr_id = e.id LIMIT 1) AS eco_number,
               (SELECT o.status FROM eco o WHERE o.ecr_id = e.id LIMIT 1) AS eco_status
        FROM ecr e
        LEFT JOIN users u ON e.requested_by = u.id
        LEFT JOIN users r ON e.reviewed_by = r.id
        LEFT JOIN part p ON e.part_id = p.id
        LEFT JOIN project pr ON e.project_id = pr.id
        WHERE e.id = ?
    ''', (ecr_id,)).fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    d['changes_json'] = json.loads(d['changes_json'] or '{}')
    d['impact_json'] = json.loads(d['impact_json'] or '{}')
    return d


def list_ecrs(user_id=None, status=None, page=1, per_page=20):
    conn = get_connection()
    where, params = [], []
    if user_id is not None:
        where.append('e.requested_by = ?')
        params.append(user_id)
    if status:
        where.append('e.status = ?')
        params.append(status)
    where_sql = ('WHERE ' + ' AND '.join(where)) if where else ''
    total = conn.execute(
        f'SELECT COUNT(*) FROM ecr e {where_sql}', params).fetchone()[0]
    offset = (page - 1) * per_page
    rows = conn.execute(f'''
        SELECT e.*, u.username AS requested_by_name,
               p.part_number, pr.name AS project_name
        FROM ecr e
        LEFT JOIN users u ON e.requested_by = u.id
        LEFT JOIN part p ON e.part_id = p.id
        LEFT JOIN project pr ON e.project_id = pr.id
        {where_sql}
        ORDER BY e.id DESC LIMIT ? OFFSET ?
    ''', params + [per_page, offset]).fetchall()
    conn.close()
    return [dict(r) for r in rows], total


def review_ecr(ecr_id, approve, reviewed_by, review_comment=''):
    """审批 ECR：通过则自动生成 ECO（open，待执行）。"""
    conn = get_connection()
    ecr = conn.execute('SELECT * FROM ecr WHERE id = ?', (ecr_id,)).fetchone()
    if not ecr or ecr['status'] != 'pending':
        conn.close()
        return None
    new_status = 'approved' if approve else 'rejected'
    conn.execute(
        'UPDATE ecr SET status = ?, reviewed_by = ?, review_comment = ?, '
        'reviewed_at = CURRENT_TIMESTAMP WHERE id = ?',
        (new_status, reviewed_by, review_comment, ecr_id))
    eco_id = None
    if approve:
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO eco (ecr_id, project_id, status, action_json)
            VALUES (?, ?, 'open', ?)
        ''', (ecr_id, ecr['project_id'], ecr['changes_json']))
        eco_id = cursor.lastrowid
        eco_number = f"ECO-{datetime.now().strftime('%Y%m%d')}-{eco_id:03d}"
        cursor.execute('UPDATE eco SET eco_number = ? WHERE id = ?', (eco_number, eco_id))
    conn.commit()
    conn.close()
    return {'status': new_status, 'eco_id': eco_id}


def get_eco(eco_id):
    conn = get_connection()
    row = conn.execute('''
        SELECT o.*, e.ecr_number, e.request_type, e.reason AS ecr_reason,
               e.changes_json AS ecr_changes_json, e.impact_json,
               e.requested_by AS requester_id, u.username AS requested_by_name,
               p.part_number, p.description AS part_desc, p.internal_pn,
               pr.name AS project_name
        FROM eco o
        JOIN ecr e ON o.ecr_id = e.id
        LEFT JOIN users u ON e.requested_by = u.id
        LEFT JOIN part p ON e.part_id = p.id
        LEFT JOIN project pr ON o.project_id = pr.id
        WHERE o.id = ?
    ''', (eco_id,)).fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    d['action_json'] = json.loads(d['action_json'] or '{}')
    d['ecr_changes_json'] = json.loads(d['ecr_changes_json'] or '{}')
    d['impact_json'] = json.loads(d['impact_json'] or '{}')
    return d


def list_ecos(status=None, page=1, per_page=20):
    conn = get_connection()
    where, params = [], []
    if status:
        where.append('o.status = ?')
        params.append(status)
    where_sql = ('WHERE ' + ' AND '.join(where)) if where else ''
    total = conn.execute(
        f'SELECT COUNT(*) FROM eco o {where_sql}', params).fetchone()[0]
    offset = (page - 1) * per_page
    rows = conn.execute(f'''
        SELECT o.*, e.ecr_number, e.request_type,
               p.part_number, pr.name AS project_name
        FROM eco o
        JOIN ecr e ON o.ecr_id = e.id
        LEFT JOIN part p ON e.part_id = p.id
        LEFT JOIN project pr ON o.project_id = pr.id
        {where_sql}
        ORDER BY o.id DESC LIMIT ? OFFSET ?
    ''', params + [per_page, offset]).fetchall()
    conn.close()
    return [dict(r) for r in rows], total


def _active_snapshot(conn, project_id):
    """当前 BOM 快照（有效行，活动事务内联查询）。字段形状与 get_material_snapshot 一致"""
    rows = conn.execute(
        'SELECT p.part_number, p.description, bl.quantity, p.manufacturer, '
        'bl.reference, bl.sub_item_no, bl.level, p.category, p.mpn, '
        'p.internal_pn '
        'FROM bom_line bl JOIN part p ON bl.part_id = p.id '
        'WHERE bl.project_id = ? AND bl.is_active = 1',
        (project_id,)
    ).fetchall()
    snapshot = {}
    for r in rows:
        snapshot[r['part_number']] = {
            'description': r['description'],
            'quantity': r['quantity'],
            'supplier': r['manufacturer'],
            'reference': r['reference'],
            'sub_item_no': r['sub_item_no'],
            'level': r['level'],
            'category': r['category'],
            'supplier_pn': r['mpn'],
            'internal_pn': r['internal_pn'],
        }
    return snapshot


def get_active_bom_snapshot(project_id):
    """当前项目 BOM 有效行快照（对比预览用，独立连接）"""
    conn = get_connection()
    try:
        return _active_snapshot(conn, project_id)
    finally:
        conn.close()


def find_missing_internal_pn(diff, new_snapshot):
    """校验升版新增物料是否在服务器 part 主档存在内部料号。

    对 diff.added 的每个物料，取其 internal_pn 并到 part 表核对；
    内部料号为空或主档查不到的都视为缺失。返回缺失的 part_number 列表。
    """
    added = (diff or {}).get('added') or []
    if not added:
        return []
    conn = get_connection()
    try:
        missing = []
        for pn in added:
            ipn = (new_snapshot.get(pn, {}).get('internal_pn') or '').strip()
            if not ipn:
                missing.append(pn)
                continue
            row = conn.execute(
                'SELECT 1 FROM part WHERE internal_pn = ?', (ipn,)).fetchone()
            if not row:
                missing.append(pn)
        return missing
    finally:
        conn.close()


def find_upgrade_mismatches(diff, new_snapshot):
    """对比升版新增物料与服务器 part 主档信息是否一致。

    对 diff.added 的每个物料，用 internal_pn 匹配主档后，对比
    名称/规格/分类/供应商料号/供应商 五个字段（双方均非空才对比）。
    返回不一致列表，每项 {part_number, internal_pn, issues:[(label, 上传值, 主档值)]}。
    """
    added = (diff or {}).get('added') or []
    if not added:
        return []
    fields = [
        ('description', 'description', '规格'),
        ('category', 'category', '分类'),
        ('supplier_pn', 'mpn', '供应商料号'),
        ('supplier', 'manufacturer', '供应商'),
    ]
    conn = get_connection()
    try:
        mismatches = []
        for pn in added:
            m = new_snapshot.get(pn, {})
            ipn = (m.get('internal_pn') or '').strip()
            if not ipn:
                continue
            row = conn.execute(
                'SELECT * FROM part WHERE internal_pn = ?', (ipn,)).fetchone()
            if not row:
                continue
            issues = []
            uploaded_name = pn.strip()
            db_name = (row['part_number'] or '').strip()
            if uploaded_name and db_name and uploaded_name != db_name:
                issues.append(('名称', uploaded_name, db_name))
            for up_field, db_field, label in fields:
                up_val = (m.get(up_field) or '').strip()
                db_val = (row[db_field] or '').strip()
                if up_val and db_val and up_val != db_val:
                    issues.append((label, up_val, db_val))
            if issues:
                mismatches.append({
                    'part_number': pn,
                    'internal_pn': ipn,
                    'issues': issues,
                })
        return mismatches
    finally:
        conn.close()


def execute_eco(eco_id):
    """执行 ECO：按 ECR 类型把变更应用到 bom_line（事务级）。

    replace → 换绑 part_id；upgrade → 整 BOM 升版替换。
    """
    conn = get_connection()
    try:
        conn.execute('BEGIN IMMEDIATE')
        eco = conn.execute('SELECT * FROM eco WHERE id = ?', (eco_id,)).fetchone()
        if not eco or eco['status'] != 'open':
            conn.execute('ROLLBACK')
            return {'status': 'invalid', 'detail': 'ECO 不存在或不可执行'}
        ecr = conn.execute(
            'SELECT * FROM ecr WHERE id = ?', (eco['ecr_id'],)).fetchone()
        changes = json.loads(ecr['changes_json'] or '{}')
        rt = ecr['request_type']
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        detail = ''

        if rt == 'replace':
            n = conn.execute(
                'UPDATE bom_line SET part_id = ?, updated_at = ? '
                'WHERE id = ? AND is_active = 1',
                (changes.get('new_part_id'), now,
                 changes.get('bom_line_id'))).rowcount
            if not n:
                conn.execute('ROLLBACK')
                return {'status': 'invalid', 'detail': 'BOM 行不存在或已停用'}
            detail = 'BOM 行已替换物料'

        elif rt == 'upgrade':
            materials = changes.get('materials') or []
            if not materials:
                conn.execute('ROLLBACK')
                return {'status': 'invalid', 'detail': '升版数据缺失，无可导入物料'}
            project_id = ecr['project_id']

            # 1) 保存现有采购/主档数据（按 part_number），升版后恢复；同时记录
            #    旧 BOM 行 part_id 供无 internal_pn（MEC）的新行复用，保持主档连续
            existing_rows = conn.execute(
                'SELECT p.id AS part_id, p.part_number, p.procurement_status, p.stock_qty, '
                'p.unit_price, p.total_price, p.lead_time_days, p.moq, p.lifecycle_status, '
                'p.alternative_parts, p.notes, p.datasheet_link, p.internal_pn, p.unit '
                'FROM bom_line bl JOIN part p ON bl.part_id = p.id '
                'WHERE bl.project_id = ? AND bl.is_active = 1',
                (project_id,)
            ).fetchall()
            existing_data = {r['part_number']: dict(r) for r in existing_rows}
            existing_part_ids = {r['part_number']: r['part_id'] for r in existing_rows}
            old_snapshot = _active_snapshot(conn, project_id)

            # 2) 全量替换 BOM 行（批次应用全部变更）
            conn.execute('DELETE FROM bom_line WHERE project_id = ?', (project_id,))
            for m in materials:
                pn = m.get('internal_pn', '') or None
                part_id = None
                if pn:
                    row = conn.execute(
                        'SELECT id FROM part WHERE internal_pn = ?', (pn,)).fetchone()
                    if row:
                        part_id = row['id']
                if part_id is None:
                    mpn = m.get('part_number', '')
                    if mpn and mpn in existing_part_ids:
                        part_id = existing_part_ids[mpn]
                if part_id is None:
                    cur = conn.cursor()
                    cur.execute('''
                        INSERT INTO part (internal_pn, part_number, description, category,
                                          manufacturer, unit, lifecycle_status, source)
                        VALUES (?, ?, ?, ?, ?, ?, '工作中', 'material-bom')
                    ''', (
                        pn,
                        m.get('part_number', ''),
                        m.get('description', ''),
                        m.get('category', ''),
                        m.get('supplier', ''),
                        m.get('unit', 'PCS'),
                    ))
                    part_id = cur.lastrowid
                conn.execute('''
                    INSERT INTO bom_line (
                        part_id, project_id, item_no, quantity, reference,
                        sub_item_no, level, rev, is_active
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
                ''', (
                    part_id,
                    project_id,
                    m.get('item_no', ''),
                    int(m.get('quantity', 0) or 0),
                    m.get('reference', ''),
                    m.get('sub_item_no', ''),
                    m.get('level', ''),
                    m.get('rev', ''),
                ))

            # 3) 恢复采购数据（按 part_number 匹配，仅本项目 BOM 行）
            for m in materials:
                mpn = m.get('part_number', '')
                if not mpn or mpn not in existing_data:
                    continue
                ed = existing_data[mpn]
                conn.execute('''
                    UPDATE part SET procurement_status = ?, stock_qty = ?, unit_price = ?,
                           total_price = ?, lead_time_days = ?, moq = ?,
                           lifecycle_status = ?, alternative_parts = ?, notes = ?,
                           datasheet_link = ?, internal_pn = ?, unit = ?,
                           updated_at = ?
                    WHERE id IN (
                        SELECT p.id FROM bom_line bl JOIN part p ON bl.part_id = p.id
                        WHERE bl.project_id = ? AND p.part_number = ? AND bl.is_active = 1
                    )
                ''', (ed['procurement_status'], ed['stock_qty'], ed['unit_price'],
                      ed['total_price'], ed['lead_time_days'], ed['moq'],
                      ed['lifecycle_status'], ed['alternative_parts'], ed['notes'],
                      ed['datasheet_link'], ed['internal_pn'], ed['unit'],
                      datetime.now().isoformat(), project_id, mpn))

            # 4) 计算 diff + 写入新版本
            new_snapshot = _active_snapshot(conn, project_id)
            diff_result = diff_material_snapshots(old_snapshot, new_snapshot)
            latest_ver = conn.execute(
                'SELECT COALESCE(MAX(version_number), 0) AS v FROM bom_version '
                'WHERE project_id = ?', (project_id,)).fetchone()['v']
            new_ver = latest_ver + 1
            conn.execute(
                'INSERT INTO bom_version (project_id, version_number, file_name, '
                'material_count, changes_json) VALUES (?, ?, ?, ?, ?)',
                (project_id, new_ver, changes.get('file_name', ''),
                 len(materials), json.dumps(diff_result, ensure_ascii=False)))
            detail = (f'BOM 升版完成 V{new_ver}: 新增 {diff_result["added_count"]}，'
                      f'移除 {diff_result["removed_count"]}，修改 {diff_result["modified_count"]}')

        conn.execute("UPDATE eco SET status = 'executed' WHERE id = ?", (eco_id,))
        conn.execute('COMMIT')
        return {'status': 'executed', 'detail': detail}
    except Exception:
        conn.execute('ROLLBACK')
        raise
    finally:
        conn.close()


def cancel_eco(eco_id):
    """作废 ECO（仅 open 状态可作废，不应用任何变更）"""
    conn = get_connection()
    eco = conn.execute('SELECT * FROM eco WHERE id = ?', (eco_id,)).fetchone()
    if not eco or eco['status'] != 'open':
        conn.close()
        return False
    conn.execute("UPDATE eco SET status = 'cancelled' WHERE id = ?", (eco_id,))
    conn.commit()
    conn.close()
    return True


AVL_STATUSES = ['合格', '考察中', '停用']


def sync_suppliers_from_manufacturers():
    """把主档 part.manufacturer 去重后灌入 supplier 表（幂等，name 唯一）。返回新灌入数。"""
    conn = get_connection()
    before = conn.execute('SELECT COUNT(*) FROM supplier').fetchone()[0]
    conn.execute('''
        INSERT OR IGNORE INTO supplier (name)
        SELECT DISTINCT manufacturer FROM part
        WHERE is_active = 1 AND manufacturer != ''
    ''')
    conn.commit()
    after = conn.execute('SELECT COUNT(*) FROM supplier').fetchone()[0]
    conn.close()
    return after - before


def get_part_avl(part_id):
    """part 的合格供应商列表（优选在前）"""
    conn = get_connection()
    rows = conn.execute('''
        SELECT a.id, a.part_id, a.supplier_id, a.supplier_pn, a.is_preferred,
               a.status, s.name AS supplier_name, s.rating
        FROM avl a
        LEFT JOIN supplier s ON a.supplier_id = s.id
        WHERE a.part_id = ?
        ORDER BY a.is_preferred DESC, s.name
    ''', (part_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_preferred_supplier(part_id):
    """part 的优选供应商（无则 None）"""
    conn = get_connection()
    row = conn.execute('''
        SELECT a.id, a.supplier_id, a.supplier_pn, s.name AS supplier_name
        FROM avl a
        LEFT JOIN supplier s ON a.supplier_id = s.id
        WHERE a.part_id = ? AND a.is_preferred = 1
        LIMIT 1
    ''', (part_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def add_avl(part_id, supplier_id, supplier_pn='', is_preferred=False, status='合格'):
    """加入 AVL。同 (part, supplier) 只允许一条；设优选时取消同 part 其他优选。"""
    if status not in AVL_STATUSES:
        status = '合格'
    conn = get_connection()
    dup = conn.execute(
        'SELECT 1 FROM avl WHERE part_id = ? AND supplier_id = ?',
        (part_id, supplier_id)).fetchone()
    if dup:
        conn.close()
        return None
    if is_preferred:
        conn.execute('UPDATE avl SET is_preferred = 0 WHERE part_id = ?', (part_id,))
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO avl (part_id, supplier_id, supplier_pn, is_preferred, status)
        VALUES (?, ?, ?, ?, ?)
    ''', (part_id, supplier_id, supplier_pn, 1 if is_preferred else 0, status))
    conn.commit()
    avl_id = cursor.lastrowid
    conn.close()
    return avl_id


def remove_avl(avl_id):
    conn = get_connection()
    conn.execute('DELETE FROM avl WHERE id = ?', (avl_id,))
    conn.commit()
    conn.close()


def set_avl_preferred(avl_id):
    """设为优选（同 part 唯一优选）"""
    conn = get_connection()
    avl = conn.execute('SELECT part_id FROM avl WHERE id = ?', (avl_id,)).fetchone()
    if not avl:
        conn.close()
        return False
    conn.execute('UPDATE avl SET is_preferred = 0 WHERE part_id = ?', (avl['part_id'],))
    conn.execute('UPDATE avl SET is_preferred = 1 WHERE id = ?', (avl_id,))
    conn.commit()
    conn.close()
    return True
