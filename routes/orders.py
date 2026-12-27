from datetime import date
from itertools import zip_longest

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

orders_bp = Blueprint('orders', __name__)

_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1
_LINE_FIELDS = (
    'product_part_id[]',
    'qty[]',
    'unit_price[]',
    'line_due_date[]',
    'line_notes[]',
)


def _parse_filter_id(raw):
    text = (raw or '').strip()
    if not text:
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    if not _SQLITE_INT_MIN <= value <= _SQLITE_INT_MAX:
        return None
    return value


def _parse_filter_date(raw):
    text = (raw or '').strip()
    if not text:
        return None
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        return None
    return parsed.isoformat()


def _parse_order_form():
    header = {
        'customer_id': request.form.get('customer_id', ''),
        'customer_po_no': request.form.get('customer_po_no', ''),
        'order_date': request.form.get('order_date', ''),
        'due_date': request.form.get('due_date', ''),
        'notes': request.form.get('notes', ''),
    }
    columns = [request.form.getlist(name) for name in _LINE_FIELDS]
    lines = []
    for product_raw, qty_raw, price_raw, due_raw, notes_raw in zip_longest(
        *columns, fillvalue=''
    ):
        values = (product_raw, qty_raw, price_raw, due_raw, notes_raw)
        if not any(value.strip() for value in values):
            continue
        lines.append({
            'product_part_id': product_raw,
            'qty': qty_raw,
            'unit_price': price_raw if price_raw.strip() else '0',
            'due_date': due_raw,
            'notes': notes_raw,
        })
    return header, lines


@orders_bp.route('/orders')
@login_required
def list_orders():
    status = request.args.get('status', '').strip()
    customer_id = _parse_filter_id(request.args.get('customer_id'))
    search = request.args.get('search', '').strip()
    date_from = _parse_filter_date(request.args.get('date_from'))
    date_to = _parse_filter_date(request.args.get('date_to'))
    orders = models.get_sales_orders(
        status=status or None, customer_id=customer_id, search=search,
        date_from=date_from, date_to=date_to,
    )
    customers = models.get_customers(active_only=False)
    return render_template(
        'order_list.html',
        orders=orders,
        customers=customers,
        status=status,
        customer_id=customer_id,
        search=search,
        date_from=date_from or '',
        date_to=date_to or '',
        statuses=models.SALES_ORDER_STATUSES,
    )


@orders_bp.route('/orders/new', methods=['GET', 'POST'])
@login_required
def new_order():
    if request.method == 'POST':
        header, lines = _parse_order_form()
        try:
            order_id, order_no = models.create_sales_order(
                header['customer_id'],
                lines,
                customer_po_no=header['customer_po_no'],
                order_date=header['order_date'],
                due_date=header['due_date'],
                notes=header['notes'],
                created_by=session.get('user_id'),
            )
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('orders.new_order'))
        flash(f'销售订单 {order_no} 已创建', 'success')
        return redirect(
            url_for('orders.order_detail', order_id=order_id)
        )
    return render_template(
        'order_form.html',
        order=None,
        lines=[],
        customers=models.get_customers(active_only=True),
        products=models.get_products(),
        today=date.today().isoformat(),
    )


@orders_bp.route('/orders/<int:order_id>')
@login_required
def order_detail(order_id):
    view = models.get_sales_order_view(order_id)
    if not view:
        abort(404)
    order = view['order']
    return render_template(
        'order_detail.html',
        view=view,
        order=order,
        lines=view['lines'],
        demands=view['demands'],
        shortages=models.get_shortages(order_id=order['id']),
        outsourcings=models.get_outsourcing_orders(sales_order_id=order['id']),
        shipments=models.get_shipments(sales_order_id=order['id']),
    )


@orders_bp.route('/orders/<int:order_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_order(order_id):
    order = models.get_sales_order(order_id)
    if not order:
        abort(404)
    if request.method == 'POST':
        header, lines = _parse_order_form()
        try:
            result = models.update_sales_order(
                order['id'],
                header['customer_id'],
                lines,
                customer_po_no=header['customer_po_no'],
                order_date=header['order_date'],
                due_date=header['due_date'],
                notes=header['notes'],
                user_id=session.get('user_id'),
            )
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(
                url_for('orders.edit_order', order_id=order['id'])
            )
        if result['status'] == '已确认':
            flash('订单已更新，需求已重新展开', 'success')
        else:
            flash('订单已更新', 'success')
        return redirect(
            url_for('orders.order_detail', order_id=order['id'])
        )
    if order['status'] not in ('草稿', '已确认'):
        flash('当前状态不可编辑，请取消后新建', 'error')
        return redirect(
            url_for('orders.order_detail', order_id=order['id'])
        )
    return render_template(
        'order_form.html',
        order=order,
        lines=models.get_sales_order_lines(order['id']),
        customers=models.get_customers(active_only=False),
        products=models.get_products(),
        today=date.today().isoformat(),
    )


@orders_bp.route('/orders/<int:order_id>/confirm', methods=['POST'])
@login_required
def confirm_order(order_id):
    order = models.get_sales_order(order_id)
    if not order:
        abort(404)
    try:
        models.confirm_sales_order(
            order['id'], user_id=session.get('user_id')
        )
    except ValueError as exc:
        flash(str(exc), 'error')
    else:
        flash('订单已确认，需求与预留已生成', 'success')
    return redirect(url_for('orders.order_detail', order_id=order['id']))


@orders_bp.route('/orders/<int:order_id>/cancel', methods=['POST'])
@login_required
def cancel_order(order_id):
    order = models.get_sales_order(order_id)
    if not order:
        abort(404)
    try:
        models.cancel_sales_order(order['id'], user_id=session.get('user_id'))
    except ValueError as exc:
        flash(str(exc), 'error')
    else:
        flash('订单已取消', 'success')
    return redirect(url_for('orders.order_detail', order_id=order['id']))
