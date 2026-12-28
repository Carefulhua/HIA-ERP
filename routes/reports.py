from flask import Blueprint, abort, flash, render_template, request
from routes.auth import login_required
import models

reports_bp = Blueprint('reports', __name__)
_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1
SOURCE_TYPE_LABELS = {
    'purchase': '采购入库',
    'outsourcing': '委外入库',
    'outsourcing_issue': '委外发料',
    'adjust': '库存调整',
    'initial': '期初库存',
}


def _safe_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    if not (_SQLITE_INT_MIN <= value <= _SQLITE_INT_MAX):
        return None
    return value


@reports_bp.route('/reports')
@login_required
def index():
    raw_days = request.args.get('days', '').strip()
    if not raw_days:
        days = 30
    else:
        try:
            if not raw_days.isascii() or not raw_days.isdigit():
                raise ValueError
            parsed_days = int(raw_days)
            if not (0 <= parsed_days <= 3650):
                raise ValueError
            days = parsed_days
        except ValueError:
            flash('呆滞天数必须为 0~3650 的整数', 'error')
            days = 30
    warehouse_id = _safe_int(request.args.get('warehouse_id'))

    warehouses = models.get_warehouses()
    try:
        stagnant = models.get_stagnant_stock(
            days=days, warehouse_id=warehouse_id)
    except ValueError as exc:
        flash(str(exc), 'error')
        stagnant = []
    shortages = models.get_shortage_report()
    kitting = models.get_kitting_report()
    for row in kitting:
        labels: list[str] = []
        for line in models.get_sales_order_lines(row['order_id']):
            label = line.get('part_number') or line.get('internal_pn') or ''
            if label and label not in labels:
                labels.append(label)
        row['product_labels'] = labels
    return render_template(
        'reports.html',
        days=days,
        warehouse_id=warehouse_id,
        warehouses=warehouses,
        stagnant=stagnant,
        shortages=shortages,
        kitting=kitting,
    )


@reports_bp.route('/reports/trace')
@login_required
def trace_lot():
    raw_id = (request.args.get('lot_id') or '').strip()
    if not raw_id:
        return render_template(
            'trace_detail.html', trace=None, lot_id='',
            source_type_labels=SOURCE_TYPE_LABELS)
    trace = models.trace_lot(raw_id)
    if trace is None:
        abort(404)
    return render_template(
        'trace_detail.html', trace=trace, lot_id=trace['lot']['id'],
        source_type_labels=SOURCE_TYPE_LABELS)
