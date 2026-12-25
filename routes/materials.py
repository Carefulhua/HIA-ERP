from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, session
from routes.auth import login_required, admin_required, can_approve
import models

materials_bp = Blueprint('materials', __name__)


@materials_bp.route('/materials')
@login_required
def list_materials():
    page = request.args.get('page', 1, type=int)
    project_id = request.args.get('project_id', type=int)
    status = request.args.get('status', '')
    lifecycle = request.args.get('lifecycle', '')
    search = request.args.get('search', '')
    category = request.args.get('category', '')
    include_inactive = request.args.get('show_inactive', '') == '1'

    materials, total = models.get_materials(
        project_id=project_id,
        status=status if status else None,
        lifecycle=lifecycle if lifecycle else None,
        search=search if search else None,
        category=category if category else None,
        page=page,
        per_page=50,
        include_inactive=include_inactive,
    )

    total_pages = (total + 50 - 1) // 50
    projects = models.get_projects()

    return render_template(
        'materials.html',
        materials=materials,
        projects=projects,
        page=page,
        total_pages=total_pages,
        total=total,
        current_project_id=project_id,
        current_status=status,
        current_lifecycle=lifecycle,
        current_search=search,
        current_category=category,
        show_inactive=include_inactive,
        lifecycle_list=models.LIFECYCLE_STATUS,
        category_list=models.get_category_mid_names(),
    )


@materials_bp.route('/material/new', methods=['GET', 'POST'])
@login_required
def new_material():
    if request.method == 'POST':
        part_number = request.form.get('part_number', '').strip()
        category = request.form.get('category', '').strip()
        if not part_number:
            flash('名称不能为空', 'error')
            return redirect(url_for('materials.new_material'))
        internal_pn = request.form.get('internal_pn', '').strip()
        if not internal_pn and category:
            internal_pn = models.generate_internal_pn(category)
        if internal_pn and models.get_part_by_internal_pn(internal_pn):
            flash(f'内部料号 {internal_pn} 已存在', 'error')
            return redirect(url_for('materials.new_material'))
        fields = {k: request.form.get(k, '').strip() for k in (
            'description', 'supplier', 'supplier_pn', 'unit',
            'symbol_name', 'footprint', 'symbol_lib', 'footprint_lib', 'notes',
        )}
        fields['part_number'] = part_number
        fields['category'] = category
        fields['internal_pn'] = internal_pn
        fields['created_by'] = session.get('user_id')
        new_id = models.create_material(None, fields)
        flash(f'物料已创建{f"（{internal_pn}）" if internal_pn else ""}，待审批通过后生效', 'success')
        return redirect(url_for('materials.material_detail', material_id=new_id))

    return render_template(
        'material_new.html',
        categories=models.get_categories(),
        preset_category=request.args.get('category', ''),
        preset_pn=request.args.get('pn', ''),
        lifecycle_list=models.LIFECYCLE_STATUS,
    )


@materials_bp.route('/material/api/categories')
@login_required
def material_categories():
    """返回命名规则分类列表（含编码前缀/示例/是否有Q-U属性）"""
    return jsonify(models.get_categories())


@materials_bp.route('/material/api/generate-internal-pn')
@login_required
def generate_internal_pn():
    """按分类生成内部料号：6位前缀 + category 表 last_seq 事务递增（4位）"""
    category = request.args.get('category', '').strip()
    if not category:
        return jsonify({'error': '分类不能为空'}), 400

    rule = next((r for r in models.get_categories() if r['category'] == category), None)
    if not rule:
        return jsonify({'error': f'分类「{category}」不在命名规则中'}), 400

    return jsonify({
        'category': rule['category'],
        'prefix': rule['prefix'],
        'internal_pn': models.generate_internal_pn(category),
    })


@materials_bp.route('/material/<int:material_id>/toggle_active', methods=['POST'])
@admin_required
def toggle_material_active(material_id):
    material = models.get_material(material_id)
    if not material:
        flash('物料不存在', 'error')
        return redirect(url_for('materials.list_materials'))

    if material.get('is_active', 1):
        models.set_material_active(material_id, 0)
        models.record_audit(session['user_id'], 'part', material_id, 'deactivate')
        flash('物料已作废', 'success')
    else:
        models.set_material_active(material_id, 1)
        models.record_audit(session['user_id'], 'part', material_id, 'activate')
        flash('物料已恢复', 'success')
    return redirect(url_for('materials.material_detail', material_id=material_id))


@materials_bp.route('/material/<int:material_id>/approve', methods=['POST'])
@login_required
def approve_material(material_id):
    user = models.get_user(session['user_id'])
    if not can_approve(user):
        flash('无权审批：仅 admin 或审批角色可操作', 'error')
        return redirect(url_for('materials.material_detail', material_id=material_id))
    comment = request.form.get('review_comment', '').strip()
    if models.review_part(material_id, True, session['user_id'], comment):
        models.record_audit(session['user_id'], 'part', material_id, 'approve',
                            {'comment': comment})
        flash('已批准，物料生效', 'success')
    else:
        flash('审批失败：物料不存在或非待审批状态', 'error')
    return redirect(url_for('materials.material_detail', material_id=material_id))


@materials_bp.route('/material/<int:material_id>/reject', methods=['POST'])
@login_required
def reject_material(material_id):
    user = models.get_user(session['user_id'])
    if not can_approve(user):
        flash('无权审批：仅 admin 或审批角色可操作', 'error')
        return redirect(url_for('materials.material_detail', material_id=material_id))
    comment = request.form.get('review_comment', '').strip()
    if not comment:
        flash('驳回必须填写原因', 'error')
        return redirect(url_for('materials.material_detail', material_id=material_id))
    if models.review_part(material_id, False, session['user_id'], comment):
        models.record_audit(session['user_id'], 'part', material_id, 'reject',
                            {'comment': comment})
        flash('已驳回，物料作废', 'error')
    else:
        flash('操作失败：物料不存在或非待审批状态', 'error')
    return redirect(url_for('materials.material_detail', material_id=material_id))


@materials_bp.route('/material/<int:material_id>')
@login_required
def material_detail(material_id):
    material = models.get_material(material_id)
    if not material:
        flash('物料不存在', 'error')
        return redirect(url_for('materials.list_materials'))

    plm_part = models.get_plm_by_mpn(material['part_number']) if material['part_number'] else None
    documents = models.get_material_documents(material_id)
    bom_applications = models.get_bom_applications(material['part_number']) if material['part_number'] else []
    user = models.get_user(session['user_id'])
    is_admin = user and user['role'] == 'admin'
    is_approver = can_approve(user)

    return render_template(
        'material_detail.html',
        material=material,
        plm_part=plm_part,
        documents=documents,
        bom_applications=bom_applications,
        procurement_status_list=models.PROCUREMENT_STATUS,
        lifecycle_status_list=models.LIFECYCLE_STATUS,
        avl_list=models.get_part_avl(material_id),
        suppliers=models.get_suppliers(),
        avl_statuses=models.AVL_STATUSES,
        is_admin=is_admin,
        is_approver=is_approver,
    )


@materials_bp.route('/material/<int:material_id>/avl/add', methods=['POST'])
@admin_required
def avl_add(material_id):
    if not models.get_material(material_id):
        flash('物料不存在', 'error')
        return redirect(url_for('materials.list_materials'))
    supplier_id = request.form.get('supplier_id', type=int)
    if not supplier_id:
        flash('请选择供应商', 'error')
        return redirect(url_for('materials.material_detail', material_id=material_id))
    supplier_pn = request.form.get('supplier_pn', '').strip()
    is_preferred = request.form.get('is_preferred') == '1'
    status = request.form.get('status', '合格')
    if models.add_avl(material_id, supplier_id, supplier_pn, is_preferred, status) is None:
        flash('该供应商已在 AVL 中', 'error')
    else:
        flash('已加入合格供应商列表', 'success')
    return redirect(url_for('materials.material_detail', material_id=material_id))


@materials_bp.route('/material/<int:material_id>/avl/<int:avl_id>/remove', methods=['POST'])
@admin_required
def avl_remove(material_id, avl_id):
    models.remove_avl(avl_id)
    flash('已从 AVL 移除', 'success')
    return redirect(url_for('materials.material_detail', material_id=material_id))


@materials_bp.route('/material/<int:material_id>/avl/<int:avl_id>/preferred', methods=['POST'])
@admin_required
def avl_preferred(material_id, avl_id):
    if models.set_avl_preferred(avl_id):
        flash('已设为优选供应商', 'success')
    else:
        flash('AVL 记录不存在', 'error')
    return redirect(url_for('materials.material_detail', material_id=material_id))


@materials_bp.route('/material/<int:material_id>/update', methods=['POST'])
@admin_required
def update_material(material_id):
    material = models.get_material(material_id)
    if not material:
        flash('物料不存在', 'error')
        return redirect(url_for('materials.list_materials'))

    fields = {}
    text_keys = ('part_number', 'description', 'supplier', 'supplier_pn', 'category',
                 'unit', 'lifecycle_status', 'procurement_status', 'alternative_parts',
                 'notes', 'datasheet_link', 'symbol_name', 'footprint',
                 'symbol_lib', 'footprint_lib')
    for key in text_keys:
        v = (request.form.get(key) or '').strip()
        if v != (str(material.get(key)) if material.get(key) is not None else ''):
            fields[key] = v
    for key in ('moq', 'lead_time_days'):
        v = request.form.get(key, '').strip()
        if v == '':
            continue
        try:
            n = int(v)
        except ValueError:
            flash(f'{key} 必须为整数', 'error')
            return redirect(url_for('materials.material_detail', material_id=material_id))
        if n != (material.get(key) or 0):
            fields[key] = n
    v = request.form.get('unit_price', '').strip()
    if v:
        try:
            price = float(v)
        except ValueError:
            flash('单价必须为数字', 'error')
            return redirect(url_for('materials.material_detail', material_id=material_id))
        if price != (material.get('unit_price') or 0):
            fields['unit_price'] = price

    if not fields.get('part_number', material.get('part_number')):
        flash('名称不能为空', 'error')
        return redirect(url_for('materials.material_detail', material_id=material_id))
    if not fields:
        flash('没有需要修改的字段', 'warning')
    else:
        models.update_material(material_id, fields)
        models.record_audit(session['user_id'], 'part', material_id, 'update',
                            {'fields': sorted(fields.keys())})
        flash('物料已更新', 'success')
    return redirect(url_for('materials.material_detail', material_id=material_id))


@materials_bp.route('/search')
@login_required
def search():
    q = request.args.get('q', '').strip()

    page = request.args.get('page', 1, type=int)
    project_id = request.args.get('project_id', type=int)

    materials, total = models.get_materials(
        search=q if q else None,
        project_id=project_id,
        page=page,
        per_page=100,
    )

    total_pages = (total + 100 - 1) // 100
    projects = models.get_projects()

    return render_template(
        'search_results.html',
        materials=materials,
        projects=projects,
        query=q,
        page=page,
        total_pages=total_pages,
        total=total,
        current_project_id=project_id,
    )
