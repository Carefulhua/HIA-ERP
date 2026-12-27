"""客户对账单模型：按期间汇总已发货订单行、冻结快照、确认锁定与 Excel 导出。"""

import io
import re
from datetime import datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font

from .audit import log_audit
from .db import get_connection, transaction

STATEMENT_STATUSES = ['待确认', '已确认']
_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1
_PERIOD_RE = re.compile(r'^\d{4}-(0[1-9]|1[0-2])$')

__all__ = [
    'STATEMENT_STATUSES',
    'generate_statement',
    'get_statements',
    'get_statement',
    'get_statement_lines',
    'confirm_statement',
    'build_statement_workbook',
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


def _validate_audit_user(value: Any, error_message: str) -> int | None:
    if value is None:
        return None
    parsed = _parse_id(value)
    if parsed is None:
        raise ValueError(error_message)
    return parsed


def _clean_text(value: Any) -> str:
    if value is None:
        return ''
    return str(value).strip()


def _next_statement_number(conn, period: str) -> str:
    seq_name = f'statement:{period}'
    row = conn.execute(
        'SELECT value FROM sequence WHERE name = ?', (seq_name,)
    ).fetchone()
    if row:
        value = int(row['value']) + 1
        conn.execute(
            'UPDATE sequence SET value = ? WHERE name = ?', (value, seq_name)
        )
    else:
        value = 1
        conn.execute(
            'INSERT INTO sequence (name, value) VALUES (?, ?)', (seq_name, value)
        )
    return f'ST-{period.replace("-", "")}-{value:03d}'


def generate_statement(customer_id, period, notes='',
                       user_id=None) -> tuple[int, str]:
    """生成期间客户对账单（单事务）：按订单行汇总该客户本期已发货明细并冻结快照。"""
    parsed_user_id = _validate_audit_user(user_id, '用户ID无效')
    with transaction() as conn:
        parsed_customer_id = _parse_id(customer_id)
        customer = None
        if parsed_customer_id is not None:
            customer = conn.execute(
                'SELECT id FROM customer WHERE id = ?', (parsed_customer_id,)
            ).fetchone()
        if not customer:
            raise ValueError('客户不存在')
        period_text = _clean_text(period)
        if not _PERIOD_RE.match(period_text):
            raise ValueError('月份格式必须为 YYYY-MM')
        if conn.execute(
            "SELECT 1 FROM statement WHERE customer_id = ? AND period = ? "
            "AND status = '已确认' LIMIT 1",
            (parsed_customer_id, period_text),
        ).fetchone():
            raise ValueError('该客户该月份对账单已确认，不能重复生成')

        rows = conn.execute(
            '''
            SELECT sl.order_line_id AS order_line_id,
                   so.order_no AS order_no,
                   sol.product_part_id AS product_part_id,
                   sol.unit_price AS unit_price,
                   SUM(sl.qty) AS qty
            FROM shipment s
            JOIN shipment_line sl ON sl.shipment_id = s.id
            JOIN sales_order_line sol ON sol.id = sl.order_line_id
            JOIN sales_order so ON so.id = s.sales_order_id
            WHERE s.status = '已发货' AND s.customer_id = ?
              AND substr(s.ship_date, 1, 7) = ?
            GROUP BY sl.order_line_id, so.order_no, sol.product_part_id, sol.unit_price
            ORDER BY sl.order_line_id
            ''',
            (parsed_customer_id, period_text),
        ).fetchall()
        if not rows:
            raise ValueError('该客户该月份没有已发货记录')

        statement_lines: list[dict[str, Any]] = []
        total_qty = 0.0
        total_amount = 0.0
        for row in rows:
            qty = float(row['qty'])
            unit_price = float(row['unit_price'] or 0)
            amount = qty * unit_price
            statement_lines.append({
                'order_line_id': int(row['order_line_id']),
                'order_no': row['order_no'],
                'product_part_id': int(row['product_part_id']),
                'qty': qty,
                'unit_price': unit_price,
                'amount': amount,
            })
            total_qty += qty
            total_amount += amount

        statement_no = _next_statement_number(conn, period_text)
        cursor = conn.execute(
            '''
            INSERT INTO statement (
                statement_no, customer_id, period, qty, amount, status, notes
            ) VALUES (?, ?, ?, ?, ?, '待确认', ?)
            ''',
            (statement_no, parsed_customer_id, period_text, total_qty,
             total_amount, _clean_text(notes)),
        )
        statement_id = int(cursor.lastrowid)
        for line in statement_lines:
            conn.execute(
                '''
                INSERT INTO statement_line (
                    statement_id, order_line_id, order_no, product_part_id,
                    qty, unit_price, amount
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ''',
                (statement_id, line['order_line_id'], line['order_no'],
                 line['product_part_id'], line['qty'], line['unit_price'],
                 line['amount']),
            )
        log_audit(conn, parsed_user_id, 'statement', statement_id, 'generate', {
            'statement_no': statement_no,
            'customer_id': parsed_customer_id,
            'period': period_text,
            'line_count': len(statement_lines),
            'qty': total_qty,
            'amount': total_amount,
        })
        return statement_id, statement_no


def get_statements(customer_id=None, period=None,
                   status=None) -> list[dict[str, Any]]:
    """对账单列表（id 倒序），含客户名与明细行数，可按客户/期间/状态筛选。"""
    conn = get_connection()
    try:
        where: list[str] = []
        params: list[Any] = []
        if customer_id is not None:
            parsed_customer = _parse_id(customer_id)
            if parsed_customer is None:
                return []
            where.append('st.customer_id = ?')
            params.append(parsed_customer)
        period_text = _clean_text(period)
        if period_text:
            where.append('st.period = ?')
            params.append(period_text)
        status_text = _clean_text(status)
        if status_text:
            where.append('st.status = ?')
            params.append(status_text)
        where_sql = (' WHERE ' + ' AND '.join(where)) if where else ''
        rows = conn.execute(
            f'''
            SELECT st.*, c.name AS customer_name,
                   (SELECT COUNT(*) FROM statement_line stl
                    WHERE stl.statement_id = st.id) AS line_count
            FROM statement st
            LEFT JOIN customer c ON c.id = st.customer_id
            {where_sql}
            ORDER BY st.id DESC
            ''',
            params,
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_statement(statement_id) -> dict[str, Any] | None:
    """按 ID 查询对账单（含客户名与明细行数）；不存在或越界返回 None。"""
    parsed_id = _parse_id(statement_id)
    if parsed_id is None:
        return None
    conn = get_connection()
    try:
        row = conn.execute(
            '''
            SELECT st.*, c.name AS customer_name,
                   (SELECT COUNT(*) FROM statement_line stl
                    WHERE stl.statement_id = st.id) AS line_count
            FROM statement st
            LEFT JOIN customer c ON c.id = st.customer_id
            WHERE st.id = ?
            ''',
            (parsed_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_statement_lines(statement_id) -> list[dict[str, Any]]:
    """对账单明细快照（含产品信息），按明细 id 升序。"""
    parsed_id = _parse_id(statement_id)
    if parsed_id is None:
        return []
    conn = get_connection()
    try:
        rows = conn.execute(
            '''
            SELECT stl.id, stl.statement_id, stl.order_line_id, stl.order_no,
                   stl.product_part_id, stl.qty, stl.unit_price, stl.amount,
                   p.internal_pn, p.part_number, p.description, p.unit
            FROM statement_line stl
            LEFT JOIN part p ON p.id = stl.product_part_id
            WHERE stl.statement_id = ?
            ORDER BY stl.id
            ''',
            (parsed_id,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def confirm_statement(statement_id, user_id=None) -> dict[str, str]:
    """确认并锁定对账单（单事务，仅待确认可确认），写审计。"""
    parsed_user_id = _validate_audit_user(user_id, '用户ID无效')
    with transaction() as conn:
        parsed_id = _parse_id(statement_id)
        statement = None
        if parsed_id is not None:
            statement = conn.execute(
                'SELECT * FROM statement WHERE id = ?', (parsed_id,)
            ).fetchone()
        if not statement:
            raise ValueError('对账单不存在')
        if statement['status'] != '待确认':
            raise ValueError(f'当前状态 {statement["status"]} 不可确认')
        conn.execute(
            "UPDATE statement SET status = '已确认', confirmed_at = ? WHERE id = ?",
            (datetime.now().isoformat(), parsed_id),
        )
        log_audit(conn, parsed_user_id, 'statement', parsed_id, 'confirm', {
            'statement_no': statement['statement_no'],
            'customer_id': int(statement['customer_id']),
            'period': statement['period'],
            'amount': float(statement['amount'] or 0),
        })
        return {'status': '已确认'}


def build_statement_workbook(statement_id) -> tuple[io.BytesIO, str]:
    """生成对账单 Excel 工作簿，返回 (BytesIO 缓冲, 文件名)。"""
    statement = get_statement(statement_id)
    if not statement:
        raise ValueError('对账单不存在')
    lines = get_statement_lines(statement_id)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = '对账单'
    sheet['A1'] = f'对账单 {statement["statement_no"]}'
    sheet['A1'].font = Font(bold=True, size=14)
    sheet['A2'] = (
        f'客户：{statement["customer_name"] or ""}    期间：{statement["period"]}'
        f'    状态：{statement["status"]}'
    )
    headers = ['订单号', '订单行', '产品', '数量', '单价', '金额']
    for column, title in enumerate(headers, 1):
        cell = sheet.cell(row=4, column=column, value=title)
        cell.font = Font(bold=True)

    row_no = 5
    for line in lines:
        product = f'{line["part_number"] or ""} {line["description"] or ""}'.strip()
        sheet.cell(row=row_no, column=1, value=line['order_no'])
        sheet.cell(row=row_no, column=2, value=line['order_line_id'])
        sheet.cell(row=row_no, column=3, value=product)
        sheet.cell(row=row_no, column=4, value=float(line['qty']))
        sheet.cell(row=row_no, column=5, value=float(line['unit_price']))
        sheet.cell(row=row_no, column=6, value=float(line['amount']))
        row_no += 1
    sheet.cell(row=row_no, column=1, value='小计').font = Font(bold=True)
    sheet.cell(row=row_no, column=4, value=float(statement['qty'] or 0)).font = Font(bold=True)
    sheet.cell(row=row_no, column=6, value=float(statement['amount'] or 0)).font = Font(bold=True)

    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    return buffer, f'{statement["statement_no"]}.xlsx'
