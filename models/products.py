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
        log_audit(conn, user_id, 'product_bom', actual_product_id, 'delete_line', {
            'line_id': line_id,
            'child_part_id': child_part_id,
        })
