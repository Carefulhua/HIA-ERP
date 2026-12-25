import json
import os
import uuid
from datetime import datetime, date
from flask import Blueprint, render_template, request, redirect, url_for, flash
from routes.auth import login_required
import models
from openpyxl import load_workbook

po_bp = Blueprint('po', __name__)


@po_bp.route('/purchase-orders')
@login_required
def list_pos():
    page = request.args.get('page', 1, type=int)
    status = request.args.get('status', '')
    project_id = request.args.get('project_id', type=int)
    pos, total = models.get_pos(
        project_id=project_id or None,
        status=status or None,
        page=page,
    )
    projects = models.get_projects()
    return render_template(
        'po_list.html',
        pos=pos, total=total, page=page,
        current_status=status, current_project=project_id,
        statuses=models.PO_STATUSES,
        projects=projects,
    )


@po_bp.route('/purchase-orders/create', methods=['GET', 'POST'])
@login_required
def create_po():
    if request.method == 'POST':
        items = []
        part_numbers = request.form.getlist('part_number[]')
        quantities = request.form.getlist('quantity[]')
        unit_prices = request.form.getlist('unit_price[]')
        descriptions = request.form.getlist('description[]')
        material_ids = request.form.getlist('material_id[]')

        for i in range(len(part_numbers)):
            qty = int(quantities[i]) if i < len(quantities) else 1
            price = float(unit_prices[i]) if i < len(unit_prices) else 0
            items.append({
                'part_number': part_numbers[i],
                'description': descriptions[i] if i < len(descriptions) else '',
                'quantity': qty,
                'unit_price': price,
                'material_id': int(material_ids[i]) if i < len(material_ids) and material_ids[i] else None,
            })

        if not items:
            flash('请至少添加一个物料', 'error')
            return redirect(url_for('po.create_po'))

        ordered_at = request.form.get('ordered_at') or datetime.now().strftime('%Y-%m-%d')
        expected_at = request.form.get('expected_at') or None

        po_id, order_number = models.create_po(
            supplier_id=int(request.form['supplier_id']),
            project_id=int(request.form['project_id']) if request.form.get('project_id') else None,
            items=items,
            notes=request.form.get('notes', ''),
            ordered_at=ordered_at,
            expected_at=expected_at,
        )
        flash(f'采购订单 {order_number} 已创建', 'success')
        return redirect(url_for('po.po_detail', id=po_id))

    suppliers = models.get_suppliers()
    projects = models.get_projects()
    today = date.today().isoformat()
    return render_template('po_form.html', suppliers=suppliers, projects=projects, today=today)


@po_bp.route('/purchase-orders/<int:id>')
@login_required
def po_detail(id):
    po = models.get_po(id)
    if not po:
        flash('采购订单不存在', 'error')
        return redirect(url_for('po.list_pos'))
    items = models.get_po_items(id)
    return render_template('po_detail.html', po=po, items=items, statuses=models.PO_STATUSES)


@po_bp.route('/purchase-orders/<int:id>/status', methods=['POST'])
@login_required
def update_po_status(id):
    po = models.get_po(id)
    if not po:
        flash('采购订单不存在', 'error')
        return redirect(url_for('po.list_pos'))
    new_status = request.form.get('status', '')
    if new_status in models.PO_STATUSES:
        models.update_po_status(id, new_status)
        flash(f'订单 {po["order_number"]} 状态已更新为 {new_status}', 'success')
    return redirect(url_for('po.po_detail', id=id))


@po_bp.route('/purchase-orders/<int:id>/receive', methods=['POST'])
@login_required
def receive_items(id):
    po = models.get_po(id)
    if not po:
        flash('采购订单不存在', 'error')
        return redirect(url_for('po.list_pos'))

    items = models.get_po_items(id)
    item_qtys = request.form.getlist('item_qty[]')
    all_received = True

    for i, item in enumerate(items):
        if i < len(item_qtys) and item_qtys[i]:
            new_received = int(item_qtys[i])
            if new_received > item['quantity'] - item['received_qty']:
                new_received = item['quantity'] - item['received_qty']
            if new_received > 0:
                models.update_po_item_received(item['id'], item['received_qty'] + new_received)
                mat = models.get_material_by_part_number(po.get('project_id'), item['part_number'])
                if mat:
                    old_stock = mat['stock_qty'] or 0
                    new_stock = old_stock + new_received
                    models.update_material(mat['id'], {'stock_qty': new_stock})
                    models.add_inventory_log(
                        material_id=mat['id'],
                        project_id=po['project_id'],
                        change_qty=new_received,
                        balance_before=old_stock,
                        balance_after=new_stock,
                        log_type='采购入库',
                        reference=po['order_number'],
                    )

        if item['received_qty'] < item['quantity']:
            all_received = False

    new_status = '已完成' if all_received else '部分到货'
    models.update_po_status(id, new_status)
    flash(f'收货成功，订单状态: {new_status}', 'success')
    return redirect(url_for('po.po_detail', id=id))


UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data', 'uploads')


def _clean(val):
    if val is None:
        return ''
    return str(val).strip()


def _parse_po_excel(filepath):
    wb = load_workbook(filepath, data_only=True)
    ws = wb.active
    headers = [_clean(ws.cell(row=1, column=c).value).lower() for c in range(1, ws.max_column + 1)]

    header_map = {}
    for h in headers:
        if h in ('供应商', 'supplier'):
            header_map[h] = 'supplier_name'
        elif h in ('料号', 'part_number', 'pn'):
            header_map[h] = 'part_number'
        elif h in ('描述', 'description', 'desc'):
            header_map[h] = 'description'
        elif h in ('数量', 'quantity', 'qty'):
            header_map[h] = 'quantity'
        elif h in ('单价', 'unit_price', 'price'):
            header_map[h] = 'unit_price'
        elif h in ('项目', 'project'):
            header_map[h] = 'project_name'
        elif h in ('备注', 'notes', 'note'):
            header_map[h] = 'notes'
        elif h in ('下单日期', 'ordered_at', 'date'):
            header_map[h] = 'ordered_at'
        elif h in ('预计到货', 'expected_at', 'eta'):
            header_map[h] = 'expected_at'

    norm_headers = [header_map.get(h, '') for h in headers]
    rows = []
    for r in range(2, ws.max_row + 1):
        vals = [_clean(ws.cell(row=r, column=c).value) for c in range(1, ws.max_column + 1)]
        if not any(v for v in vals):
            continue
        row = {}
        for i, key in enumerate(norm_headers):
            if key:
                row[key] = vals[i]
        rows.append(row)
    wb.close()
    return rows


@po_bp.route('/purchase-orders/import', methods=['GET', 'POST'])
@login_required
def import_po():
    if request.method == 'POST':
        if 'file' not in request.files:
            flash('请选择Excel文件', 'error')
            return redirect(url_for('po.import_po'))

        file = request.files['file']
        if file.filename == '':
            flash('请选择文件', 'error')
            return redirect(url_for('po.import_po'))

        os.makedirs(UPLOAD_FOLDER, exist_ok=True)
        saved_name = f'po_import_{uuid.uuid4().hex}.xlsx'
        saved_path = os.path.join(UPLOAD_FOLDER, saved_name)
        file.save(saved_path)

        try:
            raw_rows = _parse_po_excel(saved_path)
        except Exception as e:
            os.remove(saved_path)
            flash(f'Excel解析失败: {str(e)}', 'error')
            return redirect(url_for('po.import_po'))
        finally:
            if os.path.exists(saved_path):
                os.remove(saved_path)

        if not raw_rows:
            flash('Excel中没有有效数据', 'error')
            return redirect(url_for('po.import_po'))

        missing_suppliers = set()
        missing_projects = set()
        created_pos = []
        errors = []

        # Group rows by supplier + project + ordered_at to create POs
        groups = {}
        for row in raw_rows:
            supplier_name = row.get('supplier_name', '').strip()
            project_name = row.get('project_name', '').strip()
            ordered_at = row.get('ordered_at', '').strip() or datetime.now().strftime('%Y-%m-%d')
            expected_at = row.get('expected_at', '').strip() or None
            group_key = (supplier_name, project_name, ordered_at)
            if group_key not in groups:
                groups[group_key] = {'items': [], 'expected_at': expected_at}
            groups[group_key]['items'].append(row)

        conn = models.get_connection()
        all_suppliers = {s['name']: s['id'] for s in models.get_suppliers()}
        all_projects = {p['name'].upper(): p['id'] for p in models.get_projects()}
        conn.close()

        for (supplier_name, project_name, ordered_at), group in groups.items():
            sid = all_suppliers.get(supplier_name)
            if not sid:
                missing_suppliers.add(supplier_name)
                continue
            pid = all_projects.get(project_name.upper()) if project_name else None
            if project_name and not pid:
                missing_projects.add(project_name)
                continue

            items = []
            for row in group['items']:
                qty = int(row.get('quantity', 0)) if row.get('quantity', '').isdigit() else 1
                try:
                    price = float(row.get('unit_price', 0))
                except ValueError:
                    price = 0.0
                items.append({
                    'part_number': row.get('part_number', ''),
                    'description': row.get('description', ''),
                    'quantity': qty,
                    'unit_price': price,
                    'notes': row.get('notes', ''),
                    'material_id': None,
                })

            notes = group['items'][0].get('notes', '') if group['items'] else ''
            try:
                po_id, order_number = models.create_po(
                    supplier_id=sid,
                    project_id=pid,
                    items=items,
                    notes=notes,
                    ordered_at=ordered_at,
                    expected_at=group['expected_at'],
                )
                created_pos.append({
                    'order_number': order_number,
                    'supplier': supplier_name,
                    'items_count': len(items),
                    'total': sum(i['unit_price'] * i['quantity'] for i in items),
                })
            except Exception as e:
                errors.append(f'{supplier_name}/{project_name}: {str(e)}')

        result = {
            'created': created_pos,
            'missing_suppliers': sorted(missing_suppliers),
            'missing_projects': sorted(missing_projects),
            'errors': errors,
            'total_rows': len(raw_rows),
        }

        return render_template('po_import.html', result=result)

    suppliers = models.get_suppliers()
    projects = models.get_projects()
    return render_template('po_import.html', suppliers=suppliers, projects=projects, result=None)
