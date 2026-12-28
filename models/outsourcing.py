"""委外加工模型：建单展开叶子物料、查询与取消校验。"""

import math
from datetime import datetime
from typing import Any

from .audit import log_audit
from .db import get_connection, transaction
from .inventory import (
    get_or_create_main_warehouse,
    get_or_create_subcontract_warehouse,
    stock_in,
    stock_move_fifo,
)
from .products import (
    PRODUCT_ITEM_TYPES,
    expand_product_bom_on_conn,
)
from .sequence import next_document_number

OUTSOURCING_STATUSES = ['待发料', '已发料', '部分完工', '已完工', '已取消']
_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1
_PRODUCT_TYPE_PLACEHOLDERS = ', '.join('?' for _ in PRODUCT_ITEM_TYPES)

__all__ = [
    'OUTSOURCING_STATUSES',
    'create_outsourcing_order',
    'get_outsourcing_orders',
    'get_outsourcing_order',
    'get_outsourcing_materials',
    'get_default_outsourcing_supplier',
    'get_outsourcing_supplier_defaults',
    'cancel_outsourcing_order',
    'issue_outsourcing_materials',
    'get_outsourcing_moves',
    'receive_outsourcing_order',
    'get_outsourcing_receipts',
]


def _parse_id(value: Any, error_message: str) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError(error_message)
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(error_message)
        try:
            parsed = int(text)
        except ValueError as exc:
            raise ValueError(error_message) from exc
    else:
        raise ValueError(error_message)
    if not _SQLITE_INT_MIN <= parsed <= _SQLITE_INT_MAX:
        raise ValueError(error_message)
    return parsed


def _safe_id(value: Any) -> int | None:
    try:
        return _parse_id(value, '')
    except ValueError:
        return None


def _parse_qty(value: Any) -> float:
    error_message = '数量必须是大于 0 的数字'
    if isinstance(value, bool) or value is None:
        raise ValueError(error_message)
    if isinstance(value, (int, float)):
        try:
            parsed = float(value)
        except OverflowError as exc:
            raise ValueError(error_message) from exc
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(error_message)
        try:
            parsed = float(text)
        except (ValueError, OverflowError) as exc:
            raise ValueError(error_message) from exc
    else:
        raise ValueError(error_message)
    if not math.isfinite(parsed) or parsed <= 0:
        raise ValueError(error_message)
    return parsed


def _clean_text(value: Any) -> str:
    return (value or '').strip() if isinstance(value, str) else ''


def _optional_user_id(user_id: Any) -> int | None:
    if user_id in (None, ''):
        return None
    return _parse_id(user_id, '用户ID无效')


def create_outsourcing_order(supplier_id, product_part_id, qty,
                             sales_order_id=None, due_date='', notes='',
                             created_by=None) -> tuple[int, str]:
    """创建委外单：展开产品 BOM 的叶子物料并写入需求量。"""
    creator = _optional_user_id(created_by)
    qty_value = _parse_qty(qty)
    with transaction() as conn:
        sid = _parse_id(supplier_id, '供应商不存在')
        supplier = conn.execute(
            'SELECT id FROM supplier WHERE id = ?', (sid,)
        ).fetchone()
        if not supplier:
            raise ValueError('供应商不存在')

        pid = _parse_id(product_part_id, '产品不存在或不是成品/半成品')
        product = conn.execute(
            f'SELECT id FROM part WHERE id = ? AND item_type IN ({_PRODUCT_TYPE_PLACEHOLDERS})',
            (pid, *PRODUCT_ITEM_TYPES),
        ).fetchone()
        if not product:
            raise ValueError('产品不存在或不是成品/半成品')

        sales_order_id_value: int | None = None
        if sales_order_id not in (None, ''):
            sales_order_id_value = _parse_id(sales_order_id, '销售订单不存在')
            sales_order = conn.execute(
                'SELECT id FROM sales_order WHERE id = ?', (sales_order_id_value,)
            ).fetchone()
            if not sales_order:
                raise ValueError('销售订单不存在')

        leaves = expand_product_bom_on_conn(conn, pid, 1.0)
        if not leaves:
            raise ValueError('产品尚未维护 BOM')

        out_no = next_document_number(conn, 'outsourcing_order', 'OS')
        cursor = conn.execute(
            'INSERT INTO outsourcing_order (out_no, supplier_id, product_part_id, qty, '
            "sales_order_id, status, due_date, notes, created_by) "
            "VALUES (?, ?, ?, ?, ?, '待发料', ?, ?, ?)",
            (out_no, sid, pid, qty_value, sales_order_id_value,
             _clean_text(due_date), _clean_text(notes), creator),
        )
        out_id = int(cursor.lastrowid)
        for leaf in leaves:
            unit_qty = float(leaf['qty'])
            conn.execute(
                'INSERT INTO outsourcing_material (out_id, part_id, unit_qty, '
                'required_qty, issued_qty, loss_qty) VALUES (?, ?, ?, ?, 0, 0)',
                (out_id, int(leaf['part_id']), unit_qty, unit_qty * qty_value),
            )

        log_audit(conn, creator, 'outsourcing_order', out_id, 'create', {
            'out_no': out_no,
            'supplier_id': sid,
            'product_part_id': pid,
            'qty': qty_value,
            'material_count': len(leaves),
        })
        return out_id, out_no


def _base_select() -> str:
    return '''
        SELECT o.*, s.name AS supplier_name,
               p.part_number AS product_part_number,
               p.internal_pn AS product_internal_pn,
               p.description AS product_description,
               p.item_type AS product_item_type,
               so.order_no AS sales_order_no,
               COALESCE((
                   SELECT SUM(r.qty) FROM outsourcing_receipt r WHERE r.out_id = o.id
               ), 0) AS received_qty
        FROM outsourcing_order o
        LEFT JOIN supplier s ON s.id = o.supplier_id
        LEFT JOIN part p ON p.id = o.product_part_id
        LEFT JOIN sales_order so ON so.id = o.sales_order_id
    '''


def get_outsourcing_orders(status=None, supplier_id=None,
                           sales_order_id=None, search: str = '') -> list[dict[str, Any]]:
    """查询委外单列表；非法/越界过滤 ID 返回空列表。"""
    where: list[str] = []
    params: list[Any] = []
    if status:
        where.append('o.status = ?')
        params.append(status)
    for column, raw in (('o.supplier_id', supplier_id),
                        ('o.sales_order_id', sales_order_id)):
        if raw not in (None, ''):
            parsed = _safe_id(raw)
            if parsed is None:
                return []
            where.append(f'{column} = ?')
            params.append(parsed)
    search_text = (search or '').strip()
    if search_text:
        like = f'%{search_text}%'
        where.append(
            "(LOWER(COALESCE(o.out_no, '')) LIKE LOWER(?) "
            "OR LOWER(COALESCE(s.name, '')) LIKE LOWER(?) "
            "OR LOWER(COALESCE(p.part_number, '')) LIKE LOWER(?) "
            "OR LOWER(COALESCE(p.internal_pn, '')) LIKE LOWER(?) "
            "OR LOWER(COALESCE(p.description, '')) LIKE LOWER(?) "
            "OR LOWER(COALESCE(so.order_no, '')) LIKE LOWER(?))"
        )
        params.extend([like] * 6)
    where_sql = (' WHERE ' + ' AND '.join(where)) if where else ''
    conn = get_connection()
    try:
        rows = conn.execute(
            f'{_base_select()}{where_sql} ORDER BY o.id DESC', params
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def get_outsourcing_order(out_id) -> dict[str, Any] | None:
    """按 ID 查询委外单（含供应商/产品/销售订单与累计收货量）；非法或不存在返回 None。"""
    parsed_id = _safe_id(out_id)
    if parsed_id is None:
        return None
    conn = get_connection()
    try:
        row = conn.execute(
            f'{_base_select()} WHERE o.id = ?', (parsed_id,)
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def get_outsourcing_materials(out_id) -> list[dict[str, Any]]:
    """查询委外单物料明细（含主档字段与剩余待发量）。"""
    parsed_id = _safe_id(out_id)
    if parsed_id is None:
        return []
    conn = get_connection()
    try:
        rows = conn.execute('''
            SELECT om.*, p.internal_pn, p.part_number, p.description, p.unit,
                   p.item_type
            FROM outsourcing_material om
            JOIN part p ON p.id = om.part_id
            WHERE om.out_id = ?
            ORDER BY om.part_id, om.id
        ''', (parsed_id,)).fetchall()
    finally:
        conn.close()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item['remaining_qty'] = max(float(item['required_qty']) - float(item['issued_qty']), 0.0)
        result.append(item)
    return result


def get_default_outsourcing_supplier(product_part_id) -> int | None:
    """返回产品最近一张委外单的加工厂 ID。"""
    parsed_id = _safe_id(product_part_id)
    if parsed_id is None:
        return None
    conn = get_connection()
    try:
        row = conn.execute(
            'SELECT supplier_id FROM outsourcing_order WHERE product_part_id = ? '
            'ORDER BY id DESC LIMIT 1',
            (parsed_id,),
        ).fetchone()
    finally:
        conn.close()
    return int(row['supplier_id']) if row else None


def get_outsourcing_supplier_defaults() -> dict[int, int]:
    """返回每个产品最近一张委外单的加工厂映射。"""
    conn = get_connection()
    try:
        rows = conn.execute('''
            SELECT o.product_part_id, o.supplier_id
            FROM outsourcing_order o
            JOIN (
                SELECT product_part_id, MAX(id) AS max_id
                FROM outsourcing_order GROUP BY product_part_id
            ) latest ON latest.max_id = o.id
        ''').fetchall()
    finally:
        conn.close()
    return {int(row['product_part_id']): int(row['supplier_id']) for row in rows}


def cancel_outsourcing_order(out_id, user_id=None) -> None:
    """取消待发料/已发料委外单；外协仓仍有本单物料时拒绝。"""
    actor = _optional_user_id(user_id)
    with transaction() as conn:
        parsed_id = _parse_id(out_id, '委外订单不存在')
        order = conn.execute(
            'SELECT id, out_no, supplier_id, status FROM outsourcing_order WHERE id = ?',
            (parsed_id,),
        ).fetchone()
        if not order:
            raise ValueError('委外订单不存在')
        status = order['status']
        if status not in ('待发料', '已发料'):
            raise ValueError(f'当前状态 {status} 不可取消')
        remaining = conn.execute('''
            SELECT 1
            FROM stock_lot sl
            JOIN warehouse w ON w.id = sl.warehouse_id
            WHERE w.code = ? AND sl.source_type = 'outsourcing_issue'
              AND sl.source_id = ? AND sl.qty > 1e-9
            LIMIT 1
        ''', (f"WH-SUB-{order['supplier_id']}", parsed_id)).fetchone()
        if remaining:
            raise ValueError('外协仓仍有物料，请先退回主仓或核销后再取消')
        conn.execute(
            "UPDATE outsourcing_order SET status = '已取消', "
            'updated_at = CURRENT_TIMESTAMP WHERE id = ?',
            (parsed_id,),
        )
        log_audit(conn, actor, 'outsourcing_order', parsed_id, 'cancel', {
            'out_no': order['out_no'],
            'from_status': status,
        })


def _parse_issue_amount(value: Any) -> float:
    error_message = '发料数量格式错误'
    if isinstance(value, bool) or value is None:
        raise ValueError(error_message)
    if isinstance(value, (int, float)):
        try:
            parsed = float(value)
        except OverflowError as exc:
            raise ValueError(error_message) from exc
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(error_message)
        try:
            parsed = float(text)
        except (ValueError, OverflowError) as exc:
            raise ValueError(error_message) from exc
    else:
        raise ValueError(error_message)
    if not math.isfinite(parsed):
        raise ValueError(error_message)
    return parsed


def issue_outsourcing_materials(out_id, issues=None, user_id=None) -> dict[str, Any]:
    """委外发料：主仓 FIFO 出库并发至加工厂外协仓；可部分发料。"""
    actor = _optional_user_id(user_id)
    with transaction() as conn:
        parsed_id = _parse_id(out_id, '委外订单不存在')
        order = conn.execute(
            'SELECT id, out_no, supplier_id, status, sales_order_id, product_part_id '
            'FROM outsourcing_order WHERE id = ?',
            (parsed_id,),
        ).fetchone()
        if not order:
            raise ValueError('委外订单不存在')
        if order['status'] != '待发料':
            raise ValueError(f"当前状态 {order['status']} 不可发料")

        material_rows = conn.execute('''
            SELECT om.id, om.part_id, om.unit_qty, om.required_qty,
                   om.issued_qty, p.part_number
            FROM outsourcing_material om
            JOIN part p ON p.id = om.part_id
            WHERE om.out_id = ?
            ORDER BY om.id
        ''', (parsed_id,)).fetchall()
        materials = {int(row['id']): row for row in material_rows}

        if issues is None:
            assignments: dict[int, float] = {}
            for material_id, row in materials.items():
                remaining = float(row['required_qty']) - float(row['issued_qty'])
                if remaining > 1e-9:
                    assignments[material_id] = remaining
        else:
            if not isinstance(issues, dict):
                raise ValueError('发料数量格式错误')
            assignments = {}
            for raw_material_id, raw_amount in issues.items():
                material_id = _parse_id(raw_material_id, '发料明细不存在')
                row = materials.get(material_id)
                if row is None:
                    raise ValueError('发料明细不存在')
                amount = _parse_issue_amount(raw_amount)
                if amount <= 0:
                    continue
                remaining = float(row['required_qty']) - float(row['issued_qty'])
                if amount > remaining + 1e-9:
                    raise ValueError(f"物料 {row['part_number']} 发料数量超过需求量")
                assignments[material_id] = amount

        if not assignments:
            raise ValueError('请填写发料数量')

        main_wh = get_or_create_main_warehouse(conn)
        sub_wh = get_or_create_subcontract_warehouse(conn, int(order['supplier_id']))
        out_no = order['out_no']
        issued: dict[int, float] = {}
        issued_by_part: dict[int, float] = {}
        issued_lots_by_part: dict[int, list[int]] = {}
        for material_id, amount in assignments.items():
            row = materials[material_id]
            part_id = int(row['part_id'])
            allocations = stock_move_fifo(
                conn, part_id=part_id, warehouse_id=main_wh, qty=amount,
                move_type='委外发料', ref_type='outsourcing_order',
                ref_id=parsed_id, operator_id=actor, notes=out_no,
            )
            if order['sales_order_id'] is not None:
                issued_by_part[part_id] = issued_by_part.get(part_id, 0.0) + amount
                issued_lots_by_part.setdefault(part_id, []).extend(
                    int(lot_id) for lot_id, _ in allocations
                )
            stock_in(
                conn, part_id=part_id, warehouse_id=sub_wh, qty=amount,
                move_type='委外发料', lot_no=f'{out_no}-{part_id}',
                supplier_id=int(order['supplier_id']), source_type='outsourcing_issue',
                source_id=parsed_id, ref_type='outsourcing_order',
                ref_id=parsed_id, operator_id=actor, notes=out_no,
            )
            conn.execute(
                'UPDATE outsourcing_material SET issued_qty = issued_qty + ? WHERE id = ?',
                (amount, material_id),
            )
            issued[material_id] = amount

        if order['sales_order_id'] is not None:
            from .demand import consume_outsourcing_demand
            consume_outsourcing_demand(
                conn, int(order['sales_order_id']),
                int(order['product_part_id']),
                issued_by_part, issued_lots_by_part,
            )

        received_row = conn.execute(
            'SELECT COALESCE(SUM(qty), 0) FROM outsourcing_receipt WHERE out_id = ?',
            (parsed_id,),
        ).fetchone()
        received_total = float(received_row[0])

        all_issued = True
        refreshed = conn.execute(
            'SELECT id, part_id, unit_qty, required_qty, issued_qty '
            'FROM outsourcing_material WHERE out_id = ? ORDER BY id',
            (parsed_id,),
        ).fetchall()
        for row in refreshed:
            issued_qty = float(row['issued_qty'])
            required_qty = float(row['required_qty'])
            loss_qty = max(0.0, issued_qty - float(row['unit_qty']) * received_total)
            if loss_qty <= 1e-9:
                loss_qty = 0.0
            conn.execute(
                'UPDATE outsourcing_material SET loss_qty = ? WHERE id = ?',
                (loss_qty, int(row['id'])),
            )
            if issued_qty < required_qty - 1e-9:
                all_issued = False

        if all_issued:
            new_status = '已发料'
            conn.execute(
                "UPDATE outsourcing_order SET status = '已发料', "
                'issued_at = COALESCE(issued_at, CURRENT_TIMESTAMP), '
                'updated_at = CURRENT_TIMESTAMP WHERE id = ?',
                (parsed_id,),
            )
        else:
            new_status = '待发料'
            conn.execute(
                'UPDATE outsourcing_order SET updated_at = CURRENT_TIMESTAMP WHERE id = ?',
                (parsed_id,),
            )

        if order['sales_order_id'] is not None:
            sales_order = conn.execute(
                'SELECT id, status FROM sales_order WHERE id = ?',
                (int(order['sales_order_id']),),
            ).fetchone()
            matching_line = conn.execute('''
                SELECT 1 FROM sales_order_line
                WHERE order_id = ? AND product_part_id = ?
                  AND shipped_qty < qty - 1e-9
                  AND status NOT IN ('部分发货', '已发货')
                LIMIT 1
            ''', (int(order['sales_order_id']), int(order['product_part_id']))).fetchone()
            if sales_order and sales_order['status'] == '已确认' and matching_line:
                conn.execute(
                    "UPDATE sales_order SET status = '生产中', updated_at = ? WHERE id = ?",
                    (datetime.now().isoformat(), int(sales_order['id'])),
                )
                conn.execute('''
                    UPDATE sales_order_line SET status = '生产中'
                    WHERE order_id = ? AND product_part_id = ?
                      AND shipped_qty < qty - 1e-9
                      AND status NOT IN ('部分发货', '已发货')
                ''', (int(sales_order['id']), int(order['product_part_id'])))
                log_audit(conn, actor, 'sales_order', int(sales_order['id']),
                          'start_production', {
                              'out_id': parsed_id,
                              'out_no': out_no,
                              'from_status': '已确认',
                              'to_status': '生产中',
                          })

        from .demand import refresh_demand_reservations
        refresh_demand_reservations(conn)

        log_audit(conn, actor, 'outsourcing_order', parsed_id, 'issue', {
            'out_no': out_no,
            'issued': {str(mid): amt for mid, amt in issued.items()},
            'status': new_status,
        })
        return {'status': new_status, 'issued': issued}


def get_outsourcing_moves(out_id) -> list[dict[str, Any]]:
    """查询委外单关联库存流水（按 id 升序），含物料/批次/仓库名称。"""
    parsed_id = _safe_id(out_id)
    if parsed_id is None:
        return []
    conn = get_connection()
    try:
        rows = conn.execute('''
            SELECT sm.*, p.internal_pn, p.part_number, p.description,
                   sl.lot_no AS lot_no,
                   fw.name AS from_warehouse_name,
                   tw.name AS to_warehouse_name
            FROM stock_move sm
            JOIN part p ON p.id = sm.part_id
            LEFT JOIN stock_lot sl ON sl.id = sm.lot_id
            LEFT JOIN warehouse fw ON fw.id = sm.from_warehouse_id
            LEFT JOIN warehouse tw ON tw.id = sm.to_warehouse_id
            WHERE sm.ref_type = 'outsourcing_order' AND sm.ref_id = ?
            ORDER BY sm.id
        ''', (parsed_id,)).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def _parse_receive_qty(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        raise ValueError('收货数量格式错误')
    if isinstance(value, (int, float)):
        try:
            parsed = float(value)
        except OverflowError as exc:
            raise ValueError('收货数量格式错误') from exc
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError('收货数量格式错误')
        try:
            parsed = float(text)
        except (ValueError, OverflowError) as exc:
            raise ValueError('收货数量格式错误') from exc
    else:
        raise ValueError('收货数量格式错误')
    if not math.isfinite(parsed):
        raise ValueError('收货数量格式错误')
    if parsed <= 0:
        raise ValueError('收货数量必须大于0')
    return parsed


def receive_outsourcing_order(out_id, qty, user_id=None, notes='') -> dict[str, Any]:
    """委外完工入库：成品入主仓，按 unit_qty × 收货量耗用外协仓批次。"""
    actor = _optional_user_id(user_id)
    clean_notes = _clean_text(notes)
    with transaction() as conn:
        parsed_id = _parse_id(out_id, '委外订单不存在')
        order = conn.execute(
            'SELECT id, out_no, supplier_id, product_part_id, qty, status '
            'FROM outsourcing_order WHERE id = ?',
            (parsed_id,),
        ).fetchone()
        if not order:
            raise ValueError('委外订单不存在')
        if order['status'] not in ('已发料', '部分完工'):
            raise ValueError(f"当前状态 {order['status']} 不可收货")

        qty_value = _parse_receive_qty(qty)
        received_row = conn.execute(
            'SELECT COALESCE(SUM(qty), 0) FROM outsourcing_receipt WHERE out_id = ?',
            (parsed_id,),
        ).fetchone()
        received_before = float(received_row[0])
        order_qty = float(order['qty'])
        if received_before + qty_value > order_qty + 1e-9:
            raise ValueError('收货数量超过委外订单数量')

        sub_row = conn.execute(
            'SELECT id FROM warehouse WHERE code = ?',
            (f"WH-SUB-{order['supplier_id']}",),
        ).fetchone()
        sub_wh = int(sub_row['id']) if sub_row else None

        materials = conn.execute('''
            SELECT om.id, om.part_id, om.unit_qty, om.required_qty, om.issued_qty,
                   p.part_number
            FROM outsourcing_material om
            JOIN part p ON p.id = om.part_id
            WHERE om.out_id = ?
            ORDER BY om.id
        ''', (parsed_id,)).fetchall()

        consumes: list[tuple[int, int, float, list[int]]] = []
        for row in materials:
            consume = float(row['unit_qty']) * qty_value
            if consume <= 1e-9:
                continue
            lots: list[Any] = []
            if sub_wh is not None:
                lots = conn.execute('''
                    SELECT id, qty FROM stock_lot
                    WHERE warehouse_id = ? AND part_id = ?
                      AND source_type = 'outsourcing_issue' AND source_id = ?
                      AND qty > 1e-9
                    ORDER BY received_at, id
                ''', (sub_wh, int(row['part_id']), parsed_id)).fetchall()
            available = sum(float(lot['qty']) for lot in lots)
            if available + 1e-9 < consume:
                raise ValueError(f"外协仓物料 {row['part_number']} 不足")
            lot_ids = [int(lot['id']) for lot in lots]
            consumes.append((int(row['id']), int(row['part_id']), consume, lot_ids))

        main_wh = get_or_create_main_warehouse(conn)
        receipt_seq = conn.execute(
            'SELECT COUNT(*) FROM outsourcing_receipt WHERE out_id = ?',
            (parsed_id,),
        ).fetchone()[0] + 1
        out_no = order['out_no']
        lot_no = f'{out_no}-R{receipt_seq:02d}'
        finished_lot_id = stock_in(
            conn, part_id=int(order['product_part_id']), warehouse_id=main_wh,
            qty=qty_value, move_type='委外入库', lot_no=lot_no,
            supplier_id=int(order['supplier_id']), source_type='outsourcing',
            source_id=parsed_id, ref_type='outsourcing_order', ref_id=parsed_id,
            operator_id=actor, notes=clean_notes or out_no,
        )

        for _material_id, part_id, consume, lot_ids in consumes:
            stock_move_fifo(
                conn, part_id=part_id, warehouse_id=int(sub_wh), qty=consume,
                move_type='委外耗用', ref_type='outsourcing_order',
                ref_id=parsed_id, operator_id=actor, notes=out_no,
                lot_ids=lot_ids,
            )

        cursor = conn.execute(
            'INSERT INTO outsourcing_receipt (out_id, qty, lot_id, received_by, notes) '
            'VALUES (?, ?, ?, ?, ?)',
            (parsed_id, qty_value, finished_lot_id, actor, clean_notes),
        )
        receipt_id = int(cursor.lastrowid)
        new_received = received_before + qty_value

        material_rows = conn.execute(
            'SELECT id, unit_qty, issued_qty FROM outsourcing_material WHERE out_id = ?',
            (parsed_id,),
        ).fetchall()
        for row in material_rows:
            loss_qty = float(row['issued_qty']) - float(row['unit_qty']) * new_received
            if loss_qty < 0:
                loss_qty = 0.0
            if abs(loss_qty) < 1e-9:
                loss_qty = 0.0
            conn.execute(
                'UPDATE outsourcing_material SET loss_qty = ? WHERE id = ?',
                (loss_qty, int(row['id'])),
            )

        if new_received >= order_qty - 1e-9:
            new_status = '已完工'
            conn.execute(
                "UPDATE outsourcing_order SET status = '已完工', "
                'completed_at = COALESCE(completed_at, CURRENT_TIMESTAMP), '
                'updated_at = CURRENT_TIMESTAMP WHERE id = ?',
                (parsed_id,),
            )
        else:
            new_status = '部分完工'
            conn.execute(
                "UPDATE outsourcing_order SET status = '部分完工', "
                'updated_at = CURRENT_TIMESTAMP WHERE id = ?',
                (parsed_id,),
            )

        from .demand import refresh_demand_reservations
        refresh_demand_reservations(conn)

        log_audit(conn, actor, 'outsourcing_order', parsed_id, 'receive', {
            'out_no': out_no,
            'receipt_id': receipt_id,
            'qty': qty_value,
            'lot_id': finished_lot_id,
            'lot_no': lot_no,
            'status': new_status,
        })
        return {
            'status': new_status,
            'receipt_id': receipt_id,
            'lot_id': finished_lot_id,
            'received_qty': float(new_received),
        }


def get_outsourcing_receipts(out_id) -> list[dict[str, Any]]:
    """查询委外完工收货记录（倒序），含成品批次号与收货人名称。"""
    parsed_id = _safe_id(out_id)
    if parsed_id is None:
        return []
    conn = get_connection()
    try:
        rows = conn.execute('''
            SELECT r.*, sl.lot_no, u.username AS received_by_name
            FROM outsourcing_receipt r
            LEFT JOIN stock_lot sl ON sl.id = r.lot_id
            LEFT JOIN users u ON u.id = r.received_by
            WHERE r.out_id = ?
            ORDER BY r.id DESC
        ''', (parsed_id,)).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]
