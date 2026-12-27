"""批次追溯模型：按库存批次聚合来源单据、关联批次与库存流水（只读）。"""

from typing import Any

from .db import get_connection

_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1

__all__ = ['trace_lot']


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


def _empty_source(doc_type: str = '', label: str = '') -> dict[str, Any]:
    return {
        'doc_type': doc_type,
        'doc_id': None,
        'label': label,
        'doc_no': '',
        'status': '',
        'supplier_name': '',
        'sales_order_no': '',
    }


def _source_doc_no(conn, source_type: str, source_id: Any) -> str:
    doc_id = _parse_id(source_id)
    if doc_id is None:
        return ''
    if source_type == 'purchase':
        row = conn.execute(
            'SELECT order_number FROM purchase_order WHERE id = ?', (doc_id,)
        ).fetchone()
        return row['order_number'] if row else ''
    if source_type in ('outsourcing', 'outsourcing_issue'):
        row = conn.execute(
            'SELECT out_no FROM outsourcing_order WHERE id = ?', (doc_id,)
        ).fetchone()
        return row['out_no'] if row else ''
    return ''


def _resolve_source(conn, source_type: str, source_id: Any) -> dict[str, Any]:
    source_type = source_type or ''
    if source_type == 'purchase':
        source = _empty_source('purchase_order', '采购订单')
        doc_id = _parse_id(source_id)
        if doc_id is None:
            return source
        row = conn.execute(
            '''
            SELECT po.id, po.order_number, po.status, s.name AS supplier_name
            FROM purchase_order po
            LEFT JOIN supplier s ON po.supplier_id = s.id
            WHERE po.id = ?
            ''',
            (doc_id,),
        ).fetchone()
        if row:
            source.update({
                'doc_id': int(row['id']),
                'doc_no': row['order_number'] or '',
                'status': row['status'] or '',
                'supplier_name': row['supplier_name'] or '',
            })
        return source
    if source_type in ('outsourcing', 'outsourcing_issue'):
        source = _empty_source('outsourcing_order', '委外单')
        doc_id = _parse_id(source_id)
        if doc_id is None:
            return source
        row = conn.execute(
            '''
            SELECT oo.id, oo.out_no, oo.status,
                   s.name AS supplier_name, so.order_no AS sales_order_no
            FROM outsourcing_order oo
            LEFT JOIN supplier s ON oo.supplier_id = s.id
            LEFT JOIN sales_order so ON oo.sales_order_id = so.id
            WHERE oo.id = ?
            ''',
            (doc_id,),
        ).fetchone()
        if row:
            source.update({
                'doc_id': int(row['id']),
                'doc_no': row['out_no'] or '',
                'status': row['status'] or '',
                'supplier_name': row['supplier_name'] or '',
                'sales_order_no': row['sales_order_no'] or '',
            })
        return source
    if source_type == 'adjust':
        return _empty_source('', '库存调整')
    if source_type == 'initial':
        return _empty_source('', '期初库存')
    return _empty_source('', '')


def _related_lot_rows(conn, *, issued: bool, out_id: int) -> list[dict[str, Any]]:
    if issued:
        rows = conn.execute(
            '''
            SELECT sl.id, sl.lot_no, sl.part_id, p.internal_pn, p.part_number,
                   p.description, w.name AS warehouse_name, w.code AS warehouse_code,
                   sl.qty, sl.source_type, sl.source_id
            FROM stock_lot sl
            JOIN part p ON sl.part_id = p.id
            JOIN warehouse w ON sl.warehouse_id = w.id
            WHERE sl.source_type = 'outsourcing_issue' AND sl.source_id = ?
            ORDER BY sl.id
            ''',
            (out_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            '''
            SELECT DISTINCT sl.id, sl.lot_no, sl.part_id, p.internal_pn,
                   p.part_number, p.description, w.name AS warehouse_name,
                   w.code AS warehouse_code, sl.qty, sl.source_type, sl.source_id
            FROM stock_move sm
            JOIN stock_lot sl ON sm.lot_id = sl.id
            JOIN part p ON sl.part_id = p.id
            JOIN warehouse w ON sl.warehouse_id = w.id
            WHERE sm.move_type = '委外发料'
              AND sm.ref_type = 'outsourcing_order' AND sm.ref_id = ?
              AND w.type = 'main'
            ORDER BY sl.id
            ''',
            (out_id,),
        ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item['id'] = int(item['id'])
        item['source_doc_no'] = _source_doc_no(
            conn, item.get('source_type') or '', item.get('source_id')
        )
        result.append(item)
    return result


def _resolve_move_ref(conn, ref_type: str, ref_id: Any) -> dict[str, Any]:
    ref_type = ref_type or ''
    parsed_id = _parse_id(ref_id)
    ref = {
        'doc_type': ref_type,
        'doc_id': parsed_id,
        'doc_no': '',
        'doc_status': '',
        'party_name': '',
        'related_order_no': '',
    }
    if parsed_id is None:
        return ref
    if ref_type == 'shipment':
        row = conn.execute(
            '''
            SELECT sh.shipment_no, sh.status, c.name AS customer_name,
                   so.order_no AS sales_order_no
            FROM shipment sh
            LEFT JOIN customer c ON sh.customer_id = c.id
            LEFT JOIN sales_order so ON sh.sales_order_id = so.id
            WHERE sh.id = ?
            ''',
            (parsed_id,),
        ).fetchone()
        if row:
            ref.update({
                'doc_no': row['shipment_no'] or '',
                'doc_status': row['status'] or '',
                'party_name': row['customer_name'] or '',
                'related_order_no': row['sales_order_no'] or '',
            })
    elif ref_type == 'outsourcing_order':
        row = conn.execute(
            '''
            SELECT oo.out_no, oo.status, s.name AS supplier_name,
                   so.order_no AS sales_order_no
            FROM outsourcing_order oo
            LEFT JOIN supplier s ON oo.supplier_id = s.id
            LEFT JOIN sales_order so ON oo.sales_order_id = so.id
            WHERE oo.id = ?
            ''',
            (parsed_id,),
        ).fetchone()
        if row:
            ref.update({
                'doc_no': row['out_no'] or '',
                'doc_status': row['status'] or '',
                'party_name': row['supplier_name'] or '',
                'related_order_no': row['sales_order_no'] or '',
            })
    elif ref_type == 'purchase_order':
        row = conn.execute(
            '''
            SELECT po.order_number, po.status, s.name AS supplier_name
            FROM purchase_order po
            LEFT JOIN supplier s ON po.supplier_id = s.id
            WHERE po.id = ?
            ''',
            (parsed_id,),
        ).fetchone()
        if row:
            ref.update({
                'doc_no': row['order_number'] or '',
                'doc_status': row['status'] or '',
                'party_name': row['supplier_name'] or '',
            })
    return ref


def trace_lot(lot_id: Any) -> dict[str, Any] | None:
    """按库存批次号返回批次信息、来源单据、关联批次与流水；非法/不存在返回 None。"""
    parsed_id = _parse_id(lot_id)
    if parsed_id is None:
        return None
    conn = get_connection()
    try:
        lot_row = conn.execute(
            '''
            SELECT sl.*, p.internal_pn, p.part_number, p.description, p.unit,
                   p.item_type, w.name AS warehouse_name,
                   w.code AS warehouse_code, w.type AS warehouse_type,
                   s.name AS supplier_name
            FROM stock_lot sl
            JOIN part p ON sl.part_id = p.id
            JOIN warehouse w ON sl.warehouse_id = w.id
            LEFT JOIN supplier s ON sl.supplier_id = s.id
            WHERE sl.id = ?
            ''',
            (parsed_id,),
        ).fetchone()
        if not lot_row:
            return None
        lot = dict(lot_row)
        source = _resolve_source(conn, lot.get('source_type') or '',
                                 lot.get('source_id'))
        origin_lots: list[dict[str, Any]] = []
        issued_lots: list[dict[str, Any]] = []
        if source['doc_type'] == 'outsourcing_order' and source['doc_id'] is not None:
            origin_lots = _related_lot_rows(
                conn, issued=False, out_id=source['doc_id'])
            issued_lots = _related_lot_rows(
                conn, issued=True, out_id=source['doc_id'])
        move_rows = conn.execute(
            '''
            SELECT sm.id, sm.move_type, sm.qty, sm.lot_id, sm.part_id,
                   sm.from_warehouse_id, sm.to_warehouse_id,
                   fw.name AS from_warehouse_name,
                   tw.name AS to_warehouse_name,
                   sm.ref_type, sm.ref_id, sm.operator_id,
                   u.username AS operator_name, sm.notes, sm.created_at
            FROM stock_move sm
            LEFT JOIN warehouse fw ON sm.from_warehouse_id = fw.id
            LEFT JOIN warehouse tw ON sm.to_warehouse_id = tw.id
            LEFT JOIN users u ON sm.operator_id = u.id
            WHERE sm.lot_id = ?
            ORDER BY sm.id
            ''',
            (parsed_id,),
        ).fetchall()
        moves: list[dict[str, Any]] = []
        for row in move_rows:
            item = dict(row)
            ref = _resolve_move_ref(conn, item.get('ref_type') or '',
                                    item.get('ref_id'))
            item.update(ref)
            moves.append(item)
        return {
            'lot': lot,
            'source': source,
            'origin_lots': origin_lots,
            'issued_lots': issued_lots,
            'moves': moves,
        }
    finally:
        conn.close()
