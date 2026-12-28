from datetime import date

from flask import Blueprint, render_template, request, redirect, url_for, flash, session

import models
from routes.auth import login_required

planning_bp = Blueprint('planning', __name__)


@planning_bp.route('/planning')
@login_required
def planning():
    orders = models.get_sales_orders(status='已确认')
    views = []
    for order in orders:
        view = models.get_sales_order_view(order['id'])
        if view:
            views.append(view)
    return render_template(
        'planning.html',
        views=views,
        shortages=models.get_shortages(),
    )


@planning_bp.route('/planning/outsourcing-draft', methods=['POST'])
@login_required
def outsourcing_draft():
    try:
        candidate = models.get_outsourcing_draft_candidate(
            request.form.get('order_line_id', '')
        )
    except ValueError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('planning.planning'))
    product_part_id = candidate['product_part_id']
    return render_template(
        'outsourcing_form.html',
        suppliers=models.get_suppliers(),
        products=models.get_products(),
        sales_orders=models.get_sales_orders(),
        today=date.today().isoformat(),
        default_suppliers=models.get_outsourcing_supplier_defaults(),
        product_part_id=product_part_id,
        sales_order_id=candidate['order_id'],
        default_supplier_id=models.get_default_outsourcing_supplier(product_part_id),
        draft_qty=format(candidate['qty'], '.15g'),
        draft_due_date=candidate.get('due_date') or '',
        draft_candidate=candidate,
    )


@planning_bp.route('/planning/po-draft', methods=['POST'])
@login_required
def po_draft():
    if request.form.get('action') != 'save':
        draft = models.get_shortage_po_draft()
        if not draft['groups']:
            flash('当前没有缺口，无法生成采购订单草稿', 'info')
            return redirect(url_for('planning.planning'))
        return render_template(
            'po_draft.html',
            draft=draft,
            suppliers=models.get_suppliers(),
        )

    group_keys = request.form.getlist('group_key[]')
    group_suppliers = request.form.getlist('group_supplier[]')
    group_assignments = dict(zip(group_keys, group_suppliers))

    unit_prices = {}
    for key, value in request.form.items():
        if not key.startswith('unit_price_'):
            continue
        try:
            part_id = int(key[len('unit_price_'):])
        except ValueError:
            continue
        unit_prices[part_id] = value

    try:
        created = models.create_shortage_po_drafts(
            group_assignments,
            unit_prices,
            user_id=session.get('user_id'),
        )
    except ValueError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('planning.planning'))
    flash(f'已生成 {len(created)} 张采购订单草稿', 'success')
    return redirect(url_for('po.list_pos', status='待审批'))
