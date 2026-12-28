import math
from datetime import date

from flask import (
    Blueprint,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import models
from routes.auth import login_required

outsourcing_bp = Blueprint('outsourcing', __name__)


def _optional_int(raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    if not -(2 ** 63) <= value <= 2 ** 63 - 1:
        return None
    return value


def _prefill_qty(raw):
    if not isinstance(raw, str):
        return ''
    text = raw.strip()
    if not text:
        return ''
    try:
        value = float(text)
    except (TypeError, ValueError, OverflowError):
        return ''
    if not math.isfinite(value) or value <= 0:
        return ''
    return format(value, '.15g')


@outsourcing_bp.route('/outsourcing')
@login_required
def list_outsourcing():
    status = request.args.get('status', '').strip()
    supplier_id = _optional_int(request.args.get('supplier_id'))
    search = request.args.get('search', '').strip()
    orders = models.get_outsourcing_orders(
        status=status or None,
        supplier_id=supplier_id,
        search=search,
    )
    return render_template(
        'outsourcing_list.html',
        orders=orders,
        suppliers=models.get_suppliers(),
        statuses=models.OUTSOURCING_STATUSES,
        current_status=status,
        supplier_id=supplier_id,
        search=search,
    )


@outsourcing_bp.route('/outsourcing/new', methods=['GET', 'POST'])
@login_required
def new_outsourcing():
    if request.method == 'POST':
        try:
            out_id, out_no = models.create_outsourcing_order(
                request.form.get('supplier_id', ''),
                request.form.get('product_part_id', ''),
                request.form.get('qty', ''),
                sales_order_id=(request.form.get('sales_order_id', '').strip() or None),
                due_date=request.form.get('due_date', ''),
                notes=request.form.get('notes', ''),
                created_by=session.get('user_id'),
            )
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('outsourcing.new_outsourcing'))
        flash(f'委外订单 {out_no} 已创建', 'success')
        return redirect(url_for('outsourcing.outsourcing_detail', out_id=out_id))

    product_part_id = _optional_int(request.args.get('product_part_id'))
    sales_order_id = _optional_int(request.args.get('sales_order_id'))
    draft_qty = _prefill_qty(request.args.get('qty'))
    default_supplier_id = None
    if product_part_id is not None:
        default_supplier_id = models.get_default_outsourcing_supplier(product_part_id)
    return render_template(
        'outsourcing_form.html',
        suppliers=models.get_suppliers(),
        products=models.get_products(),
        sales_orders=models.get_sales_orders(),
        today=date.today().isoformat(),
        default_suppliers=models.get_outsourcing_supplier_defaults(),
        product_part_id=product_part_id,
        sales_order_id=sales_order_id,
        default_supplier_id=default_supplier_id,
        draft_qty=draft_qty,
        draft_due_date='',
        draft_candidate=None,
    )


@outsourcing_bp.route('/outsourcing/<int:out_id>')
@login_required
def outsourcing_detail(out_id):
    order = models.get_outsourcing_order(out_id)
    if not order:
        abort(404)
    materials = models.get_outsourcing_materials(out_id)
    receipts = models.get_outsourcing_receipts(out_id)
    moves = models.get_outsourcing_moves(out_id)
    sub_code = f"WH-SUB-{order['supplier_id']}"
    sub_warehouse = next(
        (w for w in models.get_warehouses() if w['code'] == sub_code), None
    )
    return render_template(
        'outsourcing_detail.html',
        order=order,
        materials=materials,
        receipts=receipts,
        moves=moves,
        sub_warehouse=sub_warehouse,
    )


@outsourcing_bp.route('/outsourcing/<int:out_id>/issue', methods=['POST'])
@login_required
def issue_outsourcing(out_id):
    if not models.get_outsourcing_order(out_id):
        abort(404)
    issues = {}
    for material in models.get_outsourcing_materials(out_id):
        raw = request.form.get(f"issue_qty_{material['id']}", '')
        if raw.strip():
            issues[material['id']] = raw
    try:
        result = models.issue_outsourcing_materials(
            out_id, issues, user_id=session.get('user_id')
        )
    except ValueError as exc:
        flash(str(exc), 'error')
    else:
        flash(f"发料成功，订单状态: {result['status']}", 'success')
    return redirect(url_for('outsourcing.outsourcing_detail', out_id=out_id))


@outsourcing_bp.route('/outsourcing/<int:out_id>/receive', methods=['POST'])
@login_required
def receive_outsourcing(out_id):
    if not models.get_outsourcing_order(out_id):
        abort(404)
    try:
        result = models.receive_outsourcing_order(
            out_id,
            request.form.get('qty', ''),
            user_id=session.get('user_id'),
            notes=request.form.get('notes', ''),
        )
    except ValueError as exc:
        flash(str(exc), 'error')
    else:
        flash(f"完工入库成功，订单状态: {result['status']}", 'success')
    return redirect(url_for('outsourcing.outsourcing_detail', out_id=out_id))


@outsourcing_bp.route('/outsourcing/<int:out_id>/cancel', methods=['POST'])
@login_required
def cancel_outsourcing(out_id):
    if not models.get_outsourcing_order(out_id):
        abort(404)
    try:
        models.cancel_outsourcing_order(out_id, user_id=session.get('user_id'))
    except ValueError as exc:
        flash(str(exc), 'error')
    else:
        flash('委外订单已取消', 'success')
    return redirect(url_for('outsourcing.outsourcing_detail', out_id=out_id))
