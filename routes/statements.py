from datetime import date

from flask import (
    Blueprint,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

import models
from routes.auth import admin_required, login_required

statements_bp = Blueprint('statements', __name__)
_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1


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


@statements_bp.route('/statements')
@login_required
def list_statements():
    customer_id = _parse_filter_id(request.args.get('customer_id'))
    period = request.args.get('period', '').strip()
    status = request.args.get('status', '').strip()
    statements = models.get_statements(
        customer_id=customer_id,
        period=period or None,
        status=status or None,
    )
    return render_template(
        'statement_list.html',
        statements=statements,
        customers=models.get_customers(active_only=False),
        customer_id=customer_id,
        period=period,
        status=status,
        statuses=models.STATEMENT_STATUSES,
    )


@statements_bp.route('/statements/generate', methods=['GET', 'POST'])
@login_required
def generate_statement_route():
    if request.method == 'POST':
        try:
            statement_id, statement_no = models.generate_statement(
                request.form.get('customer_id', ''),
                request.form.get('period', ''),
                notes=request.form.get('notes', ''),
                user_id=session.get('user_id'),
            )
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('statements.generate_statement_route'))
        flash(f'对账单 {statement_no} 已生成', 'success')
        return redirect(
            url_for('statements.statement_detail', statement_id=statement_id)
        )
    return render_template(
        'statement_generate.html',
        customers=models.get_customers(active_only=False),
        period=date.today().strftime('%Y-%m'),
    )


@statements_bp.route('/statements/<int:statement_id>')
@login_required
def statement_detail(statement_id):
    statement = models.get_statement(statement_id)
    if not statement:
        abort(404)
    return render_template(
        'statement_detail.html',
        statement=statement,
        lines=models.get_statement_lines(statement['id']),
    )


@statements_bp.route('/statements/<int:statement_id>/confirm', methods=['POST'])
@admin_required
def confirm_statement_route(statement_id):
    statement = models.get_statement(statement_id)
    if not statement:
        abort(404)
    try:
        models.confirm_statement(
            statement['id'], user_id=session.get('user_id')
        )
    except ValueError as exc:
        flash(str(exc), 'error')
    else:
        flash('对账单已确认并锁定', 'success')
    return redirect(
        url_for('statements.statement_detail', statement_id=statement['id'])
    )


@statements_bp.route('/statements/<int:statement_id>/export')
@login_required
def export_statement(statement_id):
    try:
        buffer, filename = models.build_statement_workbook(statement_id)
    except ValueError:
        abort(404)
    return send_file(
        buffer,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=filename,
    )
