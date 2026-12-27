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

shipments_bp = Blueprint('shipments', __name__)
_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1
_SHIPPABLE_STATUSES = ('已确认', '生产中', '部分发货')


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


@shipments_bp.route('/shipments')
@login_required
def list_shipments():
    status = request.args.get('status', '').strip()
    customer_id = _parse_filter_id(request.args.get('customer_id'))
    sales_order_id = _parse_filter_id(request.args.get('sales_order_id'))
    search = request.args.get('search', '').strip()
    shipments = models.get_shipments(
        status=status or None,
        customer_id=customer_id,
        sales_order_id=sales_order_id,
        search=search,
    )
    return render_template(
        'shipment_list.html',
        shipments=shipments,
        customers=models.get_customers(active_only=False),
        orders=models.get_sales_orders(),
        statuses=models.SHIPMENT_STATUSES,
        current_status=status,
        customer_id=customer_id,
        sales_order_id=sales_order_id,
        search=search,
    )


@shipments_bp.route('/shipments/new', methods=['GET', 'POST'])
@login_required
def new_shipment():
    if request.method == 'POST':
        raw_order_id = request.form.get('sales_order_id', '')
        order_id = _parse_filter_id(raw_order_id)
        order = models.get_sales_order(order_id) if order_id is not None else None
        line_requests = []
        if order:
            for line in models.get_sales_order_lines(order['id']):
                raw_qty = request.form.get(f'line_qty_{line["id"]}', '')
                if not raw_qty.strip():
                    continue
                raw_lot = request.form.get(f'line_lot_{line["id"]}', '').strip()
                line_requests.append({
                    'order_line_id': line['id'],
                    'qty': raw_qty,
                    'lot_id': raw_lot or None,
                })
        notes = request.form.get('notes', '')
        try:
            shipment_id, shipment_no = models.create_shipment(
                order['id'] if order else raw_order_id,
                line_requests,
                notes=notes,
                created_by=session.get('user_id'),
            )
        except ValueError as exc:
            flash(str(exc), 'error')
            if order_id is not None:
                return redirect(url_for('shipments.new_shipment', order_id=order_id))
            return redirect(url_for('shipments.new_shipment'))
        flash(f'发货单 {shipment_no} 已创建，请确认发货', 'success')
        return redirect(
            url_for('shipments.shipment_detail', shipment_id=shipment_id)
        )

    order_id = _parse_filter_id(request.args.get('order_id'))
    selected_order = None
    if order_id is not None:
        view = models.get_sales_order_view(order_id)
        if view and view['order']['status'] in _SHIPPABLE_STATUSES:
            selected_order = view
    warehouses = models.get_warehouses()
    main_warehouse = next(
        (w for w in warehouses if w['code'] == 'WH-MAIN'),
        next((w for w in warehouses if w['type'] == 'main'), None),
    )
    lot_options = {}
    if selected_order and main_warehouse:
        for line in selected_order['lines']:
            lot_options[line['id']] = models.get_lots(
                part_id=line['product_part_id'],
                warehouse_id=main_warehouse['id'],
            )
    orders = [
        order for order in models.get_sales_orders()
        if order['status'] in _SHIPPABLE_STATUSES
    ]
    return render_template(
        'shipment_form.html',
        orders=orders,
        selected_order=selected_order,
        lot_options=lot_options,
        order_id=order_id,
        main_warehouse=main_warehouse,
    )


@shipments_bp.route('/shipments/<int:shipment_id>', methods=['GET', 'POST'])
@login_required
def shipment_detail(shipment_id):
    shipment = models.get_shipment(shipment_id)
    if not shipment:
        abort(404)
    if request.method == 'POST':
        try:
            result = models.ship_shipment(
                shipment['id'], user_id=session.get('user_id')
            )
        except ValueError as exc:
            flash(str(exc), 'error')
        else:
            flash(f'发货成功，订单状态: {result["order_status"]}', 'success')
        return redirect(
            url_for('shipments.shipment_detail', shipment_id=shipment['id'])
        )
    lines = models.get_shipment_lines(shipment['id'])
    return render_template(
        'shipment_detail.html',
        shipment=shipment,
        lines=lines,
    )
