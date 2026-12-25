from flask import Blueprint, render_template, request, redirect, url_for, flash
from routes.auth import login_required
import models

suppliers_bp = Blueprint('suppliers', __name__)


@suppliers_bp.route('/suppliers')
@login_required
def list_suppliers():
    search = request.args.get('search', '')
    suppliers = models.get_suppliers(search=search or None)
    return render_template('supplier_list.html', suppliers=suppliers, search=search)


@suppliers_bp.route('/suppliers/create', methods=['GET', 'POST'])
@login_required
def create_supplier():
    if request.method == 'POST':
        sid = models.create_supplier(
            name=request.form['name'],
            contact_person=request.form.get('contact_person', ''),
            phone=request.form.get('phone', ''),
            email=request.form.get('email', ''),
            address=request.form.get('address', ''),
            payment_terms=request.form.get('payment_terms', ''),
            rating=int(request.form.get('rating', 0)),
            notes=request.form.get('notes', ''),
        )
        flash(f'供应商 "{request.form["name"]}" 创建成功', 'success')
        return redirect(url_for('suppliers.list_suppliers'))
    return render_template('supplier_form.html')


@suppliers_bp.route('/suppliers/<int:id>/edit', methods=['GET', 'POST'])
@login_required
def edit_supplier(id):
    supplier = models.get_supplier(id)
    if not supplier:
        flash('供应商不存在', 'error')
        return redirect(url_for('suppliers.list_suppliers'))

    if request.method == 'POST':
        models.update_supplier(id, {
            'name': request.form['name'],
            'contact_person': request.form.get('contact_person', ''),
            'phone': request.form.get('phone', ''),
            'email': request.form.get('email', ''),
            'address': request.form.get('address', ''),
            'payment_terms': request.form.get('payment_terms', ''),
            'rating': int(request.form.get('rating', 0)),
            'notes': request.form.get('notes', ''),
        })
        flash('供应商已更新', 'success')
        return redirect(url_for('suppliers.list_suppliers'))

    return render_template('supplier_form.html', supplier=supplier)


@suppliers_bp.route('/suppliers/<int:id>/delete', methods=['POST'])
@login_required
def delete_supplier(id):
    supplier = models.get_supplier(id)
    if not supplier:
        flash('供应商不存在', 'error')
    else:
        models.delete_supplier(id)
        flash(f'供应商 "{supplier["name"]}" 已删除', 'success')
    return redirect(url_for('suppliers.list_suppliers'))
