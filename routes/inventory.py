import math

from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from routes.auth import login_required
import models

inventory_bp = Blueprint('inventory', __name__)

PER_PAGE = 50
ADJUST_MOVE_TYPE = '库存调整'


def _positive_int(value):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


@inventory_bp.route('/stock')
@login_required
def stock_overview():
    warehouse_id = request.args.get('warehouse_id', type=int) or None
    part_id = request.args.get('part_id', type=int) or None
    page = max(request.args.get('page', 1, type=int), 1)

    warehouses = models.get_warehouses()
    lots = models.get_lots(part_id=part_id, warehouse_id=warehouse_id)
    moves, total_moves = models.get_stock_moves(
        part_id=part_id, warehouse_id=warehouse_id, page=page, per_page=PER_PAGE
    )
    total_pages = (total_moves + PER_PAGE - 1) // PER_PAGE
    selected_material = models.get_material(part_id) if part_id else None

    return render_template(
        'stock.html',
        warehouses=warehouses,
        lots=lots,
        moves=moves,
        total_moves=total_moves,
        page=page,
        total_pages=total_pages,
        warehouse_id=warehouse_id,
        part_id=part_id,
        selected_material=selected_material,
    )


@inventory_bp.route('/stock/adjust', methods=['POST'])
@login_required
def adjust_stock():
    part_id = _positive_int(request.form.get('part_id'))
    warehouse_id = _positive_int(request.form.get('warehouse_id'))
    direction = request.form.get('direction', '')
    notes = request.form.get('notes', '').strip()
    lot_id_raw = request.form.get('lot_id', '').strip()
    lot_id = _positive_int(lot_id_raw) if lot_id_raw else None
    redirect_kwargs = {'part_id': part_id} if part_id else {}

    if part_id is None or warehouse_id is None:
        flash('请选择物料和仓库', 'error')
        return redirect(url_for('inventory.stock_overview', **redirect_kwargs))
    if direction not in ('in', 'out'):
        flash('无效的调整方向', 'error')
        return redirect(url_for('inventory.stock_overview', **redirect_kwargs))
    if lot_id_raw and lot_id is None:
        flash('批次不存在', 'error')
        return redirect(url_for('inventory.stock_overview', **redirect_kwargs))
    try:
        qty = float(request.form.get('qty', ''))
    except (TypeError, ValueError):
        flash('数量格式错误', 'error')
        return redirect(url_for('inventory.stock_overview', **redirect_kwargs))
    if not math.isfinite(qty) or qty <= 0:
        flash('数量必须大于0', 'error')
        return redirect(url_for('inventory.stock_overview', **redirect_kwargs))

    if not models.get_material(part_id):
        flash('物料不存在', 'error')
        return redirect(url_for('inventory.stock_overview'))

    user_id = session.get('user_id')
    lot_no = notes or '手工调整'
    try:
        with models.transaction() as conn:
            warehouse = conn.execute(
                'SELECT id FROM warehouse WHERE id = ?', (warehouse_id,)
            ).fetchone()
            if not warehouse:
                raise ValueError('仓库不存在')

            if direction == 'in':
                new_lot_id = models.stock_in(
                    conn, part_id=part_id, warehouse_id=warehouse_id, qty=qty,
                    move_type=ADJUST_MOVE_TYPE, lot_no=lot_no,
                    source_type='adjust', ref_type='adjust',
                    operator_id=user_id, notes=notes,
                )
                detail = {
                    'direction': 'in', 'qty': qty, 'warehouse_id': warehouse_id,
                    'lot_id': new_lot_id, 'lot_no': lot_no, 'notes': notes,
                }
            else:
                detail = {
                    'direction': 'out', 'qty': qty,
                    'warehouse_id': warehouse_id, 'notes': notes,
                }
                if lot_id is not None:
                    lot = conn.execute(
                        'SELECT id, part_id, warehouse_id FROM stock_lot WHERE id = ?',
                        (lot_id,),
                    ).fetchone()
                    if not lot:
                        raise ValueError('批次不存在')
                    if lot['part_id'] != part_id or lot['warehouse_id'] != warehouse_id:
                        raise ValueError('批次不属于所选物料或仓库')
                    models.stock_out(
                        conn, lot_id=lot_id, qty=qty, move_type=ADJUST_MOVE_TYPE,
                        ref_type='adjust', operator_id=user_id, notes=notes,
                    )
                    detail['lot_id'] = lot_id
                else:
                    allocations = models.stock_move_fifo(
                        conn, part_id=part_id, warehouse_id=warehouse_id, qty=qty,
                        move_type=ADJUST_MOVE_TYPE, ref_type='adjust',
                        operator_id=user_id, notes=notes,
                    )
                    detail['allocations'] = [
                        {'lot_id': lid, 'qty': allocated} for lid, allocated in allocations
                    ]

            models.refresh_demand_reservations(conn)
            models.log_audit(conn, user_id, 'stock', part_id, 'adjust', detail)
    except ValueError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('inventory.stock_overview', **redirect_kwargs))

    label = '入库' if direction == 'in' else '出库'
    flash(f'{label}成功：{qty:g}', 'success')
    return redirect(url_for('inventory.stock_overview', part_id=part_id))


@inventory_bp.route('/materials/<int:material_id>/inventory')
@login_required
def material_inventory(material_id):
    material = models.get_material(material_id)
    if not material:
        flash('物料不存在', 'error')
        return redirect(url_for('materials.list_materials'))

    page = max(request.args.get('page', 1, type=int), 1)
    lots = models.get_lots(part_id=material_id)
    moves, total_moves = models.get_stock_moves(
        part_id=material_id, page=page, per_page=PER_PAGE
    )
    total_pages = (total_moves + PER_PAGE - 1) // PER_PAGE

    return render_template(
        'inventory_log.html',
        material=material,
        lots=lots,
        moves=moves,
        total_moves=total_moves,
        total=total_moves,
        page=page,
        total_pages=total_pages,
        warehouses=models.get_warehouses(),
    )


@inventory_bp.route('/inventory')
@login_required
def inventory_log():
    return redirect(url_for('inventory.stock_overview'))
