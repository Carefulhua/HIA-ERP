"""需求净额展开与齐套/缺口查询模型。

写入型 helper 只在调用方连接/事务内执行，不自行连接或提交；查询函数自行
打开并关闭连接。
"""

from typing import Any

from .db import get_connection

_QTY_EPSILON = 1e-9
_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1

__all__ = [
    'create_order_demands',
    'get_order_demands',
    'summarize_kitting',
    'get_shortages',
    'refresh_demand_reservations',
    'consume_outsourcing_demand',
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


def _part_path_name(row) -> str:
    if not row:
        return ''
    return row['part_number'] or row['internal_pn'] or ''


def _fetch_part_name(conn, part_id: int) -> str:
    row = conn.execute(
        'SELECT part_number, internal_pn FROM part WHERE id = ?', (part_id,)
    ).fetchone()
    if not row:
        return str(part_id)
    return _part_path_name(row)


def _main_lot_availability(conn, part_id: int) -> list[tuple[int, float]]:
    """主仓可用批次列表 [(lot_id, 可用量)]，按 (received_at, id) 排序。

    每批次可用量 = 批次数量 - 该批次全部 active 预留之和；仅保留 > 1e-9 的批次。
    """
    rows = conn.execute(
        '''
        SELECT sl.id,
               sl.qty - COALESCE((
                   SELECT SUM(r.qty) FROM reservation r
                   WHERE r.lot_id = sl.id AND r.status = 'active'
               ), 0) AS available_qty
        FROM stock_lot sl
        JOIN warehouse w ON w.id = sl.warehouse_id
        WHERE sl.part_id = ? AND w.type = 'main' AND sl.qty > 0
        ORDER BY sl.received_at, sl.id
        ''',
        (part_id,),
    ).fetchall()
    result: list[tuple[int, float]] = []
    for row in rows:
        available = float(row['available_qty'])
        if available > _QTY_EPSILON:
            result.append((int(row['id']), available))
    return result


def _insert_demand(conn, order_id: int, order_line_id: int, part_id: int,
                   qty: float, required_date: str, level: int, path: str) -> int:
    cursor = conn.execute(
        '''
        INSERT INTO demand (
            order_id, order_line_id, part_id, qty, fulfilled_qty,
            required_date, level, path
        ) VALUES (?, ?, ?, ?, 0.0, ?, ?, ?)
        ''',
        (order_id, order_line_id, part_id, qty, required_date, level, path),
    )
    return int(cursor.lastrowid)


def _reserve_for_demand_detail(conn, demand_id: int, part_id: int,
                               qty: float) -> tuple[int, float]:
    """为 demand 按批次 FIFO 写 active 预留直至覆盖 qty。

    返回 (写入行数, 本次新增预留总量)。
    """
    lots = _main_lot_availability(conn, part_id)
    remaining = float(qty)
    count = 0
    reserved_total = 0.0
    for lot_id, available in lots:
        if remaining <= _QTY_EPSILON:
            break
        take = min(available, remaining)
        if take <= _QTY_EPSILON:
            continue
        conn.execute(
            'INSERT INTO reservation (demand_id, lot_id, qty, status) '
            "VALUES (?, ?, ?, 'active')",
            (demand_id, lot_id, take),
        )
        count += 1
        reserved_total += take
        remaining -= take
    return count, reserved_total


def _reserve_for_demand(conn, demand_id: int, part_id: int, qty: float) -> int:
    """为 demand 按批次 FIFO 写 active 预留直至覆盖 qty，返回写入行数。"""
    return _reserve_for_demand_detail(conn, demand_id, part_id, qty)[0]


def _net_part(conn, order_id: int, order_line_id: int, part_id: int,
              need: float, level: int, path: str, path_ids: tuple[int, ...],
              required_date: str, counters: dict[str, int]) -> None:
    lots = _main_lot_availability(conn, part_id)
    available_total = sum(available for _, available in lots)
    covered = min(need, available_total)
    if covered > _QTY_EPSILON:
        demand_id = _insert_demand(conn, order_id, order_line_id, part_id,
                                   covered, required_date, level, path)
        counters['demand_count'] += 1
        counters['reservation_count'] += _reserve_for_demand(
            conn, demand_id, part_id, covered
        )

    remaining = need - covered
    if remaining <= _QTY_EPSILON:
        return

    bom_lines = conn.execute(
        'SELECT child_part_id, qty, loss_rate FROM product_bom_line '
        'WHERE product_part_id = ? ORDER BY sort_order, id',
        (part_id,),
    ).fetchall()
    if bom_lines:
        child_level = level + 1
        for bom_line in bom_lines:
            child_id = int(bom_line['child_part_id'])
            if child_id in path_ids:
                raise ValueError('BOM 存在循环引用')
            if child_level > 20:
                raise ValueError('BOM 层级超过 20 层')
            child_need = (
                remaining * float(bom_line['qty'])
                * (1.0 + float(bom_line['loss_rate']))
            )
            if child_need <= _QTY_EPSILON:
                continue
            child_name = _fetch_part_name(conn, child_id)
            child_path = f'{path} > {child_name}' if path else child_name
            _net_part(conn, order_id, order_line_id, child_id, child_need,
                      child_level, child_path, path_ids + (child_id,),
                      required_date, counters)
    else:
        _insert_demand(conn, order_id, order_line_id, part_id, remaining,
                       required_date, level, path)
        counters['demand_count'] += 1


def create_order_demands(conn, order_id: int) -> dict[str, int]:
    """在调用方事务内净额展开订单需求并写入 demand/reservation。

    返回 {'demand_count': int, 'reservation_count': int}；不连接、不提交。
    """
    parsed_id = _parse_id(order_id)
    if parsed_id is None:
        raise ValueError('订单不存在')
    order = conn.execute(
        'SELECT id, due_date FROM sales_order WHERE id = ?', (parsed_id,)
    ).fetchone()
    if not order:
        raise ValueError('订单不存在')
    lines = conn.execute(
        'SELECT id, product_part_id, qty, due_date FROM sales_order_line '
        'WHERE order_id = ? ORDER BY id',
        (parsed_id,),
    ).fetchall()
    if not lines:
        raise ValueError('订单至少需要一行产品')

    counters = {'demand_count': 0, 'reservation_count': 0}
    for line in lines:
        part_id = int(line['product_part_id'])
        need = float(line['qty'])
        if need <= _QTY_EPSILON:
            continue
        required_date = line['due_date'] or order['due_date'] or ''
        root_path = _fetch_part_name(conn, part_id)
        _net_part(conn, parsed_id, int(line['id']), part_id, need, 0,
                  root_path, (part_id,), required_date, counters)
    return {
        'demand_count': counters['demand_count'],
        'reservation_count': counters['reservation_count'],
    }


def _consume_demand_rows(conn, demand_rows, qty: float,
                         preferred_lot_ids=None) -> float:
    """核销给定 demand 行的 fulfilled_qty 与 active 预留，返回满足数量。"""
    remaining = float(qty)
    preferred = {int(lot_id) for lot_id in (preferred_lot_ids or [])}
    for demand in demand_rows:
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
    return float(qty) - remaining


def _consume_finished_demand(conn, order_id: int, order_line_id: int,
                             product_part_id: int, qty: float,
                             preferred_lots=None) -> float:
    """核销本订单该行成品层 demand 的 fulfilled_qty 与 active 预留。"""
    demands = conn.execute(
        'SELECT id, qty, fulfilled_qty FROM demand '
        'WHERE order_id = ? AND order_line_id = ? AND part_id = ? '
        'ORDER BY level, id',
        (order_id, order_line_id, product_part_id),
    ).fetchall()
    return _consume_demand_rows(conn, demands, qty, preferred_lots)


def consume_outsourcing_demand(conn, order_id: int, product_part_id: int,
                               issued_by_part: dict[int, float],
                               issued_lots_by_part=None) -> float:
    """委外发料核销关联订单/产品的叶子需求预留（调用方事务连接）。"""
    if not isinstance(issued_by_part, dict):
        return 0.0
    lots_map = issued_lots_by_part if isinstance(issued_lots_by_part, dict) else {}
    total = 0.0
    for part_id in sorted(issued_by_part, key=lambda value: int(value)):
        qty = float(issued_by_part[part_id])
        if qty <= _QTY_EPSILON:
            continue
        demands = conn.execute(
            '''
            SELECT d.id, d.qty, d.fulfilled_qty
            FROM demand d
            JOIN sales_order_line sol ON sol.id = d.order_line_id
            WHERE d.order_id = ? AND sol.product_part_id = ? AND d.part_id = ?
            ORDER BY d.id
            ''',
            (int(order_id), int(product_part_id), int(part_id)),
        ).fetchall()
        if not demands:
            continue
        preferred = lots_map.get(part_id) or lots_map.get(str(part_id)) or []
        total += _consume_demand_rows(conn, demands, qty, preferred)
    return total


def _reconcile_over_reserved_lots(conn) -> None:
    """将超占批次的 active 预留裁减到不超过批次数量。

    超占部分按预留 id 从新到旧释放：整行释放（status → released）优先，
    最后一行差额部分减量；仅调整 reservation，不碰 stock_lot/stock_move。
    """
    rows = conn.execute(
        '''
        SELECT sl.id AS lot_id, sl.qty AS lot_qty,
               SUM(r.qty) AS reserved_qty
        FROM stock_lot sl
        JOIN reservation r ON r.lot_id = sl.id AND r.status = 'active'
        GROUP BY sl.id
        ORDER BY sl.id
        '''
    ).fetchall()
    for row in rows:
        lot_qty = max(0.0, float(row['lot_qty']))
        excess = float(row['reserved_qty']) - lot_qty
        if excess <= _QTY_EPSILON:
            continue
        active_rows = conn.execute(
            "SELECT id, qty FROM reservation "
            "WHERE lot_id = ? AND status = 'active' ORDER BY id DESC",
            (int(row['lot_id']),),
        ).fetchall()
        for res in active_rows:
            if excess <= _QTY_EPSILON:
                break
            res_qty = float(res['qty'])
            if res_qty <= excess + _QTY_EPSILON:
                conn.execute(
                    "UPDATE reservation SET status = 'released' WHERE id = ?",
                    (int(res['id']),),
                )
                excess -= res_qty
            else:
                conn.execute(
                    'UPDATE reservation SET qty = ? WHERE id = ?',
                    (res_qty - excess, int(res['id'])),
                )
                excess = 0.0


def refresh_demand_reservations(conn) -> float:
    """在调用方事务内为已确认/生产中/部分发货订单的叶子需求补足 active 预留。

    先裁减超占批次的多余 active 预留（库存被扣减后保持每批次预留不超批次
    数量），再仅为未满足缺口按主仓批次 FIFO 新增预留（不新增 demand、不改
    fulfilled、不改 part.stock_qty、不写审计），返回本次新增预留总量。
    """
    _reconcile_over_reserved_lots(conn)
    rows = conn.execute(
        '''
        SELECT d.id, d.part_id, d.qty, d.fulfilled_qty,
               COALESCE((
                   SELECT SUM(r.qty) FROM reservation r
                   WHERE r.demand_id = d.id AND r.status = 'active'
               ), 0) AS reserved_qty
        FROM demand d
        JOIN sales_order so ON so.id = d.order_id
        WHERE so.status IN ('已确认', '生产中', '部分发货')
          AND NOT EXISTS (
              SELECT 1 FROM product_bom_line b
              WHERE b.product_part_id = d.part_id
          )
        ORDER BY CASE WHEN d.required_date IS NULL
                       OR TRIM(d.required_date) = '' THEN 1 ELSE 0 END,
                 d.required_date, d.order_id, d.id
        '''
    ).fetchall()
    added_total = 0.0
    for row in rows:
        gap = (float(row['qty']) - float(row['fulfilled_qty'])
               - float(row['reserved_qty']))
        if gap <= _QTY_EPSILON:
            continue
        _, added = _reserve_for_demand_detail(
            conn, int(row['id']), int(row['part_id']), gap
        )
        added_total += added
    return added_total


def get_order_demands(order_id: int) -> list[dict[str, Any]]:
    """按订单取需求行（含实时 active 预留/未满足量），按行/层级/id 排序。"""
    parsed_id = _parse_id(order_id)
    if parsed_id is None:
        return []
    conn = get_connection()
    try:
        rows = conn.execute(
            '''
            SELECT d.id, d.order_id, d.order_line_id, d.part_id, d.qty,
                   d.fulfilled_qty,
                   COALESCE((
                       SELECT SUM(r.qty) FROM reservation r
                       WHERE r.demand_id = d.id AND r.status = 'active'
                   ), 0) AS reserved_qty,
                   d.required_date, d.level, d.path, d.created_at,
                   p.internal_pn, p.part_number, p.description, p.unit,
                   p.item_type
            FROM demand d
            JOIN part p ON p.id = d.part_id
            WHERE d.order_id = ?
            ORDER BY d.order_line_id, d.level, d.id
            ''',
            (parsed_id,),
        ).fetchall()
    finally:
        conn.close()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        qty = float(item['qty'])
        fulfilled = float(item['fulfilled_qty'])
        reserved = float(item['reserved_qty'])
        item['qty'] = qty
        item['fulfilled_qty'] = fulfilled
        item['reserved_qty'] = reserved
        item['open_qty'] = max(0.0, qty - fulfilled - reserved)
        result.append(item)
    return result


def summarize_kitting(demand_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总齐套状态与数量：无需求/无覆盖 → 待齐套，无缺口 → 已齐套。"""
    if not demand_rows:
        return {
            'kitting_status': '待齐套',
            'required_qty': 0.0,
            'covered_qty': 0.0,
            'gap_qty': 0.0,
        }
    required = 0.0
    covered = 0.0
    gap = 0.0
    for row in demand_rows:
        qty = float(row['qty'])
        open_qty = float(row['open_qty'])
        required += qty
        gap += open_qty
        covered += qty - open_qty
    if gap <= _QTY_EPSILON:
        status = '已齐套'
    elif covered <= _QTY_EPSILON:
        status = '待齐套'
    else:
        status = '部分齐套'
    return {
        'kitting_status': status,
        'required_qty': required,
        'covered_qty': covered,
        'gap_qty': gap,
    }


def _in_transit_qty(conn, part_id: int, required_date: str) -> float:
    if not required_date:
        return 0.0
    row = conn.execute(
        '''
        SELECT COALESCE(SUM(
            CASE WHEN i.quantity - i.received_qty > 0
                 THEN i.quantity - i.received_qty ELSE 0 END
        ), 0) AS qty
        FROM purchase_order_item i
        JOIN purchase_order po ON po.id = i.po_id
        WHERE i.material_id = ?
          AND po.status IN ('已下单', '部分到货')
          AND COALESCE(po.expected_at, '') != ''
          AND po.expected_at <= ?
        ''',
        (part_id, required_date),
    ).fetchone()
    return float(row['qty']) if row else 0.0


def _get_shortages(conn, order_id: int | None = None) -> list[dict[str, Any]]:
    """在调用方连接内查询已确认订单未满足需求（缺口），不连接、不关闭。"""
    conditions = ["so.status = '已确认'"]
    params: list[Any] = []
    if order_id is not None:
        parsed_id = _parse_id(order_id)
        if parsed_id is None:
            return []
        conditions.append('d.order_id = ?')
        params.append(parsed_id)
    rows = conn.execute(
        f'''
        SELECT d.id AS demand_id, d.order_id, so.order_no, so.customer_id,
               c.name AS customer_name, d.order_line_id,
               sol.product_part_id,
               pp.internal_pn AS product_internal_pn,
               pp.part_number AS product_part_number,
               pp.description AS product_description,
               d.part_id, p.internal_pn, p.part_number, p.description,
               p.unit, p.item_type, d.level, d.path, d.required_date,
               d.qty AS required_qty, d.fulfilled_qty,
               COALESCE((
                   SELECT SUM(r.qty) FROM reservation r
                   WHERE r.demand_id = d.id AND r.status = 'active'
               ), 0) AS reserved_qty
        FROM demand d
        JOIN sales_order so ON so.id = d.order_id
        LEFT JOIN customer c ON c.id = so.customer_id
        JOIN sales_order_line sol ON sol.id = d.order_line_id
        JOIN part pp ON pp.id = sol.product_part_id
        JOIN part p ON p.id = d.part_id
        WHERE {' AND '.join(conditions)}
        ORDER BY d.order_id, d.id
        ''',
        params,
    ).fetchall()
    shortages: list[dict[str, Any]] = []
    for row in rows:
        required = float(row['required_qty'])
        fulfilled = float(row['fulfilled_qty'])
        reserved = float(row['reserved_qty'])
        gap = max(0.0, required - fulfilled - reserved)
        if gap <= _QTY_EPSILON:
            continue
        required_date = row['required_date'] or ''
        in_transit = _in_transit_qty(conn, int(row['part_id']),
                                     required_date)
        shortages.append({
            'demand_id': int(row['demand_id']),
            'order_id': int(row['order_id']),
            'order_no': row['order_no'],
            'customer_id': row['customer_id'],
            'customer_name': row['customer_name'],
            'order_line_id': int(row['order_line_id']),
            'product_part_id': int(row['product_part_id']),
            'product_internal_pn': row['product_internal_pn'],
            'product_part_number': row['product_part_number'],
            'product_description': row['product_description'],
            'part_id': int(row['part_id']),
            'internal_pn': row['internal_pn'],
            'part_number': row['part_number'],
            'description': row['description'],
            'unit': row['unit'],
            'item_type': row['item_type'],
            'level': int(row['level']) if row['level'] is not None else 0,
            'path': row['path'] or '',
            'required_date': required_date,
            'required_qty': required,
            'fulfilled_qty': fulfilled,
            'reserved_qty': reserved,
            'gap_qty': gap,
            'in_transit_qty': in_transit,
            'suggested_qty': gap,
        })
    return shortages


def get_shortages(order_id: int | None = None) -> list[dict[str, Any]]:
    """已确认订单中未满足需求（缺口）列表；在途 PO 仅作提示不占预留。"""
    conn = get_connection()
    try:
        return _get_shortages(conn, order_id)
    finally:
        conn.close()
