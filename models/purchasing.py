"""采购单模型：取号、创建、审批、取消与查询。"""

import math
from datetime import datetime
from typing import Any

from .audit import log_audit
from .db import get_connection, transaction
from .inventory import get_or_create_main_warehouse, stock_in
from .sequence import next_document_number

PO_STATUSES = ['待审批', '已下单', '部分到货', '已完成', '已取消']
_CANCELLABLE_STATUSES = ('待审批', '已下单', '部分到货')
_RECEIVABLE_STATUSES = ('已下单', '部分到货')
_QTY_EPSILON = 1e-9

__all__ = [
    'PO_STATUSES',
    'resolve_po_part',
    'create_po',
    'approve_po',
    'cancel_po',
    'receive_po',
    'get_pos',
    'get_po',
    'get_po_items',
]


def _resolve_po_part(conn, part_number: str) -> dict[str, Any] | None:
    if not part_number:
        return None
    rows = conn.execute(
        'SELECT * FROM part WHERE part_number = ? OR internal_pn = ? ORDER BY id',
        (part_number, part_number),
    ).fetchall()
    if not rows:
        return None
    if len(rows) > 1:
        raise ValueError(f'料号 {part_number} 匹配到多个物料主档，请改用内部料号')
    return dict(rows[0])


def resolve_po_part(part_number: str) -> dict[str, Any] | None:
    """按 part.part_number 或 part.internal_pn 精确匹配主档；无匹配返回 None。"""
    conn = get_connection()
    try:
        return _resolve_po_part(conn, part_number)
    finally:
        conn.close()


def _parse_number(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        raise ValueError('不是有效数字')
    if isinstance(value, (int, float)):
        result = float(value)
    else:
        try:
            result = float(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError('不是有效数字') from exc
    if not math.isfinite(result):
        raise ValueError('不是有效数字')
    return result


def _resolve_item_part(conn, item: dict[str, Any], row_no: int) -> dict[str, Any]:
    material_id = item.get('material_id')
    if material_id not in (None, ''):
        row = conn.execute('SELECT * FROM part WHERE id = ?', (material_id,)).fetchone()
        if not row:
            raise ValueError(f'第 {row_no} 行：物料ID {material_id} 不存在')
        return dict(row)

    part_number = (item.get('part_number') or '').strip()
    if not part_number:
        raise ValueError(f'第 {row_no} 行：缺少料号')
    try:
        part = _resolve_po_part(conn, part_number)
    except ValueError as exc:
        raise ValueError(f'第 {row_no} 行：{exc}') from exc
    if part is None:
        raise ValueError(f'第 {row_no} 行：料号 {part_number} 未匹配到物料主档')
    return part


def _create_po(conn, supplier_id, project_id, items, notes='', ordered_at=None,
               expected_at=None, created_by=None, source_type='manual',
               source_ref='') -> tuple[int, str]:
    supplier = conn.execute(
        'SELECT id FROM supplier WHERE id = ?', (supplier_id,)
    ).fetchone()
    if not supplier:
        raise ValueError('供应商不存在')
    if project_id not in (None, ''):
        project = conn.execute(
            'SELECT id FROM project WHERE id = ?', (project_id,)
        ).fetchone()
        if not project:
            raise ValueError('项目不存在')
    if not items:
        raise ValueError('采购单至少需要一个物料行')

    resolved_items: list[dict[str, Any]] = []
    total_amount = 0.0
    for row_no, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f'第 {row_no} 行：物料数据格式错误')
        part = _resolve_item_part(conn, item, row_no)

        try:
            qty_value = _parse_number(item.get('quantity'))
        except ValueError as exc:
            raise ValueError(f'第 {row_no} 行：数量必须大于0') from exc
        if qty_value <= 0:
            raise ValueError(f'第 {row_no} 行：数量必须大于0')
        quantity = int(qty_value) if qty_value.is_integer() else qty_value

        raw_price = item.get('unit_price', 0)
        if raw_price is None:
            raw_price = 0
        try:
            unit_price = _parse_number(raw_price)
        except ValueError as exc:
            raise ValueError(f'第 {row_no} 行：单价格式错误') from exc
        if unit_price < 0:
            raise ValueError(f'第 {row_no} 行：单价不能为负数')

        total_price = quantity * unit_price
        total_amount += total_price

        master_pn = part.get('part_number') or part.get('internal_pn') or ''
        item_desc = (item.get('description') or '').strip()
        description = item_desc or (part.get('description') or '')

        resolved_items.append({
            'material_id': int(part['id']),
            'part_number': master_pn,
            'description': description,
            'quantity': quantity,
            'unit_price': unit_price,
            'total_price': total_price,
            'notes': item.get('notes', '') or '',
        })

    if ordered_at is None:
        ordered_at = datetime.now().strftime('%Y-%m-%d')

    order_number = next_document_number(conn, 'po', 'PO')
    cursor = conn.execute('''
        INSERT INTO purchase_order (
            order_number, supplier_id, project_id, status, total_amount, notes,
            ordered_at, expected_at, source_type, source_ref, created_by,
            approved_by, approved_at
        ) VALUES (?, ?, ?, '待审批', ?, ?, ?, ?, ?, ?, ?, NULL, NULL)
    ''', (
        order_number, supplier_id, project_id, total_amount, notes or '',
        ordered_at, expected_at, source_type or '', source_ref or '', created_by,
    ))
    po_id = int(cursor.lastrowid)

    for row in resolved_items:
        conn.execute('''
            INSERT INTO purchase_order_item (
                po_id, material_id, part_number, description, quantity,
                unit_price, total_price, received_qty, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
        ''', (
            po_id, row['material_id'], row['part_number'], row['description'],
            row['quantity'], row['unit_price'], row['total_price'], row['notes'],
        ))

    log_audit(conn, created_by, 'purchase_order', po_id, 'create', {
        'order_number': order_number,
        'total_amount': total_amount,
        'item_count': len(resolved_items),
    })
    return po_id, order_number


def create_po(supplier_id, project_id, items, notes='', ordered_at=None,
              expected_at=None, created_by=None, source_type='manual',
              source_ref='') -> tuple[int, str]:
    """创建采购单（整体事务）：解析主档、校验行、取号、写单与明细、写审计。"""
    with transaction() as conn:
        return _create_po(
            conn, supplier_id, project_id, items, notes=notes,
            ordered_at=ordered_at, expected_at=expected_at,
            created_by=created_by, source_type=source_type,
            source_ref=source_ref,
        )


def approve_po(po_id: int, user_id: int) -> None:
    """审批采购单：仅待审批 → 已下单，记录审批人与时间并写审计。"""
    with transaction() as conn:
        po = conn.execute(
            'SELECT * FROM purchase_order WHERE id = ?', (po_id,)
        ).fetchone()
        if not po:
            raise ValueError('采购单不存在')
        if po['status'] != '待审批':
            raise ValueError(f'当前状态 {po["status"]} 不可审批')
        now = datetime.now().isoformat()
        conn.execute('''
            UPDATE purchase_order
            SET status = '已下单', approved_by = ?, approved_at = ?, updated_at = ?
            WHERE id = ?
        ''', (user_id, now, now, po_id))
        log_audit(conn, user_id, 'purchase_order', po_id, 'approve', {
            'from_status': '待审批', 'to_status': '已下单',
        })


def cancel_po(po_id: int, user_id: int) -> None:
    """取消采购单：仅待审批/已下单/部分到货 → 已取消，并写审计。"""
    with transaction() as conn:
        po = conn.execute(
            'SELECT * FROM purchase_order WHERE id = ?', (po_id,)
        ).fetchone()
        if not po:
            raise ValueError('采购单不存在')
        if po['status'] not in _CANCELLABLE_STATUSES:
            raise ValueError(f'当前状态 {po["status"]} 不可取消')
        now = datetime.now().isoformat()
        conn.execute(
            "UPDATE purchase_order SET status = '已取消', updated_at = ? WHERE id = ?",
            (now, po_id),
        )
        log_audit(conn, user_id, 'purchase_order', po_id, 'cancel', {
            'from_status': po['status'], 'to_status': '已取消',
        })


def receive_po(po_id: int, receipts: dict[int, float], user_id: int) -> dict[str, Any]:
    """采购批次收货（整体事务）：校验后按行入库、更新已收数量与单据状态并写审计。"""
    with transaction() as conn:
        po = conn.execute(
            'SELECT * FROM purchase_order WHERE id = ?', (po_id,)
        ).fetchone()
        if not po:
            raise ValueError('采购单不存在')
        if po['status'] not in _RECEIVABLE_STATUSES:
            raise ValueError(f'当前状态「{po["status"]}」不可收货')

        if not isinstance(receipts, dict):
            raise ValueError('收货数量格式错误')
        parsed: dict[int, float] = {}
        for raw_item_id, raw_amt in receipts.items():
            try:
                item_id = int(raw_item_id)
            except (TypeError, ValueError) as exc:
                raise ValueError(f'采购单明细不存在：{raw_item_id}') from exc
            try:
                amt = _parse_number(raw_amt)
            except ValueError as exc:
                raise ValueError('收货数量格式错误') from exc
            if amt > 0:
                parsed[item_id] = parsed.get(item_id, 0.0) + amt
        if not parsed:
            raise ValueError('请填写收货数量')

        item_rows = conn.execute(
            'SELECT * FROM purchase_order_item WHERE po_id = ? ORDER BY id', (po_id,)
        ).fetchall()
        items_by_id = {int(row['id']): dict(row) for row in item_rows}

        for item_id, amt in parsed.items():
            item = items_by_id.get(item_id)
            if item is None:
                raise ValueError(f'采购单明细 {item_id} 不属于该采购单')
            if item['material_id'] is None:
                raise ValueError(f'采购单明细 {item_id} 未关联物料，无法收货')
            if float(item['received_qty']) + amt > float(item['quantity']) + _QTY_EPSILON:
                raise ValueError(f'采购单明细 {item_id} 收货数量超过采购数量')

        main_wh = get_or_create_main_warehouse(conn)
        timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
        for item_id, amt in parsed.items():
            item = items_by_id[item_id]
            stock_in(
                conn,
                part_id=item['material_id'],
                warehouse_id=main_wh,
                qty=amt,
                move_type='采购入库',
                lot_no=f'{po["order_number"]}-{item["id"]}-{timestamp}',
                supplier_id=po['supplier_id'],
                source_type='purchase',
                source_id=po_id,
                ref_type='purchase_order',
                ref_id=po_id,
                operator_id=user_id,
                notes=po['order_number'],
            )
            conn.execute(
                'UPDATE purchase_order_item SET received_qty = received_qty + ? WHERE id = ?',
                (amt, item_id),
            )

        updated_rows = conn.execute(
            'SELECT quantity, received_qty FROM purchase_order_item WHERE po_id = ?',
            (po_id,),
        ).fetchall()
        all_received = all(
            float(row['received_qty']) >= float(row['quantity']) - _QTY_EPSILON
            for row in updated_rows
        )
        new_status = '已完成' if all_received else '部分到货'
        conn.execute(
            'UPDATE purchase_order SET status = ?, updated_at = ? WHERE id = ?',
            (new_status, datetime.now().isoformat(), po_id),
        )
        from .demand import refresh_demand_reservations
        refresh_demand_reservations(conn)
        log_audit(conn, user_id, 'purchase_order', po_id, 'receive', {
            'receipts': {str(item_id): amt for item_id, amt in parsed.items()},
            'status': new_status,
        })
        return {'status': new_status, 'received': parsed}


def get_pos(project_id=None, supplier_id=None, status=None, page=1,
            per_page=50) -> tuple[list[dict[str, Any]], int]:
    """分页查询采购单（id 倒序），支持项目/供应商/状态过滤。"""
    where: list[str] = []
    params: list[Any] = []
    if project_id is not None:
        where.append('po.project_id = ?')
        params.append(project_id)
    if supplier_id is not None:
        where.append('po.supplier_id = ?')
        params.append(supplier_id)
    if status:
        where.append('po.status = ?')
        params.append(status)
    where_sql = (' WHERE ' + ' AND '.join(where)) if where else ''

    page = max(int(page), 1)
    per_page = max(int(per_page), 1)
    conn = get_connection()
    try:
        total = conn.execute(
            f'SELECT COUNT(*) FROM purchase_order po{where_sql}', params
        ).fetchone()[0]
        rows = conn.execute(f'''
            SELECT po.*, s.name AS supplier_name, p.name AS project_name,
                   u.username AS approved_by_name, c.username AS created_by_name
            FROM purchase_order po
            LEFT JOIN supplier s ON po.supplier_id = s.id
            LEFT JOIN project p ON po.project_id = p.id
            LEFT JOIN users u ON po.approved_by = u.id
            LEFT JOIN users c ON po.created_by = c.id
            {where_sql}
            ORDER BY po.id DESC
            LIMIT ? OFFSET ?
        ''', params + [per_page, (page - 1) * per_page]).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows], int(total)


def get_po(po_id) -> dict[str, Any] | None:
    """查询单张采购单（含供应商/项目/审批人名称）。"""
    conn = get_connection()
    try:
        row = conn.execute('''
            SELECT po.*, s.name AS supplier_name, p.name AS project_name,
                   u.username AS approved_by_name, c.username AS created_by_name
            FROM purchase_order po
            LEFT JOIN supplier s ON po.supplier_id = s.id
            LEFT JOIN project p ON po.project_id = p.id
            LEFT JOIN users u ON po.approved_by = u.id
            LEFT JOIN users c ON po.created_by = c.id
            WHERE po.id = ?
        ''', (po_id,)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def get_po_items(po_id) -> list[dict[str, Any]]:
    """查询采购单明细（含主档信息）。"""
    conn = get_connection()
    try:
        rows = conn.execute('''
            SELECT i.*, p.internal_pn, p.description AS part_description,
                   p.unit, p.category, p.manufacturer
            FROM purchase_order_item i
            LEFT JOIN part p ON i.material_id = p.id
            WHERE i.po_id = ?
            ORDER BY i.id
        ''', (po_id,)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]
