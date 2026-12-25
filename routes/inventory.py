from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash
from routes.auth import login_required
import models

inventory_bp = Blueprint('inventory', __name__)


@inventory_bp.route('/materials/<int:material_id>/inventory')
@login_required
def material_inventory(material_id):
    material = models.get_material(material_id)
    if not material:
        flash('物料不存在', 'error')
        return redirect(url_for('materials.list_materials'))
    logs = models.get_inventory_logs(material_id)
    return render_template(
        'inventory_log.html',
        material=material,
        logs=logs,
        log_types=models.INVENTORY_LOG_TYPES,
    )


@inventory_bp.route('/materials/<int:material_id>/adjust', methods=['POST'])
@login_required
def adjust_stock(material_id):
    material = models.get_material(material_id)
    if not material:
        flash('物料不存在', 'error')
        return redirect(url_for('materials.list_materials'))

    try:
        change_qty = int(request.form.get('change_qty', 0) or 0)
    except ValueError:
        flash('数量格式错误', 'warning')
        return redirect(url_for('inventory.material_inventory', material_id=material_id))
    log_type = request.form.get('log_type', '调整')
    reference = request.form.get('reference', '')

    if change_qty == 0:
        flash('变动数量不能为0', 'warning')
        return redirect(url_for('inventory.material_inventory', material_id=material_id))

    old_stock = material['stock_qty'] or 0
    new_stock = old_stock + change_qty

    models.update_material(material_id, {'stock_qty': new_stock})
    models.add_inventory_log(
        material_id=material_id,
        project_id=material['project_id'],
        change_qty=change_qty,
        balance_before=old_stock,
        balance_after=new_stock,
        log_type=log_type,
        reference=reference,
    )

    direction = '入库' if change_qty > 0 else '出库'
    flash(f'{direction}成功: {abs(change_qty)} 个 (库存: {old_stock} → {new_stock})', 'success')
    return redirect(url_for('inventory.material_inventory', material_id=material_id))


@inventory_bp.route('/inventory')
@login_required
def inventory_log():
    page = request.args.get('page', 1, type=int)
    per_page = 50
    project_id = request.args.get('project_id', type=int)
    log_type = request.args.get('type', '')

    conn = models.get_connection()
    conditions = []
    params = []
    if project_id:
        conditions.append('l.project_id = ?')
        params.append(project_id)
    if log_type:
        conditions.append('l.type = ?')
        params.append(log_type)
    where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''

    total = conn.execute(
        f'SELECT COUNT(*) FROM inventory_log l{where}', params
    ).fetchone()[0]

    offset = (page - 1) * per_page
    rows = conn.execute(
        f'''SELECT l.*, m.part_number, m.description as material_description, p.name as project_name
            FROM inventory_log l
            LEFT JOIN part m ON l.material_id = m.id
            LEFT JOIN project p ON l.project_id = p.id
            {where}
            ORDER BY l.id DESC LIMIT ? OFFSET ?''',
        params + [per_page, offset]
    ).fetchall()
    conn.close()

    logs = [dict(r) for r in rows]
    projects = models.get_projects()
    total_pages = (total + per_page - 1) // per_page

    return render_template(
        'inventory_log.html',
        logs=logs, total=total, page=page, total_pages=total_pages,
        projects=projects, log_types=models.INVENTORY_LOG_TYPES,
        current_type=log_type, current_project=project_id,
    )
