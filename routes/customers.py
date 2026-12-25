from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

import models
from routes.auth import login_required

customers_bp = Blueprint('customers', __name__)


def _get_customer_or_404(customer_id):
    customer = models.get_customer(customer_id)
    if not customer:
        abort(404)
    return customer


@customers_bp.route('/customers')
@login_required
def list_customers():
    search = request.args.get('search', '').strip()
    customers = models.get_customers(search=search)
    return render_template(
        'customer_list.html', customers=customers, search=search
    )


@customers_bp.route('/customers/new', methods=['GET', 'POST'])
@login_required
def create_customer():
    if request.method == 'POST':
        try:
            models.create_customer(
                request.form.get('name', ''),
                contact_person=request.form.get('contact_person', ''),
                phone=request.form.get('phone', ''),
                email=request.form.get('email', ''),
                address=request.form.get('address', ''),
                payment_terms=request.form.get('payment_terms', ''),
                notes=request.form.get('notes', ''),
            )
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('customers.create_customer'))
        flash('客户已创建', 'success')
        return redirect(url_for('customers.list_customers'))
    return render_template('customer_form.html', customer=None)


@customers_bp.route('/customers/<int:customer_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_customer(customer_id):
    customer = _get_customer_or_404(customer_id)
    if request.method == 'POST':
        try:
            models.update_customer(
                customer['id'],
                request.form.get('name', ''),
                contact_person=request.form.get('contact_person', ''),
                phone=request.form.get('phone', ''),
                email=request.form.get('email', ''),
                address=request.form.get('address', ''),
                payment_terms=request.form.get('payment_terms', ''),
                notes=request.form.get('notes', ''),
            )
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(
                url_for('customers.edit_customer', customer_id=customer['id'])
            )
        flash('客户已更新', 'success')
        return redirect(url_for('customers.list_customers'))
    return render_template('customer_form.html', customer=customer)
