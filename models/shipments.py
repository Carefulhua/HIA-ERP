"""发货单模型：创建、指定/先进先出批次分配、发货出库与订单推进。"""

import math
from datetime import date, datetime
from typing import Any

from .audit import log_audit
from .db import get_connection, transaction
from .demand import refresh_demand_reservations
from .inventory import get_or_create_main_warehouse, stock_out
from .sequence import next_document_number

SHIPMENT_STATUSES = ['待发货', '已发货']
_QTY_EPSILON = 1e-9
_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1

__all__ = [
    'SHIPMENT_STATUSES',
    'create_shipment',
    'ship_shipment',
    'get_shipments',
    'get_shipment',
    'get_shipment_lines',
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


def _clean_text(value: Any) -> str:
    if value is None:
        return ''
    return str(value).strip()


def _order_lot_availability(conn, order_id: int, part_id: int) -> list[tuple[int, float]]:
    """主仓中该订单可用批次 [(lot_id, available)]，按 (received_at, id) 排序。

    可发量 = 批次数量 - 其他订单 active 预留（本订单 active 预留不扣）。
    """
    main_wh = get_or_create_main_warehouse(conn)
    rows = conn.execute(
        '''
        SELECT sl.id,
               sl.qty - COALESCE((
                   SELECT SUM(r.qty)
                   FROM reservation r
                   JOIN demand d ON d.id = r.demand_id
                   WHERE r.lot_id = sl.id AND r.status = 'active'
                     AND d.order_id != ?
               ), 0) AS available_qty
        FROM stock_lot sl
        WHERE sl.part_id = ? AND sl.warehouse_id = ? AND sl.qty > 0
        ORDER BY sl.received_at, sl.id
        ''',
        (order_id, part_id, main_wh),
    ).fetchall()
    result: list[tuple[int, float]] = []
    for row in rows:
        available = float(row['available_qty'])
        if available > _QTY_EPSILON:
            result.append((int(row['id']), available))
    return result


def _consume_finished_demand(conn, order_id: int, order_line_id: int,
                             product_part_id: int, qty: float,
                             preferred_lots: dict[int, float]) -> None:
    """核销本订单该行成品层 demand 的 fulfilled_qty 与 active 预留。"""
    demands = conn.execute(
        'SELECT id, qty, fulfilled_qty FROM demand '
        'WHERE order_id = ? AND order_line_id = ? AND part_id = ? '
        'ORDER BY level, id',
        (order_id, order_line_id, product_part_id),
    ).fetchall()
    remaining = float(qty)
    preferred = set(preferred_lots.keys())
    for demand in demands:
        if remaining <= _QTY_EPSILON:
            break
        capacity = float(demand['qty']) - float(demand['fulfilled_qty'])
        if capacity <= _QTY_EPSILON:
            continue
        take = min(remaining, capacity)
        conn.execute(
            'UPDATE demand SET fulfilled_qty = fulfilled_qty + ? WHERE id = ?',
            (take, int(demand['id'])),
        )
        to_consume = take
        reservations = conn.execute(
            "SELECT id, lot_id, qty FROM reservation "
            "WHERE demand_id = ? AND status = 'active' ORDER BY id",
            (int(demand['id']),),
        ).fetchall()
        reservations = sorted(
            reservations,
            key=lambda row: (0 if int(row['lot_id'] or 0) in preferred else 1,
                             int(row['id'])),
        )
        for res in reservations:
            if to_consume <= _QTY_EPSILON:
                break
            res_qty = float(res['qty'])
            if res_qty <= to_consume + _QTY_EPSILON:
                conn.execute(
                    "UPDATE reservation SET status = 'consumed' WHERE id = ?",
                    (int(res['id']),),
                )
                to_consume -= res_qty
            else:
                conn.execute(
                    'UPDATE reservation SET qty = ? WHERE id = ?',
                    (res_qty - to_consume, int(res['id'])),
                )
                conn.execute(
                    "INSERT INTO reservation (demand_id, lot_id, qty, status) "
                    "VALUES (?, ?, ?, 'consumed')",
                    (int(demand['id']), res['lot_id'], to_consume),
                )
                to_consume = 0.0
        remaining -= take


def create_shipment(sales_order_id, line_requests, notes='',
                    created_by=None) -> tuple[int, str]:
    """创建待发货发货单（单事务）：按订单未发数量与批次 FIFO/指定批次分配。"""
    parsed_created_by = _validate_audit_user(created_by, '创建人ID无效')
    with transaction() as conn:
        parsed_order_id = _parse_id(sales_order_id)
        order = None
        if parsed_order_id is not None:
            order = conn.execute(
                'SELECT id, customer_id, status FROM sales_order WHERE id = ?',
                (parsed_order_id,),
            ).fetchone()
        if not order:
            raise ValueError('销售订单不存在')
        if order['status'] not in ('已确认', '生产中', '部分发货'):
            raise ValueError(f'当前状态 {order["status"]} 不可创建发货单')
        if not isinstance(line_requests, (list, tuple)) or not line_requests:
            raise ValueError('请填写发货数量')

        order_lines: dict[int, Any] = {}
        requested_totals: dict[int, float] = {}
        allocated_by_lot: dict[int, float] = {}
        allocations: list[dict[str, Any]] = []
        positive_count = 0

        for row_no, request in enumerate(line_requests, 1):
            if not isinstance(request, dict):
                raise ValueError(f'第 {row_no} 行：发货数量必须大于0')
            qty = _parse_finite_number(
                request.get('qty'), f'第 {row_no} 行：发货数量必须大于0'
            )
            if qty <= 0:
                continue
            positive_count += 1
            order_line_id = _parse_id(request.get('order_line_id'))
            order_line = None
            if order_line_id is not None:
                order_line = conn.execute(
                    'SELECT id, order_id, product_part_id, qty, shipped_qty '
                    'FROM sales_order_line WHERE id = ?',
                    (order_line_id,),
                ).fetchone()
            if not order_line or int(order_line['order_id']) != parsed_order_id:
                raise ValueError(f'第 {row_no} 行：订单行不存在')
            order_lines[order_line_id] = order_line

            requested_totals[order_line_id] = (
                requested_totals.get(order_line_id, 0.0) + qty
            )
            if (float(order_line['shipped_qty']) + requested_totals[order_line_id]
                    > float(order_line['qty']) + _QTY_EPSILON):
                raise ValueError(f'第 {row_no} 行：发货数量超过未发数量')

            availability = _order_lot_availability(
                conn, parsed_order_id, int(order_line['product_part_id'])
            )
            available_map = {lot_id: available for lot_id, available in availability}
            raw_lot = request.get('lot_id')
            explicit_lot = None
            if raw_lot is not None and not (
                isinstance(raw_lot, str) and not raw_lot.strip()
            ):
                explicit_lot = _parse_id(raw_lot)
                if explicit_lot is None or explicit_lot not in available_map:
                    raise ValueError(f'第 {row_no} 行：批次库存不足')
                current = (available_map[explicit_lot]
                           - allocated_by_lot.get(explicit_lot, 0.0))
                if current + _QTY_EPSILON < qty:
                    raise ValueError(f'第 {row_no} 行：批次库存不足')
                lot_allocations = [(explicit_lot, qty)]
            else:
                remaining = qty
                lot_allocations = []
                for lot_id, available in availability:
                    if remaining <= _QTY_EPSILON:
                        break
                    current = available - allocated_by_lot.get(lot_id, 0.0)
                    if current <= _QTY_EPSILON:
                        continue
                    take = min(current, remaining)
                    lot_allocations.append((lot_id, take))
                    remaining -= take
                if remaining > _QTY_EPSILON:
                    raise ValueError(f'第 {row_no} 行：成品库存不足')

            for lot_id, take in lot_allocations:
                allocated_by_lot[lot_id] = allocated_by_lot.get(lot_id, 0.0) + take
                allocations.append({
                    'order_line_id': order_line_id,
                    'qty': take,
                    'lot_id': lot_id,
                })

        if positive_count == 0:
            raise ValueError('请填写发货数量')

        shipment_no = next_document_number(conn, 'shipment', 'SH')
        cursor = conn.execute(
            '''
            INSERT INTO shipment (
                shipment_no, sales_order_id, customer_id, ship_date,
                status, notes, created_by
            ) VALUES (?, ?, ?, '', '待发货', ?, ?)
            ''',
            (shipment_no, parsed_order_id, int(order['customer_id']),
             _clean_text(notes), parsed_created_by),
        )
        shipment_id = int(cursor.lastrowid)
        for allocation in allocations:
            conn.execute(
                'INSERT INTO shipment_line (shipment_id, order_line_id, qty, lot_id) '
                'VALUES (?, ?, ?, ?)',
                (shipment_id, allocation['order_line_id'], allocation['qty'],
                 allocation['lot_id']),
            )
        log_audit(conn, parsed_created_by, 'shipment', shipment_id, 'create', {
            'shipment_no': shipment_no,
            'sales_order_id': parsed_order_id,
            'line_count': len(allocations),
        })
        return shipment_id, shipment_no


def ship_shipment(shipment_id, user_id=None) -> dict[str, Any]:
    """确认发货（单事务）：校验未发数量与批次可用量，出库、核销预留、推进状态。"""
    parsed_user_id = _validate_audit_user(user_id, '用户ID无效')
    with transaction() as conn:
        parsed_id = _parse_id(shipment_id)
        shipment = None
        if parsed_id is not None:
            shipment = conn.execute(
                'SELECT * FROM shipment WHERE id = ?', (parsed_id,)
            ).fetchone()
        if not shipment:
            raise ValueError('发货单不存在')
        if shipment['status'] != '待发货':
            raise ValueError(f'当前状态 {shipment["status"]} 不可发货')

        order_id = int(shipment['sales_order_id'])
        order = conn.execute(
            'SELECT id, status FROM sales_order WHERE id = ?', (order_id,)
        ).fetchone()
        if not order:
            raise ValueError('销售订单不存在')
        if order['status'] not in ('已确认', '生产中', '部分发货'):
            raise ValueError(f'当前状态 {order["status"]} 不可发货')

        lines = conn.execute(
            '''
            SELECT sl.id, sl.order_line_id, sl.qty, sl.lot_id,
                   sol.order_id, sol.product_part_id, sol.qty AS line_qty,
                   sol.shipped_qty
            FROM shipment_line sl
            LEFT JOIN sales_order_line sol ON sol.id = sl.order_line_id
            WHERE sl.shipment_id = ?
            ORDER BY sl.id
            ''',
            (parsed_id,),
        ).fetchall()
        if not lines:
            raise ValueError('发货单没有明细')

        required_by_line: dict[int, float] = {}
        line_info: dict[int, Any] = {}
        required_by_part_lot: dict[tuple[int, int], float] = {}
        lot_qtys_by_line: dict[int, dict[int, float]] = {}
        for line in lines:
            if line['order_id'] is None or int(line['order_id']) != order_id:
                raise ValueError('订单行不存在')
            order_line_id = int(line['order_line_id'])
            product_id = int(line['product_part_id'])
            lot_id = int(line['lot_id'])
            qty = float(line['qty'])
            required_by_line[order_line_id] = (
                required_by_line.get(order_line_id, 0.0) + qty
            )
            line_info[order_line_id] = line
            required_by_part_lot[(product_id, lot_id)] = (
                required_by_part_lot.get((product_id, lot_id), 0.0) + qty
            )
            lot_map = lot_qtys_by_line.setdefault(order_line_id, {})
            lot_map[lot_id] = lot_map.get(lot_id, 0.0) + qty

        for order_line_id, required in required_by_line.items():
            info = line_info[order_line_id]
            if (float(info['shipped_qty']) + required
                    > float(info['line_qty']) + _QTY_EPSILON):
                raise ValueError('发货数量超过未发数量')

        availability_cache: dict[int, dict[int, float]] = {}
        for (product_id, lot_id), required in required_by_part_lot.items():
            if product_id not in availability_cache:
                availability_cache[product_id] = dict(
                    _order_lot_availability(conn, order_id, product_id)
                )
            available = availability_cache[product_id].get(lot_id, 0.0)
            if required > available + _QTY_EPSILON:
                raise ValueError('成品库存不足')

        shipment_no = shipment['shipment_no']
        for line in lines:
            stock_out(
                conn,
                lot_id=int(line['lot_id']),
                qty=float(line['qty']),
                move_type='销售出库',
                ref_type='shipment',
                ref_id=parsed_id,
                operator_id=parsed_user_id,
                notes=shipment_no,
            )

        for order_line_id, required in required_by_line.items():
            info = line_info[order_line_id]
            new_shipped = float(info['shipped_qty']) + required
            line_status = (
                '已发货' if new_shipped >= float(info['line_qty']) - _QTY_EPSILON
                else '部分发货'
            )
            conn.execute(
                'UPDATE sales_order_line SET shipped_qty = ?, status = ? WHERE id = ?',
                (new_shipped, line_status, order_line_id),
            )
            _consume_finished_demand(
                conn,
                order_id,
                order_line_id,
                int(info['product_part_id']),
                required,
                lot_qtys_by_line.get(order_line_id, {}),
            )

        ship_date = shipment['ship_date'] or date.today().isoformat()
        conn.execute(
            "UPDATE shipment SET status = '已发货', ship_date = ? WHERE id = ?",
            (ship_date, parsed_id),
        )

        order_lines = conn.execute(
            'SELECT qty, shipped_qty FROM sales_order_line WHERE order_id = ?',
            (order_id,),
        ).fetchall()
        if order_lines and all(
            float(row['shipped_qty']) >= float(row['qty']) - _QTY_EPSILON
            for row in order_lines
        ):
            new_order_status = '已完成'
        else:
            new_order_status = '部分发货'
        conn.execute(
            'UPDATE sales_order SET status = ?, updated_at = ? WHERE id = ?',
            (new_order_status, datetime.now().isoformat(), order_id),
        )

        refresh_demand_reservations(conn)
        log_audit(conn, parsed_user_id, 'shipment', parsed_id, 'ship', {
            'shipment_no': shipment_no,
            'sales_order_id': order_id,
            'order_status': new_order_status,
            'qty': sum(float(line['qty']) for line in lines),
        })
        return {'status': '已发货', 'order_status': new_order_status}


def get_shipments(status: str | None = None, customer_id=None,
                  sales_order_id=None, search: str = '') -> list[dict[str, Any]]:
    """发货单列表（id 倒序），支持状态/客户/订单/模糊搜索筛选。"""
    conn = get_connection()
    try:
        where: list[str] = []
        params: list[Any] = []
        if status:
            where.append('sh.status = ?')
            params.append(status)
        if customer_id is not None:
            parsed_customer = _parse_id(customer_id)
            if parsed_customer is None:
                return []
            where.append('sh.customer_id = ?')
            params.append(parsed_customer)
        if sales_order_id is not None:
            parsed_order = _parse_id(sales_order_id)
            if parsed_order is None:
                return []
            where.append('sh.sales_order_id = ?')
            params.append(parsed_order)
        search_text = _clean_text(search)
        if search_text:
            like = f'%{search_text}%'
            where.append(
                "(sh.shipment_no LIKE ? OR COALESCE(so.order_no, '') LIKE ? "
                "OR COALESCE(c.name, '') LIKE ?)"
            )
            params.extend([like, like, like])
        where_sql = (' WHERE ' + ' AND '.join(where)) if where else ''
        rows = conn.execute(
            f'''
            SELECT sh.*, c.name AS customer_name, so.order_no AS order_no
            FROM shipment sh
            LEFT JOIN customer c ON c.id = sh.customer_id
            LEFT JOIN sales_order so ON so.id = sh.sales_order_id
            {where_sql}
            ORDER BY sh.id DESC
            ''',
            params,
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_shipment(shipment_id) -> dict[str, Any] | None:
    """按 ID 查询发货单（含客户名/订单号）；不存在或越界返回 None。"""
    parsed_id = _parse_id(shipment_id)
    if parsed_id is None:
        return None
    conn = get_connection()
    try:
        row = conn.execute(
            '''
            SELECT sh.*, c.name AS customer_name, so.order_no AS order_no
            FROM shipment sh
            LEFT JOIN customer c ON c.id = sh.customer_id
            LEFT JOIN sales_order so ON so.id = sh.sales_order_id
            WHERE sh.id = ?
            ''',
            (parsed_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_shipment_lines(shipment_id) -> list[dict[str, Any]]:
    """发货单明细（含产品/订单行/批次信息），按明细 id 升序。"""
    parsed_id = _parse_id(shipment_id)
    if parsed_id is None:
        return []
    conn = get_connection()
    try:
        rows = conn.execute(
            '''
            SELECT sl.id, sl.shipment_id, sl.order_line_id, sl.qty, sl.lot_id,
                   lot.lot_no AS lot_no,
                   sol.product_part_id AS product_part_id,
                   p.internal_pn, p.part_number, p.description, p.unit,
                   sol.qty AS order_line_qty, sol.shipped_qty AS shipped_qty
            FROM shipment_line sl
            JOIN sales_order_line sol ON sol.id = sl.order_line_id
            JOIN part p ON p.id = sol.product_part_id
            LEFT JOIN stock_lot lot ON lot.id = sl.lot_id
            WHERE sl.shipment_id = ?
            ORDER BY sl.id
            ''',
            (parsed_id,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()
