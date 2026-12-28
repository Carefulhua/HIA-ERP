"""产品与自定义 BOM 行模型。

产品为 part 表中 item_type IN ('成品', '半成品') 的行；BOM 表头/行独立存于
product_bom / product_bom_line。手工维护行时 BOM 来源固定为 custom。
"""

import math
import sqlite3
from typing import Any

import naming_rules

from .audit import log_audit, record_audit
from .core import create_material, generate_internal_pn
from .db import get_connection, transaction

PRODUCT_ITEM_TYPES = ('成品', '半成品')
_PRODUCT_TYPE_PLACEHOLDERS = ', '.join('?' for _ in PRODUCT_ITEM_TYPES)
_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1


def _out_of_range_int(value: Any) -> bool:
    """True only for Python ints outside SQLite's signed 64-bit range."""
    return isinstance(value, int) and not (
        _SQLITE_INT_MIN <= value <= _SQLITE_INT_MAX
    )

__all__ = [
    'PRODUCT_ITEM_TYPES',
    'get_products',
    'get_product',
    'create_product',
    'get_product_bom',
    'get_product_bom_lines',
    'resolve_part_identifier',
    'add_product_bom_line',
    'delete_product_bom_line',
    'expand_product_bom',
    'expand_product_bom_on_conn',
    'preview_project_bom_sync',
    'apply_project_bom_sync',
]


def get_products(search: str = '', item_type: str | None = None) -> list[dict[str, Any]]:
    """产品列表（成品/半成品），含 BOM 来源与行数；按 id 倒序。"""
    conditions = [f'p.item_type IN ({_PRODUCT_TYPE_PLACEHOLDERS})']
    params: list[Any] = list(PRODUCT_ITEM_TYPES)
    if item_type:
        conditions.append('p.item_type = ?')
        params.append(item_type)
    search_text = (search or '').strip()
    if search_text:
        like = f'%{search_text}%'
        conditions.append(
            "(LOWER(COALESCE(p.internal_pn, '')) LIKE LOWER(?) "
            "OR LOWER(COALESCE(p.part_number, '')) LIKE LOWER(?) "
            "OR LOWER(COALESCE(p.description, '')) LIKE LOWER(?))"
        )
        params.extend([like, like, like])
    conn = get_connection()
    try:
        rows = conn.execute(
            f'''
            SELECT p.*, pb.source_type AS bom_source_type,
                   (SELECT COUNT(*) FROM product_bom_line pl
                    WHERE pl.product_part_id = p.id) AS bom_line_count
            FROM part p
            LEFT JOIN product_bom pb ON pb.product_part_id = p.id
            WHERE {' AND '.join(conditions)}
            ORDER BY p.id DESC
            ''',
            params,
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def get_product(product_part_id: int) -> dict[str, Any] | None:
    """按 id 取产品主档；不存在或非成品/半成品返回 None。"""
    if _out_of_range_int(product_part_id):
        return None
    conn = get_connection()
    try:
        row = conn.execute(
            f'SELECT * FROM part WHERE id = ? AND item_type IN ({_PRODUCT_TYPE_PLACEHOLDERS})',
            (product_part_id, *PRODUCT_ITEM_TYPES),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def create_product(category: str, part_number: str, description: str = '',
                   unit: str = 'PCS', notes: str = '',
                   created_by: int | None = None) -> int:
    """创建成品/半成品：校验分类类型，由命名规则自动取内部料号并写审计。"""
    clean_part_number = (part_number or '').strip()
    if not clean_part_number:
        raise ValueError('名称不能为空')

    conn = get_connection()
    try:
        category_row = conn.execute(
            'SELECT big_name FROM category WHERE mid_name = ?', (category,)
        ).fetchone()
    finally:
        conn.close()
    if not category_row:
        raise ValueError('分类不存在')
    item_type = naming_rules.item_type_for_big_name(category_row['big_name'])
    if item_type not in PRODUCT_ITEM_TYPES:
        raise ValueError('只能创建成品或半成品')

    internal_pn = generate_internal_pn(category)
    if not internal_pn:
        raise ValueError('分类未配置取号规则')

    fields: dict[str, Any] = {
        'part_number': clean_part_number,
        'description': (description or '').strip() or clean_part_number,
        'unit': unit,
        'notes': notes,
        'item_type': item_type,
        'approval_status': 'approved',
        'category': category,
        'internal_pn': internal_pn,
        'created_by': created_by,
    }
    try:
        pid = create_material(None, fields)
    except sqlite3.IntegrityError as exc:
        raise ValueError('内部料号冲突，请重试') from exc
    record_audit(created_by, 'part', pid, 'create', {'item_type': item_type})
    return pid


def get_product_bom(product_part_id: int) -> dict[str, Any] | None:
    """取产品 BOM 表头；未维护返回 None。"""
    if _out_of_range_int(product_part_id):
        return None
    conn = get_connection()
    try:
        row = conn.execute(
            'SELECT * FROM product_bom WHERE product_part_id = ?',
            (product_part_id,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def get_product_bom_lines(product_part_id: int) -> list[dict[str, Any]]:
    """取产品 BOM 行（join 子件主档字段），按 sort_order, id 排序。"""
    if _out_of_range_int(product_part_id):
        return []
    conn = get_connection()
    try:
        rows = conn.execute(
            '''
            SELECT l.id, l.product_part_id, l.child_part_id, l.qty, l.loss_rate,
                   l.notes, l.sort_order, l.source_bom_line_id,
                   p.part_number, p.internal_pn, p.description, p.unit, p.item_type
            FROM product_bom_line l
            JOIN part p ON p.id = l.child_part_id
            WHERE l.product_part_id = ?
            ORDER BY l.sort_order, l.id
            ''',
            (product_part_id,),
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def _resolve_part_identifier(conn, identifier: str | None) -> dict[str, Any] | None:
    """按内部料号优先、料号其次解析物料主档（调用方连接内）。"""
    if identifier is None:
        return None
    text = str(identifier).strip()
    if not text:
        return None
    row = conn.execute(
        'SELECT * FROM part WHERE internal_pn = ?', (text,)
    ).fetchone()
    if row:
        return dict(row)
    rows = conn.execute(
        'SELECT * FROM part WHERE part_number = ? ORDER BY id', (text,)
    ).fetchall()
    if len(rows) > 1:
        raise ValueError(f'料号 {text} 匹配到多个物料主档，请使用内部料号')
    return dict(rows[0]) if rows else None


def resolve_part_identifier(identifier: str | None) -> dict[str, Any] | None:
    """按内部料号或料号解析物料主档；空/无匹配返回 None，料号重名报错。"""
    conn = get_connection()
    try:
        return _resolve_part_identifier(conn, identifier)
    finally:
        conn.close()


def _parse_finite_number(value: Any, error_message: str) -> float:
    if isinstance(value, bool) or value is None:
        raise ValueError(error_message)
    if isinstance(value, (int, float)):
        result = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(error_message)
        try:
            result = float(text)
        except ValueError as exc:
            raise ValueError(error_message) from exc
    else:
        raise ValueError(error_message)
    if not math.isfinite(result):
        raise ValueError(error_message)
    return result


def _would_create_cycle(conn, child_part_id: int, product_part_id: int) -> bool:
    """从子件沿 product_bom_line 向下搜索，若能到达产品则添加会成环。"""
    stack = [child_part_id]
    visited: set[int] = set()
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        rows = conn.execute(
            'SELECT child_part_id FROM product_bom_line WHERE product_part_id = ?',
            (current,),
        ).fetchall()
        for row in rows:
            child_id = row['child_part_id']
            if child_id == product_part_id:
                return True
            if child_id not in visited:
                stack.append(child_id)
    return False


def add_product_bom_line(product_part_id: int, child_identifier: str,
                         qty: float | str = 1.0,
                         loss_rate: float | str = 0.0, notes: str = '',
                         user_id: int | None = None) -> int:
    """给产品添加自定义 BOM 行（整体事务），返回新行 id。"""
    if _out_of_range_int(product_part_id):
        raise ValueError('产品不存在或不是成品/半成品')
    with transaction() as conn:
        product = conn.execute(
            'SELECT id, item_type FROM part WHERE id = ?', (product_part_id,)
        ).fetchone()
        if not product or product['item_type'] not in PRODUCT_ITEM_TYPES:
            raise ValueError('产品不存在或不是成品/半成品')

        qty_value = _parse_finite_number(qty, '用量必须是大于 0 的数字')
        if qty_value <= 0:
            raise ValueError('用量必须是大于 0 的数字')
        loss_value = _parse_finite_number(loss_rate, '损耗率必须是 0 到 1 之间的数字')
        if not 0 <= loss_value <= 1:
            raise ValueError('损耗率必须是 0 到 1 之间的数字')

        child = _resolve_part_identifier(conn, child_identifier)
        if child is None:
            raise ValueError('子件料号不存在')
        child_part_id = int(child['id'])
        if child_part_id == product_part_id:
            raise ValueError('BOM 不能包含产品自身')
        existing = conn.execute(
            'SELECT 1 FROM product_bom_line WHERE product_part_id = ? AND child_part_id = ?',
            (product_part_id, child_part_id),
        ).fetchone()
        if existing:
            raise ValueError('该子件已存在')
        if _would_create_cycle(conn, child_part_id, product_part_id):
            raise ValueError('BOM 存在循环引用，不能添加该子件')

        header = conn.execute(
            'SELECT id FROM product_bom WHERE product_part_id = ?',
            (product_part_id,),
        ).fetchone()
        if header:
            conn.execute(
                "UPDATE product_bom SET source_type = 'custom', project_id = NULL, "
                'updated_by = ?, updated_at = CURRENT_TIMESTAMP '
                'WHERE product_part_id = ?',
                (user_id, product_part_id),
            )
        else:
            conn.execute(
                "INSERT INTO product_bom (product_part_id, source_type, project_id, "
                "updated_by, updated_at) "
                "VALUES (?, 'custom', NULL, ?, CURRENT_TIMESTAMP)",
                (product_part_id, user_id),
            )

        sort_order = conn.execute(
            'SELECT COALESCE(MAX(sort_order), 0) + 1 FROM product_bom_line '
            'WHERE product_part_id = ?',
            (product_part_id,),
        ).fetchone()[0]
        cursor = conn.execute(
            'INSERT INTO product_bom_line (product_part_id, child_part_id, qty, '
            'loss_rate, notes, sort_order) VALUES (?, ?, ?, ?, ?, ?)',
            (product_part_id, child_part_id, qty_value, loss_value,
             notes if notes is not None else '', sort_order),
        )
        line_id = int(cursor.lastrowid)
        log_audit(conn, user_id, 'product_bom', product_part_id, 'add_line', {
            'line_id': line_id,
            'child_part_id': child_part_id,
            'internal_pn': child['internal_pn'],
            'part_number': child['part_number'],
            'qty': qty_value,
            'loss_rate': loss_value,
            'source_type': 'custom',
        })
        return line_id


def delete_product_bom_line(line_id: int, product_part_id: int | None = None,
                            user_id: int | None = None) -> None:
    """删除产品 BOM 行；删空时移除表头并写审计。"""
    if _out_of_range_int(line_id):
        raise ValueError('BOM 行不存在')
    if _out_of_range_int(product_part_id):
        raise ValueError('BOM 行不存在或不属于该产品')
    with transaction() as conn:
        row = conn.execute(
            'SELECT id, product_part_id, child_part_id FROM product_bom_line WHERE id = ?',
            (line_id,),
        ).fetchone()
        if not row:
            raise ValueError('BOM 行不存在')
        if product_part_id is not None and row['product_part_id'] != product_part_id:
            raise ValueError('BOM 行不存在或不属于该产品')
        actual_product_id = int(row['product_part_id'])
        child_part_id = int(row['child_part_id'])
        conn.execute('DELETE FROM product_bom_line WHERE id = ?', (line_id,))
        remaining = conn.execute(
            'SELECT COUNT(*) FROM product_bom_line WHERE product_part_id = ?',
            (actual_product_id,),
        ).fetchone()[0]
        if remaining == 0:
            conn.execute(
                'DELETE FROM product_bom WHERE product_part_id = ?',
                (actual_product_id,),
            )
        else:
            conn.execute(
                "UPDATE product_bom SET source_type = 'custom', project_id = NULL, "
                'updated_by = COALESCE(?, updated_by), '
                'updated_at = CURRENT_TIMESTAMP WHERE product_part_id = ?',
                (user_id, actual_product_id),
            )
        log_audit(conn, user_id, 'product_bom', actual_product_id, 'delete_line', {
            'line_id': line_id,
            'child_part_id': child_part_id,
        })


def expand_product_bom_on_conn(conn, product_part_id: int,
                             qty: float = 1.0) -> list[dict[str, Any]]:
    """在调用方连接内展开产品多层 BOM，返回按 part_id 聚合的叶子用量（含损耗）。"""
    qty_value = _parse_finite_number(qty, '用量必须是大于 0 的数字')
    if qty_value <= 0:
        raise ValueError('用量必须是大于 0 的数字')
    if _out_of_range_int(product_part_id):
        raise ValueError('产品不存在或不是成品/半成品')

    product = conn.execute(
        f'SELECT id FROM part WHERE id = ? AND item_type IN ({_PRODUCT_TYPE_PLACEHOLDERS})',
        (product_part_id, *PRODUCT_ITEM_TYPES),
    ).fetchone()
    if not product:
        raise ValueError('产品不存在或不是成品/半成品')

    def has_bom_lines(pid: int) -> bool:
        return conn.execute(
            'SELECT 1 FROM product_bom_line WHERE product_part_id = ? LIMIT 1',
            (pid,),
        ).fetchone() is not None

    def fetch_leaf_part(pid: int) -> dict[str, Any]:
        row = conn.execute(
            'SELECT id, internal_pn, part_number, description, unit, item_type '
            'FROM part WHERE id = ?',
            (pid,),
        ).fetchone()
        return dict(row)

    if not has_bom_lines(product_part_id):
        return []

    totals: dict[int, float] = {}
    leaf_parts: dict[int, dict[str, Any]] = {}

    def walk(pid: int, need: float, depth: int, path: tuple[int, ...]) -> None:
        lines = conn.execute(
            'SELECT child_part_id, qty, loss_rate FROM product_bom_line '
            'WHERE product_part_id = ? ORDER BY sort_order, id',
            (pid,),
        ).fetchall()
        for line in lines:
            child_id = int(line['child_part_id'])
            if child_id in path:
                raise ValueError('BOM 存在循环引用')
            child_depth = depth + 1
            if child_depth > 20:
                raise ValueError('BOM 层级超过 20 层')
            child_need = need * float(line['qty']) * (1 + float(line['loss_rate']))
            if has_bom_lines(child_id):
                walk(child_id, child_need, child_depth, path + (child_id,))
            else:
                if child_id not in leaf_parts:
                    leaf_parts[child_id] = fetch_leaf_part(child_id)
                totals[child_id] = totals.get(child_id, 0.0) + child_need

    walk(product_part_id, qty_value, 0, (int(product_part_id),))
    result: list[dict[str, Any]] = []
    for child_id in sorted(totals):
        part = leaf_parts[child_id]
        result.append({
            'part_id': child_id,
            'internal_pn': part['internal_pn'],
            'part_number': part['part_number'],
            'description': part['description'],
            'unit': part['unit'],
            'item_type': part['item_type'],
            'qty': totals[child_id],
        })
    return result


def expand_product_bom(product_part_id: int, qty: float = 1.0) -> list[dict[str, Any]]:
    """展开产品多层 BOM，返回按 part_id 聚合的叶子用量（含损耗）。"""
    conn = get_connection()
    try:
        return expand_product_bom_on_conn(conn, product_part_id, qty)
    finally:
        conn.close()

def _part_meta(row: Any, part_id: int) -> dict[str, Any]:
    return {
        'product_part_id': int(part_id),
        'internal_pn': row['internal_pn'],
        'part_number': row['part_number'],
        'description': row['description'],
        'item_type': row['item_type'],
    }


def _preview_project_bom_sync(conn, project_id: int,
                              product_part_id: int) -> dict[str, Any]:
    """在调用方连接内预览项目 BOM 同步计划（不写库）。"""
    if _out_of_range_int(project_id):
        raise ValueError('项目不存在')
    if _out_of_range_int(product_part_id):
        raise ValueError('产品不存在或不是成品/半成品')
    project = conn.execute(
        'SELECT id, name FROM project WHERE id = ?', (project_id,)
    ).fetchone()
    if not project:
        raise ValueError('项目不存在')

    product = conn.execute(
        f'SELECT id, internal_pn, part_number, description, item_type '
        f'FROM part WHERE id = ? AND item_type IN ({_PRODUCT_TYPE_PLACEHOLDERS})',
        (product_part_id, *PRODUCT_ITEM_TYPES),
    ).fetchone()
    if not product:
        raise ValueError('产品不存在或不是成品/半成品')

    preview: dict[str, Any] = {
        'project_id': project_id,
        'project_name': project['name'],
        'product_part_id': product_part_id,
        'target_custom': False,
        'target_blocked_reason': '',
        'groups': [],
        'indent_jumps': [],
        'skip_custom': [],
    }

    target_header = conn.execute(
        'SELECT source_type FROM product_bom WHERE product_part_id = ?',
        (product_part_id,),
    ).fetchone()
    if target_header and target_header['source_type'] == 'custom':
        preview['target_custom'] = True
        preview['target_blocked_reason'] = '该生产 BOM 为自定义来源，不能从工程 BOM 同步'
        return preview

    rows = conn.execute(
        '''
        SELECT bl.id AS bom_line_id, bl.level, bl.quantity,
               p.id AS part_id, p.internal_pn, p.part_number, p.description,
               p.unit, p.item_type
        FROM bom_line bl
        JOIN part p ON p.id = bl.part_id
        WHERE bl.project_id = ? AND bl.is_active = 1
        ORDER BY bl.id
        ''',
        (project_id,),
    ).fetchall()

    group_meta: dict[int, dict[str, Any]] = {}
    group_lines: dict[int, dict[int, dict[str, Any]]] = {}

    def ensure_group(meta: dict[str, Any]) -> int:
        gid = meta['product_part_id']
        if gid not in group_meta:
            group_meta[gid] = meta
            group_lines[gid] = {}
        return gid

    stack: list[tuple[int, dict[str, Any]]] = [
        (0, _part_meta(product, int(product_part_id)))
    ]
    indent_jumps: list[dict[str, Any]] = []

    for row in rows:
        level_text = (row['level'] or '').strip()
        if level_text == '0':
            if int(row['part_id']) != int(product_part_id):
                raise ValueError('工程 BOM 根物料与产品不一致')
            continue

        depth = len(level_text) - len(level_text.lstrip('.'))
        while stack and stack[-1][0] >= depth:
            stack.pop()
        if not stack:
            raise ValueError('工程 BOM 层级无法匹配父产品')
        parent_depth, parent_meta = stack[-1]
        parent_gid = ensure_group(parent_meta)

        if depth > parent_depth + 1:
            indent_jumps.append({
                'bom_line_id': int(row['bom_line_id']),
                'part_number': row['part_number'],
                'parent_part_number': parent_meta['part_number'],
                'level': level_text,
                'message': (
                    f"缩进跳跃：{row['part_number']}（层级 {level_text}）"
                    f"挂到父项 {parent_meta['part_number']}"
                ),
            })

        child_id = int(row['part_id'])
        child_meta = _part_meta(row, child_id)
        lines_map = group_lines[parent_gid]
        if child_id in lines_map:
            lines_map[child_id]['qty'] += float(row['quantity'])
            lines_map[child_id]['merged_count'] += 1
        else:
            lines_map[child_id] = {
                'child_part_id': child_id,
                'internal_pn': row['internal_pn'],
                'part_number': row['part_number'],
                'description': row['description'],
                'unit': row['unit'],
                'item_type': row['item_type'],
                'qty': float(row['quantity']),
                'merged_count': 1,
                'source_bom_line_id': int(row['bom_line_id']),
                'sort_order': len(lines_map) + 1,
            }

        if row['item_type'] in PRODUCT_ITEM_TYPES:
            ensure_group(child_meta)
            stack.append((depth, child_meta))

    groups: list[dict[str, Any]] = []
    skip_custom: list[dict[str, Any]] = []
    for gid, meta in group_meta.items():
        header = conn.execute(
            'SELECT source_type FROM product_bom WHERE product_part_id = ?',
            (gid,),
        ).fetchone()
        if header and header['source_type'] == 'custom':
            skip_custom.append({
                'product_part_id': gid,
                'part_number': meta['part_number'],
                'description': meta['description'],
            })
            continue
        groups.append({**meta, 'lines': list(group_lines[gid].values())})

    preview['groups'] = groups
    preview['indent_jumps'] = indent_jumps
    preview['skip_custom'] = skip_custom
    return preview


def preview_project_bom_sync(project_id: int, product_part_id: int) -> dict[str, Any]:
    """预览从项目 BOM 同步到产品 BOM 的分组与合并结果（不写库）。"""
    conn = get_connection()
    try:
        return _preview_project_bom_sync(conn, project_id, product_part_id)
    finally:
        conn.close()


def apply_project_bom_sync(project_id: int, product_part_id: int,
                           user_id: int | None = None) -> dict[str, Any]:
    """将项目 BOM 显式快照同步到产品 BOM（单事务；跳过 custom 产品）。"""
    with transaction() as conn:
        preview = _preview_project_bom_sync(conn, project_id, product_part_id)
        if preview['target_custom']:
            raise ValueError(preview['target_blocked_reason'])
        groups = preview['groups']
        if not groups:
            raise ValueError('没有可同步的 BOM 行')

        product_part_ids: list[int] = []
        line_count = 0
        for group in groups:
            gid = group['product_part_id']
            product_part_ids.append(gid)
            existing = conn.execute(
                'SELECT id FROM product_bom WHERE product_part_id = ?', (gid,)
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE product_bom SET source_type = 'project', project_id = ?, "
                    'updated_by = ?, updated_at = CURRENT_TIMESTAMP '
                    'WHERE product_part_id = ?',
                    (project_id, user_id, gid),
                )
            else:
                conn.execute(
                    "INSERT INTO product_bom (product_part_id, source_type, project_id, "
                    'updated_by, updated_at) '
                    "VALUES (?, 'project', ?, ?, CURRENT_TIMESTAMP)",
                    (gid, project_id, user_id),
                )
            conn.execute(
                'DELETE FROM product_bom_line WHERE product_part_id = ?', (gid,)
            )
            for line in group['lines']:
                conn.execute(
                    'INSERT INTO product_bom_line (product_part_id, child_part_id, qty, '
                    'loss_rate, notes, sort_order, source_bom_line_id) '
                    "VALUES (?, ?, ?, 0, '', ?, ?)",
                    (gid, line['child_part_id'], line['qty'], line['sort_order'],
                     line['source_bom_line_id']),
                )
                line_count += 1

        group_count = len(groups)
        log_audit(conn, user_id, 'product_bom', product_part_id, 'sync_project', {
            'project_id': project_id,
            'product_part_ids': product_part_ids,
            'group_count': group_count,
            'line_count': line_count,
        })
        result = dict(preview)
        result['group_count'] = group_count
        result['line_count'] = line_count
        result['product_part_ids'] = product_part_ids
        return result
