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
from naming_rules import item_type_for_big_name
from routes.auth import admin_required

products_bp = Blueprint('products', __name__)
_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1


def _parse_int_id(raw, error_message):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(error_message) from None
    if not _SQLITE_INT_MIN <= value <= _SQLITE_INT_MAX:
        raise ValueError(error_message)
    return value


def _get_product_or_404(product_id):
    product = models.get_product(product_id)
    if not product:
        abort(404)
    return product


@products_bp.route('/products')
@admin_required
def list_products():
    search = request.args.get('search', '').strip()
    item_type = request.args.get('item_type', '').strip()
    products = models.get_products(search=search, item_type=item_type or None)
    return render_template(
        'product_list.html',
        products=products,
        search=search,
        item_type=item_type,
        item_types=models.PRODUCT_ITEM_TYPES,
    )


@products_bp.route('/products/new', methods=['GET', 'POST'])
@admin_required
def new_product():
    if request.method == 'POST':
        category = request.form.get('category', '').strip()
        part_number = request.form.get('part_number', '').strip()
        description = request.form.get('description', '').strip()
        unit = request.form.get('unit', '').strip() or 'PCS'
        notes = request.form.get('notes', '').strip()
        try:
            product_id = models.create_product(
                category,
                part_number,
                description=description,
                unit=unit,
                notes=notes,
                created_by=session['user_id'],
            )
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('products.new_product'))
        flash('产品已创建', 'success')
        return redirect(
            url_for('products.product_detail', product_id=product_id)
        )

    categories = [
        category
        for category in models.get_categories()
        if item_type_for_big_name(category.get('big_name'))
        in models.PRODUCT_ITEM_TYPES
    ]
    return render_template('product_new.html', categories=categories)


@products_bp.route('/products/<int:product_id>', methods=['GET', 'POST'])
@admin_required
def product_detail(product_id):
    product = _get_product_or_404(product_id)

    if request.method == 'POST':
        action = request.form.get('action', '')
        try:
            if action == 'add_line':
                models.add_product_bom_line(
                    product_id,
                    request.form.get('child_identifier', ''),
                    qty=request.form.get('qty', '1'),
                    loss_rate=request.form.get('loss_rate', '0'),
                    notes=request.form.get('notes', ''),
                    user_id=session['user_id'],
                )
                flash('BOM 行已添加', 'success')
            elif action == 'delete_line':
                line_id = _parse_int_id(
                    request.form.get('line_id', ''), '无效的 BOM 行'
                )
                models.delete_product_bom_line(
                    line_id,
                    product_part_id=product_id,
                    user_id=session['user_id'],
                )
                flash('BOM 行已删除', 'success')
            else:
                flash('未知操作', 'error')
        except ValueError as exc:
            flash(str(exc), 'error')
        return redirect(
            url_for('products.product_detail', product_id=product_id)
        )

    bom = models.get_product_bom(product_id)
    lines = models.get_product_bom_lines(product_id)
    projects = models.get_projects()
    expanded = None
    if request.args.get('expand') == '1':
        try:
            expanded = models.expand_product_bom(product_id)
        except ValueError as exc:
            flash(str(exc), 'error')
            expanded = None
    return render_template(
        'product_detail.html',
        product=product,
        bom=bom,
        lines=lines,
        projects=projects,
        expanded=expanded,
    )


@products_bp.route('/products/<int:product_id>/sync', methods=['GET', 'POST'])
@admin_required
def product_sync(product_id):
    product = _get_product_or_404(product_id)

    if request.method == 'POST':
        project_raw = (request.form.get('project_id') or '').strip()
        try:
            project_id = _parse_int_id(project_raw, '请选择要同步的项目')
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(
                url_for('products.product_detail', product_id=product_id)
            )
        try:
            result = models.apply_project_bom_sync(
                project_id, product_id, user_id=session['user_id']
            )
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(
                url_for('products.product_detail', product_id=product_id)
            )
        flash(
            f"已同步 {result['group_count']} 个产品 / {result['line_count']} 行",
            'success',
        )
        return redirect(
            url_for('products.product_detail', product_id=product_id)
        )

    project_raw = request.args.get('project_id')
    if project_raw is None or not project_raw.strip():
        bom = models.get_product_bom(product_id)
        project_id = bom.get('project_id') if bom else None
    else:
        try:
            project_id = _parse_int_id(project_raw.strip(), '项目参数无效')
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(
                url_for('products.product_detail', product_id=product_id)
            )
    if project_id is None:
        flash('请选择要同步的项目', 'error')
        return redirect(
            url_for('products.product_detail', product_id=product_id)
        )

    try:
        preview = models.preview_project_bom_sync(project_id, product_id)
    except ValueError as exc:
        flash(str(exc), 'error')
        return redirect(
            url_for('products.product_detail', product_id=product_id)
        )
    return render_template(
        'product_sync.html',
        product=product,
        preview=preview,
        project_id=project_id,
    )
