"""缺口分组与采购订单草稿模型。"""

import math
from typing import Any

from .db import get_connection, transaction
from .demand import _get_shortages, _parse_id
from .purchasing import _create_po

UNSPECIFIED_GROUP_KEY = 'unspecified'

__all__ = [
    'UNSPECIFIED_GROUP_KEY',
    'get_shortage_po_draft',
    'create_shortage_po_drafts',
    'get_outsourcing_draft_candidate',
]

_OUTSOURCING_DRAFT_ALLOWED_STATUSES = ('已确认', '生产中', '部分发货')


def get_outsourcing_draft_candidate(order_line_id) -> dict[str, Any]:
    """校验订单行并返回计划页委外单草稿预填信息（只读）。"""
    parsed_id = _parse_id(order_line_id)
    if parsed_id is None:
        raise ValueError('订单行不存在')
    conn = get_connection()
    try:
        row = conn.execute('''
            SELECT l.id AS order_line_id, l.order_id, l.product_part_id,
                   l.qty, l.shipped_qty,
                   COALESCE(NULLIF(TRIM(l.due_date), ''), so.due_date, '') AS due_date,
                   so.order_no, so.status AS order_status,
                   c.name AS customer_name,
                   p.part_number AS product_part_number,
                   p.internal_pn AS product_internal_pn,
                   p.description AS product_description,
                   p.item_type AS product_item_type
            FROM sales_order_line l
            JOIN sales_order so ON so.id = l.order_id
            LEFT JOIN customer c ON c.id = so.customer_id
            JOIN part p ON p.id = l.product_part_id
            WHERE l.id = ?
        ''', (parsed_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise ValueError('订单行不存在')
    data = dict(row)
    status = data['order_status']
    if status not in _OUTSOURCING_DRAFT_ALLOWED_STATUSES:
        raise ValueError(f'当前订单状态 {status} 不可生成委外加工单')
    qty = float(data['qty']) - float(data['shipped_qty'])
    if qty <= 1e-9:
        raise ValueError('订单行已无待生产数量')
    data['qty'] = qty
    return data


def _suggest_supplier_id(conn, part_id: int) -> int | None:
    row = conn.execute(
        '''
        SELECT supplier_id FROM avl
        WHERE part_id = ? AND status = '合格'
        ORDER BY is_preferred DESC, id ASC
        LIMIT 1
        ''',
        (part_id,),
    ).fetchone()
    if row:
        return int(row['supplier_id'])
    row = conn.execute(
        '''
        SELECT po.supplier_id
        FROM purchase_order_item i
        JOIN purchase_order po ON po.id = i.po_id
        WHERE i.material_id = ? AND po.status != '已取消'
        ORDER BY po.id DESC, i.id DESC
        LIMIT 1
        ''',
        (part_id,),
    ).fetchone()
    if row:
        return int(row['supplier_id'])
    return None


def _supplier_name(conn, supplier_id: int) -> str:
    row = conn.execute(
        'SELECT name FROM supplier WHERE id = ?', (supplier_id,)
    ).fetchone()
    if not row:
        return ''
    return row['name'] or ''


def _default_unit_price(conn, part_id: int) -> float:
    row = conn.execute(
        'SELECT unit_price FROM part WHERE id = ?', (part_id,)
    ).fetchone()
    if not row or isinstance(row['unit_price'], bool):
        return 0.0
    try:
        price = float(row['unit_price'])
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(price) or price < 0:
        return 0.0
    return price


def _parse_price_override(value: Any, part_number: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f'{part_number} 单价格式错误')
    if value is None:
        return 0.0
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0.0
        try:
            price = float(text)
        except ValueError as exc:
            raise ValueError(f'{part_number} 单价格式错误') from exc
    elif isinstance(value, (int, float)):
        price = float(value)
    else:
        raise ValueError(f'{part_number} 单价格式错误')
    if not math.isfinite(price):
        raise ValueError(f'{part_number} 单价格式错误')
    if price < 0:
        raise ValueError(f'{part_number} 单价不能为负数')
    return price


def _build_shortage_po_draft(conn) -> dict[str, Any]:
    shortages = _get_shortages(conn)
    supplier_cache: dict[int, int | None] = {}
    groups: dict[str, dict[str, Any]] = {}
    for shortage in shortages:
        part_id = int(shortage['part_id'])
        if part_id not in supplier_cache:
            supplier_cache[part_id] = _suggest_supplier_id(conn, part_id)
        supplier_id = supplier_cache[part_id]
        if supplier_id is None:
            group_key = UNSPECIFIED_GROUP_KEY
        else:
            group_key = f'supplier:{supplier_id}'
        group = groups.get(group_key)
        if group is None:
            if supplier_id is None:
                name = '未指定供应商'
                is_unspecified = True
            else:
                name = _supplier_name(conn, supplier_id)
                is_unspecified = False
            group = {
                'group_key': group_key,
                'supplier_id': supplier_id,
                'supplier_name': name,
                'is_unspecified': is_unspecified,
                'order_nos': set(),
                'items': {},
            }
            groups[group_key] = group

        item = group['items'].get(part_id)
        if item is None:
            item = {
                'part_id': part_id,
                'internal_pn': shortage['internal_pn'] or '',
                'part_number': shortage['part_number'] or '',
                'description': shortage['description'] or '',
                'unit': shortage['unit'] or '',
                'quantity': 0.0,
                'unit_price': _default_unit_price(conn, part_id),
                'amount': 0.0,
                'demands': [],
            }
            group['items'][part_id] = item
        gap_qty = float(shortage['gap_qty'])
        item['quantity'] += gap_qty
        item['demands'].append({
            'demand_id': int(shortage['demand_id']),
            'order_id': int(shortage['order_id']),
            'order_no': shortage['order_no'],
            'customer_name': shortage['customer_name'] or '',
            'required_date': shortage['required_date'] or '',
            'gap_qty': gap_qty,
        })
        group['order_nos'].add(shortage['order_no'])

    result_groups: list[dict[str, Any]] = []
    for group in groups.values():
        items = sorted(group['items'].values(), key=lambda it: it['part_id'])
        for item in items:
            item['demands'].sort(key=lambda d: (d['order_no'], d['demand_id']))
            item['amount'] = item['quantity'] * item['unit_price']
        order_nos = sorted(group['order_nos'])
        result_groups.append({
            'group_key': group['group_key'],
            'supplier_id': group['supplier_id'],
            'supplier_name': group['supplier_name'],
            'is_unspecified': group['is_unspecified'],
            'order_nos': order_nos,
            'source_ref': ', '.join(order_nos),
            'items': items,
        })
    result_groups.sort(
        key=lambda g: (g['is_unspecified'], g['supplier_id'] or 0)
    )
    part_count = sum(len(group['items']) for group in result_groups)
    total_qty = sum(
        item['quantity']
        for group in result_groups
        for item in group['items']
    )
    return {
        'groups': result_groups,
        'part_count': part_count,
        'total_qty': total_qty,
    }


def get_shortage_po_draft() -> dict[str, Any]:
    """按建议供应商汇总缺口，返回只读 PO 草稿分组数据。"""
    conn = get_connection()
    try:
        return _build_shortage_po_draft(conn)
    finally:
        conn.close()


def create_shortage_po_drafts(
    group_assignments: dict[str, int | str | None],
    unit_prices: dict[int, float | str] | None = None,
    user_id: int | None = None,
) -> list[dict[str, Any]]:
    """按分组分配供应商生成缺口采购草稿（单事务，每组一张 PO）。"""
    with transaction() as conn:
        draft = _build_shortage_po_draft(conn)
        if not draft['groups']:
            raise ValueError('当前没有缺口，无法生成采购订单草稿')
        if not isinstance(group_assignments, dict):
            raise ValueError('供应商分配格式错误')

        parsed_user_id: int | None = None
        if user_id is not None:
            parsed_user_id = _parse_id(user_id)
            if parsed_user_id is None:
                raise ValueError('用户ID无效')

        if unit_prices is None:
            prices: dict[Any, Any] = {}
        elif isinstance(unit_prices, dict):
            prices = unit_prices
        else:
            raise ValueError('单价格式错误')

        parsed_assignments: dict[str, int] = {}
        for group in draft['groups']:
            key = group['group_key']
            label = group['supplier_name']
            raw = group_assignments.get(key)
            if raw is None or (isinstance(raw, str) and not raw.strip()):
                raise ValueError(f'请为分组「{label}」指定供应商')
            supplier_id = _parse_id(raw)
            if supplier_id is None:
                raise ValueError(f'分组「{label}」的供应商无效')
            parsed_assignments[key] = supplier_id

        price_overrides: dict[int, float] = {}
        for group in draft['groups']:
            for item in group['items']:
                part_id = int(item['part_id'])
                if part_id in prices:
                    price_overrides[part_id] = _parse_price_override(
                        prices[part_id], item['part_number']
                    )

        created: list[dict[str, Any]] = []
        for group in draft['groups']:
            supplier_id = parsed_assignments[group['group_key']]
            items: list[dict[str, Any]] = []
            total_amount = 0.0
            for item in group['items']:
                part_id = int(item['part_id'])
                price = price_overrides.get(part_id, item['unit_price'])
                quantity = float(item['quantity'])
                total_amount += quantity * price
                items.append({
                    'material_id': part_id,
                    'description': item['description'],
                    'quantity': quantity,
                    'unit_price': price,
                })
            po_id, order_number = _create_po(
                conn,
                supplier_id,
                None,
                items,
                notes='缺口采购草稿',
                created_by=parsed_user_id,
                source_type='shortage',
                source_ref=group['source_ref'],
            )
            created.append({
                'po_id': po_id,
                'order_number': order_number,
                'supplier_id': supplier_id,
                'supplier_name': _supplier_name(conn, supplier_id),
                'total_amount': total_amount,
                'item_count': len(items),
                'source_ref': group['source_ref'],
            })
        return created
