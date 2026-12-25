"""库存模型原语：仓库、批次、库存流水与主仓缓存。

所有写原语只接收调用方事务连接 `conn`，不 commit、不 close；
库存变化只通过 stock_move 同事务内更新 stock_lot.qty 与主仓 part.stock_qty。
"""

import math
import sqlite3
from typing import Any

from .db import get_connection

_QTY_EPSILON = 1e-9


def _validate_qty(qty: float) -> None:
    """校验库存数量：非有限数报「数量无效」，非正数报「数量必须大于0」。"""
    if not math.isfinite(qty):
        raise ValueError('数量无效')
    if qty <= 0:
        raise ValueError('数量必须大于0')


def _warehouse_is_main(conn: sqlite3.Connection, warehouse_id: int) -> bool:
    row = conn.execute(
        'SELECT type FROM warehouse WHERE id = ?', (warehouse_id,)
    ).fetchone()
    return bool(row) and row['type'] == 'main'


def _recalc_main_stock(conn: sqlite3.Connection, part_id: int) -> None:
    """按主仓批次余量重算 part.stock_qty 缓存。"""
    conn.execute('''
        UPDATE part SET stock_qty = COALESCE((
            SELECT SUM(sl.qty) FROM stock_lot sl
            JOIN warehouse w ON sl.warehouse_id = w.id
            WHERE sl.part_id = ? AND w.type = 'main'
        ), 0)
        WHERE id = ?
    ''', (part_id, part_id))


def get_warehouses() -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        rows = conn.execute('SELECT * FROM warehouse ORDER BY id').fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_lots(part_id: int | None = None, warehouse_id: int | None = None,
             include_zero: bool = False) -> list[dict[str, Any]]:
    """查询库存批次（join 主档/仓库/供应商，按批次 id 升序）。

    默认仅返回有库存批次；传 include_zero=True 连同已耗尽（qty=0）批次一起返回。
    """
    sql = '''
        SELECT sl.*, p.part_number, p.internal_pn, p.description,
               w.name AS warehouse_name, w.code AS warehouse_code,
               w.type AS warehouse_type, s.name AS supplier_name
        FROM stock_lot sl
        JOIN part p ON sl.part_id = p.id
        JOIN warehouse w ON sl.warehouse_id = w.id
        LEFT JOIN supplier s ON sl.supplier_id = s.id
    '''
    where: list[str] = []
    params: list[Any] = []
    if part_id is not None:
        where.append('sl.part_id = ?')
        params.append(part_id)
    if warehouse_id is not None:
        where.append('sl.warehouse_id = ?')
        params.append(warehouse_id)
    if not include_zero:
        where.append('sl.qty > ?')
        params.append(_QTY_EPSILON)
    if where:
        sql += ' WHERE ' + ' AND '.join(where)
    sql += ' ORDER BY sl.id'
    conn = get_connection()
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_stock_moves(part_id: int | None = None, warehouse_id: int | None = None,
                    move_type: str | None = None, page: int = 1,
                    per_page: int = 50) -> tuple[list[dict[str, Any]], int]:
    """分页查询库存流水（id 倒序）；warehouse_id 匹配调出或调入仓库。"""
    where: list[str] = []
    params: list[Any] = []
    if part_id is not None:
        where.append('sm.part_id = ?')
        params.append(part_id)
    if warehouse_id is not None:
        where.append('(sm.from_warehouse_id = ? OR sm.to_warehouse_id = ?)')
        params.extend([warehouse_id, warehouse_id])
    if move_type:
        where.append('sm.move_type = ?')
        params.append(move_type)
    where_sql = (' WHERE ' + ' AND '.join(where)) if where else ''

    page = max(int(page), 1)
    per_page = max(int(per_page), 1)
    conn = get_connection()
    try:
        total = conn.execute(
            f'SELECT COUNT(*) FROM stock_move sm{where_sql}', params
        ).fetchone()[0]
        rows = conn.execute(f'''
            SELECT sm.*, p.part_number, p.internal_pn, p.description,
                   sl.lot_no AS lot_no,
                   fw.name AS from_warehouse_name,
                   tw.name AS to_warehouse_name
            FROM stock_move sm
            JOIN part p ON sm.part_id = p.id
            LEFT JOIN stock_lot sl ON sm.lot_id = sl.id
            LEFT JOIN warehouse fw ON sm.from_warehouse_id = fw.id
            LEFT JOIN warehouse tw ON sm.to_warehouse_id = tw.id
            {where_sql}
            ORDER BY sm.id DESC
            LIMIT ? OFFSET ?
        ''', params + [per_page, (page - 1) * per_page]).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows], int(total)


def get_or_create_main_warehouse(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT id FROM warehouse WHERE code = 'WH-MAIN'").fetchone()
    if row:
        return int(row['id'])
    cur = conn.execute(
        "INSERT INTO warehouse (code, name, type) VALUES ('WH-MAIN', '主仓', 'main')"
    )
    return int(cur.lastrowid)


def get_or_create_subcontract_warehouse(conn: sqlite3.Connection, supplier_id: int) -> int:
    code = f'WH-SUB-{supplier_id}'
    row = conn.execute('SELECT id FROM warehouse WHERE code = ?', (code,)).fetchone()
    if row:
        return int(row['id'])
    supplier = conn.execute(
        'SELECT name FROM supplier WHERE id = ?', (supplier_id,)
    ).fetchone()
    if not supplier:
        raise ValueError('供应商不存在')
    cur = conn.execute(
        'INSERT INTO warehouse (code, name, type, supplier_id) '
        "VALUES (?, ?, 'subcontract', ?)",
        (code, f"外协仓-{supplier['name']}", supplier_id),
    )
    return int(cur.lastrowid)


def stock_in(conn: sqlite3.Connection, *, part_id: int, warehouse_id: int, qty: float,
             move_type: str, lot_no: str = '', supplier_id: int | None = None,
             source_type: str = '', source_id: int | None = None,
             ref_type: str = '', ref_id: int | None = None,
             operator_id: int | None = None, notes: str = '') -> int:
    """入库：新建批次并写一条调入该仓库的流水，返回 lot_id。"""
    _validate_qty(qty)
    cur = conn.execute('''
        INSERT INTO stock_lot (part_id, warehouse_id, lot_no, qty,
                               supplier_id, source_type, source_id)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    ''', (part_id, warehouse_id, lot_no, qty, supplier_id, source_type, source_id))
    lot_id = int(cur.lastrowid)
    conn.execute('''
        INSERT INTO stock_move (part_id, lot_id, move_type, qty, from_warehouse_id,
                                to_warehouse_id, ref_type, ref_id, operator_id, notes)
        VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)
    ''', (part_id, lot_id, move_type, qty, warehouse_id, ref_type, ref_id,
          operator_id, notes))
    if _warehouse_is_main(conn, warehouse_id):
        _recalc_main_stock(conn, part_id)
    return lot_id


def stock_out(conn: sqlite3.Connection, *, lot_id: int, qty: float, move_type: str,
              ref_type: str = '', ref_id: int | None = None,
              operator_id: int | None = None, notes: str = '') -> None:
    """出库：从指定批次扣减数量并写一条调出流水。"""
    _validate_qty(qty)
    lot = conn.execute(
        'SELECT id, part_id, warehouse_id, qty FROM stock_lot WHERE id = ?',
        (lot_id,)
    ).fetchone()
    if not lot:
        raise ValueError('批次不存在')
    if qty > lot['qty'] + _QTY_EPSILON:
        raise ValueError('库存不足')
    new_qty = lot['qty'] - qty
    if new_qty <= _QTY_EPSILON:
        new_qty = 0.0
    conn.execute('UPDATE stock_lot SET qty = ? WHERE id = ?', (new_qty, lot_id))
    conn.execute('''
        INSERT INTO stock_move (part_id, lot_id, move_type, qty, from_warehouse_id,
                                to_warehouse_id, ref_type, ref_id, operator_id, notes)
        VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)
    ''', (lot['part_id'], lot_id, move_type, qty, lot['warehouse_id'],
          ref_type, ref_id, operator_id, notes))
    if _warehouse_is_main(conn, lot['warehouse_id']):
        _recalc_main_stock(conn, lot['part_id'])


def stock_move_fifo(conn: sqlite3.Connection, *, part_id: int, warehouse_id: int,
                    qty: float, move_type: str, ref_type: str = '',
                    ref_id: int | None = None, operator_id: int | None = None,
                    notes: str = '', lot_ids: list[int] | None = None,
                    ) -> list[tuple[int, float]]:
    """按指定批次顺序或先进先出（received_at, id）扣减，返回 [(lot_id, 扣减量)]。"""
    _validate_qty(qty)
    if lot_ids:
        placeholders = ','.join('?' for _ in lot_ids)
        rows = conn.execute(f'''
            SELECT id, qty FROM stock_lot
            WHERE id IN ({placeholders}) AND part_id = ? AND warehouse_id = ?
        ''', list(lot_ids) + [part_id, warehouse_id]).fetchall()
        by_id = {int(r['id']): r for r in rows if r['qty'] > _QTY_EPSILON}
        lots = [by_id[lid] for lid in dict.fromkeys(lot_ids) if lid in by_id]
    else:
        lots = conn.execute('''
            SELECT id, qty FROM stock_lot
            WHERE part_id = ? AND warehouse_id = ? AND qty > ?
            ORDER BY received_at, id
        ''', (part_id, warehouse_id, _QTY_EPSILON)).fetchall()

    total = sum(float(r['qty']) for r in lots)
    if total + _QTY_EPSILON < qty:
        raise ValueError('库存不足')

    allocations: list[tuple[int, float]] = []
    remaining = float(qty)
    for lot in lots:
        if remaining <= _QTY_EPSILON:
            break
        take = min(float(lot['qty']), remaining)
        if take <= _QTY_EPSILON:
            continue
        stock_out(conn, lot_id=int(lot['id']), qty=take, move_type=move_type,
                  ref_type=ref_type, ref_id=ref_id, operator_id=operator_id,
                  notes=notes)
        allocations.append((int(lot['id']), take))
        remaining -= take
    return allocations


def migrate_initial_stock(conn: sqlite3.Connection) -> None:
    """把主仓尚无任何批次且 stock_qty > 0 的主档迁移为期初批次；幂等。"""
    main_wh = get_or_create_main_warehouse(conn)
    rows = conn.execute('''
        SELECT p.id, p.stock_qty FROM part p
        WHERE p.stock_qty > 0 AND NOT EXISTS (
            SELECT 1 FROM stock_lot sl
            WHERE sl.part_id = p.id AND sl.warehouse_id = ?
        )
        ORDER BY p.id
    ''', (main_wh,)).fetchall()
    for row in rows:
        stock_in(conn, part_id=int(row['id']), warehouse_id=main_wh,
                 qty=float(row['stock_qty']), move_type='期初', lot_no='期初',
                 source_type='initial')
