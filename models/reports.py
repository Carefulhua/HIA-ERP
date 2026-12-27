"""报表模型：呆滞库存、缺料汇总、订单齐套与仪表盘运维指标（只读）。"""

import math
from datetime import datetime
from typing import Any

from .db import get_connection
from .demand import get_order_demands, get_shortages, summarize_kitting

_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1
_QTY_EPSILON = 1e-9
_KITTING_ORDER_STATUSES = ('已确认', '生产中', '部分发货')

__all__ = [
    'get_stagnant_stock',
    'get_shortage_report',
    'get_kitting_report',
    'get_operations_dashboard',
]


def _parse_id(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = int(text)
        except ValueError:
            return None
    else:
        return None
    if not (_SQLITE_INT_MIN <= parsed <= _SQLITE_INT_MAX):
        return None
    return parsed


def _parse_days(days: Any) -> int:
    if isinstance(days, bool) or days is None:
        raise ValueError('呆滞天数必须为非负整数')
    if isinstance(days, int):
        value = days
    elif isinstance(days, str):
        text = days.strip()
        if not text or not text.isascii() or not text.isdigit():
            raise ValueError('呆滞天数必须为非负整数')
        try:
            value = int(text)
        except ValueError as exc:
            raise ValueError('呆滞天数必须为非负整数') from exc
    else:
        raise ValueError('呆滞天数必须为非负整数')
    if value < 0:
        raise ValueError('呆滞天数必须为非负整数')
    return value


def _naive(value: datetime) -> datetime:
    return value.replace(tzinfo=None) if value.tzinfo is not None else value


def _parse_as_of(as_of: Any) -> datetime:
    if as_of is None:
        return datetime.now()
    if isinstance(as_of, datetime):
        return _naive(as_of)
    if isinstance(as_of, str):
        text = as_of.strip()
        if text:
            try:
                return _naive(datetime.fromisoformat(text))
            except ValueError:
                pass
    raise ValueError('日期格式无效')


def _parse_db_time(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _naive(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return _naive(datetime.fromisoformat(text))
    except ValueError:
        return None


def get_stagnant_stock(days=30, as_of=None, warehouse_id=None) -> list[dict[str, Any]]:
    """当前仍有库存且距最近一次库存流水超过指定天数的批次。"""
    days_value = _parse_days(days)
    as_of_dt = _parse_as_of(as_of)
    where = ['sl.qty > ?']
    params: list[Any] = [_QTY_EPSILON]
    if warehouse_id not in (None, ''):
        parsed_wh = _parse_id(warehouse_id)
        if parsed_wh is None:
            return []
        where.append('sl.warehouse_id = ?')
        params.append(parsed_wh)

    conn = get_connection()
    try:
        rows = conn.execute(
            f'''
            SELECT sl.id, sl.part_id, p.internal_pn, p.part_number,
                   p.description, p.unit, p.item_type, sl.lot_no, sl.qty,
                   sl.source_type, sl.source_id, sl.received_at,
                   sl.warehouse_id, w.name AS warehouse_name,
                   w.code AS warehouse_code,
                   COALESCE(MAX(sm.created_at), sl.received_at) AS last_move_at
            FROM stock_lot sl
            JOIN part p ON sl.part_id = p.id
            JOIN warehouse w ON sl.warehouse_id = w.id
            LEFT JOIN stock_move sm ON sm.lot_id = sl.id
            WHERE {' AND '.join(where)}
            GROUP BY sl.id
            ''',
            params,
        ).fetchall()
    finally:
        conn.close()

    result: list[dict[str, Any]] = []
    for row in rows:
        last_dt = _parse_db_time(row['last_move_at'])
        if last_dt is None:
            continue
        idle_seconds = (as_of_dt - last_dt).total_seconds()
        if idle_seconds < days_value * 86400:
            continue
        item = dict(row)
        item['qty'] = float(item['qty'])
        item['idle_days'] = math.floor(idle_seconds / 86400)
        result.append(item)
    result.sort(key=lambda item: (-item['idle_days'], item['id']))
    return result


def get_shortage_report() -> list[dict[str, Any]]:
    """按物料聚合已确认订单的未满足缺口。"""
    shortages = get_shortages()
    grouped: dict[int, dict[str, Any]] = {}
    order_ids: dict[int, list[int]] = {}
    order_nos: dict[int, list[str]] = {}
    for shortage in shortages:
        part_id = int(shortage['part_id'])
        row = grouped.get(part_id)
        if row is None:
            row = {
                'part_id': part_id,
                'internal_pn': shortage.get('internal_pn'),
                'part_number': shortage.get('part_number'),
                'description': shortage.get('description'),
                'unit': shortage.get('unit'),
                'item_type': shortage.get('item_type'),
                'gap_qty': 0.0,
                'demand_count': 0,
                'order_count': 0,
                'order_nos': '',
            }
            grouped[part_id] = row
            order_ids[part_id] = []
            order_nos[part_id] = []
        row['gap_qty'] += float(shortage['gap_qty'])
        row['demand_count'] += 1
        order_id = shortage.get('order_id')
        if order_id not in order_ids[part_id]:
            order_ids[part_id].append(order_id)
        order_no = shortage.get('order_no') or ''
        if order_no and order_no not in order_nos[part_id]:
            order_nos[part_id].append(order_no)
    for part_id, row in grouped.items():
        row['order_count'] = len(order_ids[part_id])
        row['order_nos'] = ', '.join(order_nos[part_id])
    return sorted(grouped.values(),
                  key=lambda item: (-item['gap_qty'], item['part_id']))


def get_kitting_report() -> list[dict[str, Any]]:
    """已确认/生产中/部分发货订单的齐套状态与需求/覆盖/缺口汇总。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            f'''
            SELECT so.id AS order_id, so.order_no, so.customer_id,
                   c.name AS customer_name, so.order_date, so.due_date,
                   so.status,
                   (SELECT COUNT(*) FROM sales_order_line sol
                    WHERE sol.order_id = so.id) AS line_count
            FROM sales_order so
            LEFT JOIN customer c ON so.customer_id = c.id
            WHERE so.status IN ({','.join('?' for _ in _KITTING_ORDER_STATUSES)})
            ORDER BY so.id DESC
            ''',
            _KITTING_ORDER_STATUSES,
        ).fetchall()
    finally:
        conn.close()

    result: list[dict[str, Any]] = []
    for row in rows:
        order_id = int(row['order_id'])
        demands = get_order_demands(order_id)
        kitting = summarize_kitting(demands)
        item = dict(row)
        item['line_count'] = int(item['line_count'])
        item.update(kitting)
        result.append(item)
    return result


def get_operations_dashboard() -> dict[str, Any]:
    """仪表盘运维指标：待审批采购单、待齐套订单、待发委外与缺料 TOP5。"""
    conn = get_connection()
    try:
        pending_po = int(conn.execute(
            "SELECT COUNT(*) FROM purchase_order WHERE status = '待审批'"
        ).fetchone()[0])
        pending_outsourcing = int(conn.execute(
            "SELECT COUNT(*) FROM outsourcing_order WHERE status = '待发料'"
        ).fetchone()[0])
    finally:
        conn.close()

    kitting = get_kitting_report()
    pending_kitting = sum(
        1 for row in kitting if row['kitting_status'] != '已齐套'
    )
    shortage_top = [
        {
            'part_id': row['part_id'],
            'internal_pn': row['internal_pn'],
            'part_number': row['part_number'],
            'description': row['description'],
            'unit': row['unit'],
            'gap_qty': row['gap_qty'],
        }
        for row in get_shortage_report()[:5]
    ]
    return {
        'pending_po_count': pending_po,
        'pending_kitting_order_count': pending_kitting,
        'pending_outsourcing_count': pending_outsourcing,
        'shortage_top': shortage_top,
    }
