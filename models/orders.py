"""销售订单模型：草稿创建、校验与查询。"""

import math
from datetime import date, datetime
from typing import Any

from .audit import log_audit
from .db import get_connection, transaction
from .demand import create_order_demands, get_order_demands, summarize_kitting
from .products import PRODUCT_ITEM_TYPES
from .sequence import next_document_number

SALES_ORDER_STATUSES = ['草稿', '已确认', '生产中', '部分发货', '已完成', '已取消']
LINE_KITTING_STATUSES = ['待齐套', '部分齐套', '已齐套']

_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1

__all__ = [
    'SALES_ORDER_STATUSES',
    'LINE_KITTING_STATUSES',
    'create_sales_order',
    'update_sales_order',
    'cancel_sales_order',
    'get_sales_orders',
    'get_sales_order',
    'get_sales_order_lines',
    'confirm_sales_order',
    'get_sales_order_view',
]


def _parse_id(value: Any) -> int | None:
    """解析 SQLite 64 位范围内的整数 ID；非法类型/越界返回 None。"""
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


def _validate_audit_user(value: Any, error_message: str) -> int | None:
    """校验审计用户 ID：None 允许，其余须为有符号 64 位整数。"""
    if value is None:
        return None
    parsed = _parse_id(value)
    if parsed is None:
        raise ValueError(error_message)
    return parsed


def _parse_finite_number(value: Any, error_message: str) -> float:
    """解析有限数值；拒绝 bool/None/空白/非数字/NaN/Inf。"""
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


def _clean_text(value: Any) -> str:
    if value is None:
        return ''
    return str(value).strip()


def _parse_order_lines(conn, lines) -> list[dict[str, Any]]:
    if not lines or not isinstance(lines, (list, tuple)):
        raise ValueError('订单至少需要一行产品')
    resolved: list[dict[str, Any]] = []
    for row_no, line in enumerate(lines, 1):
        if not isinstance(line, dict):
            raise ValueError(f'第 {row_no} 行：产品不存在或不是成品/半成品')
        qty_error = f'第 {row_no} 行：数量必须大于0'
        qty = _parse_finite_number(line.get('qty'), qty_error)
        if qty <= 0:
            raise ValueError(qty_error)

        product_id = _parse_id(line.get('product_part_id'))
        product = None
        if product_id is not None:
            product = conn.execute(
                'SELECT id, item_type FROM part WHERE id = ?', (product_id,)
            ).fetchone()
        if not product or product['item_type'] not in PRODUCT_ITEM_TYPES:
            raise ValueError(f'第 {row_no} 行：产品不存在或不是成品/半成品')

        price_error = f'第 {row_no} 行：单价格式错误'
        raw_price = line.get('unit_price')
        if raw_price is None or (isinstance(raw_price, str) and not raw_price.strip()):
            raw_price = 0.0
        unit_price = _parse_finite_number(raw_price, price_error)
        if unit_price < 0:
            raise ValueError(f'第 {row_no} 行：单价不能为负数')

        resolved.append({
            'product_part_id': int(product['id']),
            'qty': qty,
            'unit_price': unit_price,
            'amount': qty * unit_price,
            'due_date': _clean_text(line.get('due_date')),
            'notes': _clean_text(line.get('notes')),
        })
    return resolved


def _validate_order_header_and_lines(conn, customer_id, lines
                                      ) -> tuple[int, list[dict[str, Any]]]:
    """校验客户与全部订单行；返回 (customer_id, resolved_lines)。"""
    parsed_customer_id = _parse_id(customer_id)
    customer = None
    if parsed_customer_id is not None:
        customer = conn.execute(
            'SELECT id FROM customer WHERE id = ?', (parsed_customer_id,)
        ).fetchone()
    if not customer:
        raise ValueError('客户不存在')
    resolved_lines = _parse_order_lines(conn, lines)
    return parsed_customer_id, resolved_lines


def _insert_order_lines(conn, order_id: int, resolved_lines: list[dict[str, Any]]) -> float:
    total_amount = 0.0
    for line in resolved_lines:
        conn.execute('''
            INSERT INTO sales_order_line (
                order_id, product_part_id, qty, unit_price, amount,
                due_date, shipped_qty, status, notes
            ) VALUES (?, ?, ?, ?, ?, ?, 0.0, '待齐套', ?)
        ''', (
            order_id, line['product_part_id'], line['qty'], line['unit_price'],
            line['amount'], line['due_date'], line['notes'],
        ))
        total_amount += line['amount']
    return total_amount


def create_sales_order(customer_id, lines, customer_po_no='', order_date='',
                       due_date='', notes='', created_by=None) -> tuple[int, str]:
    """创建草稿销售订单（单事务）：校验客户与所有行后取号、写入并写审计。"""
    parsed_created_by = _validate_audit_user(created_by, '创建人ID无效')
    with transaction() as conn:
        parsed_customer_id, resolved_lines = _validate_order_header_and_lines(
            conn, customer_id, lines
        )

        order_date_text = _clean_text(order_date) or date.today().isoformat()
        order_no = next_document_number(conn, 'sales_order', 'SO')
        cursor = conn.execute('''
            INSERT INTO sales_order (
                order_no, customer_id, customer_po_no, order_date, due_date,
                status, notes, created_by
            ) VALUES (?, ?, ?, ?, ?, '草稿', ?, ?)
        ''', (
            order_no, parsed_customer_id, _clean_text(customer_po_no),
            order_date_text, _clean_text(due_date), _clean_text(notes),
            parsed_created_by,
        ))
        order_id = int(cursor.lastrowid)
        total_amount = _insert_order_lines(conn, order_id, resolved_lines)

        log_audit(conn, parsed_created_by, 'sales_order', order_id, 'create', {
            'order_no': order_no,
            'line_count': len(resolved_lines),
            'total_amount': total_amount,
        })
        return order_id, order_no


def update_sales_order(order_id, customer_id, lines, customer_po_no='',
                       order_date='', due_date='', notes='',
                       user_id=None) -> dict[str, Any]:
    """修改草稿/已确认订单（单事务）：校验全部输入后替换表头与行。

    已确认订单先释放旧预留、删除旧需求，再重新展开需求并重算预留。
    """
    parsed_user_id = _validate_audit_user(user_id, '用户ID无效')
    with transaction() as conn:
        parsed_id = _parse_id(order_id)
        if parsed_id is None:
            raise ValueError('订单不存在')
        order = conn.execute(
            'SELECT id, status FROM sales_order WHERE id = ?', (parsed_id,)
        ).fetchone()
        if not order:
            raise ValueError('订单不存在')
        status = order['status']
        if status not in ('草稿', '已确认'):
            raise ValueError(f'当前状态 {status} 不可修改，请取消后新建')
        if status == '已确认':
            has_shipment = conn.execute(
                'SELECT 1 FROM shipment WHERE sales_order_id = ? LIMIT 1', (parsed_id,)
            ).fetchone()
            has_outsourcing = conn.execute(
                "SELECT 1 FROM outsourcing_order "
                "WHERE sales_order_id = ? AND status != '已取消' LIMIT 1",
                (parsed_id,),
            ).fetchone()
            if has_shipment or has_outsourcing:
                raise ValueError('订单已关联委外单或发货单，不可修改，请取消后新建')

        parsed_customer_id, resolved_lines = _validate_order_header_and_lines(
            conn, customer_id, lines
        )
        order_date_text = _clean_text(order_date) or date.today().isoformat()
        updated_at = datetime.now().isoformat()

        if status == '草稿':
            conn.execute('''
                UPDATE sales_order
                SET customer_id = ?, customer_po_no = ?, order_date = ?,
                    due_date = ?, notes = ?, updated_at = ?
                WHERE id = ?
            ''', (
                parsed_customer_id, _clean_text(customer_po_no), order_date_text,
                _clean_text(due_date), _clean_text(notes), updated_at, parsed_id,
            ))
            conn.execute(
                'DELETE FROM sales_order_line WHERE order_id = ?', (parsed_id,)
            )
            total_amount = _insert_order_lines(conn, parsed_id, resolved_lines)
            log_audit(conn, parsed_user_id, 'sales_order', parsed_id, 'update', {
                'line_count': len(resolved_lines),
                'total_amount': total_amount,
            })
            return {
                'status': '草稿',
                'demand_count': 0,
                'reservation_count': 0,
            }

        release_cursor = conn.execute('''
            UPDATE reservation SET status = 'released'
            WHERE status = 'active'
              AND demand_id IN (SELECT id FROM demand WHERE order_id = ?)
        ''', (parsed_id,))
        released_reservations = release_cursor.rowcount
        conn.execute('DELETE FROM demand WHERE order_id = ?', (parsed_id,))
        conn.execute('''
            UPDATE sales_order
            SET customer_id = ?, customer_po_no = ?, order_date = ?,
                due_date = ?, notes = ?, updated_at = ?
            WHERE id = ?
        ''', (
            parsed_customer_id, _clean_text(customer_po_no), order_date_text,
            _clean_text(due_date), _clean_text(notes), updated_at, parsed_id,
        ))
        conn.execute(
            'DELETE FROM sales_order_line WHERE order_id = ?', (parsed_id,)
        )
        _insert_order_lines(conn, parsed_id, resolved_lines)
        counts = create_order_demands(conn, parsed_id)
        log_audit(conn, parsed_user_id, 'sales_order', parsed_id, 'update_reconfirm', {
            'released_reservations': released_reservations,
            'demand_count': counts['demand_count'],
            'reservation_count': counts['reservation_count'],
        })
        return {
            'status': '已确认',
            'demand_count': counts['demand_count'],
            'reservation_count': counts['reservation_count'],
        }


def cancel_sales_order(order_id, user_id=None) -> None:
    """取消草稿/已确认订单（单事务）：释放预留、删除需求、置已取消并写审计。"""
    parsed_user_id = _validate_audit_user(user_id, '用户ID无效')
    with transaction() as conn:
        parsed_id = _parse_id(order_id)
        if parsed_id is None:
            raise ValueError('订单不存在')
        order = conn.execute(
            'SELECT id, status FROM sales_order WHERE id = ?', (parsed_id,)
        ).fetchone()
        if not order:
            raise ValueError('订单不存在')
        status = order['status']
        if status not in ('草稿', '已确认'):
            raise ValueError(f'当前状态 {status} 不可取消')
        if status == '已确认' and conn.execute(
            'SELECT 1 FROM shipment WHERE sales_order_id = ? LIMIT 1', (parsed_id,)
        ).fetchone():
            raise ValueError('订单已生成发货单，不可取消')
        if status == '已确认' and conn.execute(
            "SELECT 1 FROM outsourcing_order WHERE sales_order_id = ? "
            "AND status != '已取消' LIMIT 1",
            (parsed_id,),
        ).fetchone():
            raise ValueError('订单已关联委外单，不可取消，请先取消委外单')

        released_reservations = 0
        if status == '已确认':
            release_cursor = conn.execute('''
                UPDATE reservation SET status = 'released'
                WHERE status = 'active'
                  AND demand_id IN (SELECT id FROM demand WHERE order_id = ?)
            ''', (parsed_id,))
            released_reservations = release_cursor.rowcount
            conn.execute('DELETE FROM demand WHERE order_id = ?', (parsed_id,))

        conn.execute(
            "UPDATE sales_order SET status = '已取消', updated_at = ? WHERE id = ?",
            (datetime.now().isoformat(), parsed_id),
        )
        log_audit(conn, parsed_user_id, 'sales_order', parsed_id, 'cancel', {
            'from_status': status,
            'released_reservations': released_reservations,
        })


def get_sales_orders(status: str | None = None,
                     customer_id: int | None = None,
                     search: str = '',
                     date_from: str | None = None,
                     date_to: str | None = None) -> list[dict[str, Any]]:
    """销售订单列表（id 倒序），含客户名/行数/总金额，支持状态/客户/搜索/日期。"""
    conditions: list[str] = []
    params: list[Any] = []
    if status:
        conditions.append('so.status = ?')
        params.append(status)
    if customer_id is not None:
        parsed_customer_id = _parse_id(customer_id)
        if parsed_customer_id is None:
            return []
        conditions.append('so.customer_id = ?')
        params.append(parsed_customer_id)
    search_text = (search or '').strip()
    if search_text:
        like = f'%{search_text}%'
        conditions.append(
            "(so.order_no LIKE ? OR COALESCE(so.customer_po_no, '') LIKE ? "
            "OR COALESCE(c.name, '') LIKE ?)"
        )
        params.extend([like, like, like])
    date_from_text = _clean_text(date_from)
    if date_from_text:
        conditions.append('so.order_date >= ?')
        params.append(date_from_text)
    date_to_text = _clean_text(date_to)
    if date_to_text:
        conditions.append('so.order_date <= ?')
        params.append(date_to_text)
    where_sql = (' WHERE ' + ' AND '.join(conditions)) if conditions else ''
    conn = get_connection()
    try:
        rows = conn.execute(
            f'''
            SELECT so.*, c.name AS customer_name,
                   (SELECT COUNT(*) FROM sales_order_line l
                    WHERE l.order_id = so.id) AS line_count,
                   (SELECT COALESCE(SUM(l.amount), 0) FROM sales_order_line l
                    WHERE l.order_id = so.id) AS order_amount
            FROM sales_order so
            LEFT JOIN customer c ON so.customer_id = c.id
            {where_sql}
            ORDER BY so.id DESC
            ''',
            params,
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def get_sales_order(order_id: int) -> dict[str, Any] | None:
    """按 id 取销售订单（含客户名）；不存在或 id 越界返回 None。"""
    parsed_id = _parse_id(order_id)
    if parsed_id is None:
        return None
    conn = get_connection()
    try:
        row = conn.execute('''
            SELECT so.*, c.name AS customer_name
            FROM sales_order so
            LEFT JOIN customer c ON so.customer_id = c.id
            WHERE so.id = ?
        ''', (parsed_id,)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def get_sales_order_lines(order_id: int) -> list[dict[str, Any]]:
    """取销售订单明细（join 产品主档），按 id 排序；不存在或越界返回 []。"""
    parsed_id = _parse_id(order_id)
    if parsed_id is None:
        return []
    conn = get_connection()
    try:
        rows = conn.execute('''
            SELECT l.id, l.order_id, l.product_part_id, l.qty, l.unit_price,
                   l.amount, l.due_date, l.shipped_qty, l.status, l.notes,
                   p.internal_pn, p.part_number, p.description, p.unit, p.item_type
            FROM sales_order_line l
            JOIN part p ON p.id = l.product_part_id
            WHERE l.order_id = ?
            ORDER BY l.id
        ''', (parsed_id,)).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def confirm_sales_order(order_id: int, user_id: int | None = None) -> dict[str, Any]:
    """确认草稿销售订单（单事务）：净额展开需求、置已确认并写审计。"""
    parsed_user_id = _validate_audit_user(user_id, '用户ID无效')
    with transaction() as conn:
        parsed_id = _parse_id(order_id)
        if parsed_id is None:
            raise ValueError('订单不存在')
        order = conn.execute(
            'SELECT id, status FROM sales_order WHERE id = ?', (parsed_id,)
        ).fetchone()
        if not order:
            raise ValueError('订单不存在')
        status = order['status']
        if status != '草稿':
            raise ValueError(f'当前状态 {status} 不可确认')
        line_count = conn.execute(
            'SELECT COUNT(*) FROM sales_order_line WHERE order_id = ?',
            (parsed_id,),
        ).fetchone()[0]
        if line_count == 0:
            raise ValueError('订单至少需要一行产品')
        counts = create_order_demands(conn, parsed_id)
        conn.execute(
            "UPDATE sales_order SET status = '已确认', updated_at = ? WHERE id = ?",
            (datetime.now().isoformat(), parsed_id),
        )
        log_audit(conn, parsed_user_id, 'sales_order', parsed_id, 'confirm', {
            'demand_count': counts['demand_count'],
            'reservation_count': counts['reservation_count'],
        })
        return {
            'status': '已确认',
            'demand_count': counts['demand_count'],
            'reservation_count': counts['reservation_count'],
        }


def get_sales_order_view(order_id: int) -> dict[str, Any] | None:
    """订单详情视图：订单、逐行齐套、需求明细与整体齐套（只读）。"""
    parsed_id = _parse_id(order_id)
    if parsed_id is None:
        return None
    conn = get_connection()
    try:
        order_row = conn.execute('''
            SELECT so.*, c.name AS customer_name
            FROM sales_order so
            LEFT JOIN customer c ON so.customer_id = c.id
            WHERE so.id = ?
        ''', (parsed_id,)).fetchone()
        if not order_row:
            return None
        line_rows = conn.execute('''
            SELECT l.id, l.order_id, l.product_part_id, l.qty, l.unit_price,
                   l.amount, l.due_date, l.shipped_qty, l.status, l.notes,
                   p.internal_pn, p.part_number, p.description, p.unit, p.item_type
            FROM sales_order_line l
            JOIN part p ON p.id = l.product_part_id
            WHERE l.order_id = ?
            ORDER BY l.id
        ''', (parsed_id,)).fetchall()
    finally:
        conn.close()

    lines = [dict(row) for row in line_rows]
    demands = get_order_demands(parsed_id)
    demands_by_line: dict[int, list[dict[str, Any]]] = {}
    for demand in demands:
        demands_by_line.setdefault(int(demand['order_line_id']), []).append(demand)
    for line in lines:
        summary = summarize_kitting(demands_by_line.get(int(line['id']), []))
        line['kitting_status'] = summary['kitting_status']
        line['required_qty'] = summary['required_qty']
        line['covered_qty'] = summary['covered_qty']
        line['gap_qty'] = summary['gap_qty']
    return {
        'order': dict(order_row),
        'lines': lines,
        'demands': demands,
        'kitting': summarize_kitting(demands),
        'order_amount': sum(float(line['amount'] or 0) for line in lines),
    }
