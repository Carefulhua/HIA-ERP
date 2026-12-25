"""工程变更（ECR/ECO）路由：BOM 替换料/Rebuild 升版申请、审批、执行单。"""
import json
import os
import uuid
from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, jsonify, send_file
from routes.auth import login_required, admin_required
from bom_parser import parse_bom, enrich_with_plm
from routes.export import generate_bom_excel
import models

changes_bp = Blueprint('changes', __name__)

UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data', 'uploads')
ALLOWED_EXTENSIONS = {'xlsx', 'xls'}


def _allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


@changes_bp.route('/ecr')
@login_required
def list_ecrs():
    page = request.args.get('page', 1, type=int)
    status = request.args.get('status', '')
    user = models.get_user(session['user_id'])
    is_admin = user and user['role'] == 'admin'
    show_all = is_admin and request.args.get('all', '') == '1'
    ecrs, total = models.list_ecrs(
        user_id=None if show_all else session['user_id'],
        status=status if status else None, page=page, per_page=20)
    total_pages = (total + 19) // 20
    return render_template(
        'ecr_list.html', ecrs=ecrs, total=total, page=page,
        total_pages=total_pages, current_status=status, show_all=show_all,
        is_admin=is_admin, ecr_types=models.ECR_TYPES)


@changes_bp.route('/ecr/api/parts')
@login_required
def api_parts():
    q = request.args.get('q', '').strip()
    if not q:
        return jsonify([])
    return jsonify(models.search_parts(q))


@changes_bp.route('/ecr/api/lines')
@login_required
def api_lines():
    project_id = request.args.get('project_id', type=int)
    if not project_id:
        return jsonify([])
    conn = models.get_connection()
    rows = conn.execute('''
        SELECT bl.id AS bom_line_id, bl.part_id, bl.item_no, bl.sub_item_no,
               bl.level, bl.rev, bl.reference, bl.quantity,
               p.part_number, p.internal_pn, p.description
        FROM bom_line bl
        JOIN part p ON bl.part_id = p.id
        WHERE bl.project_id = ? AND bl.is_active = 1
        ORDER BY bl.id
    ''', (project_id,)).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@changes_bp.route('/ecr/new', methods=['GET', 'POST'])
@login_required
def new_ecr():
    req_type = request.args.get('type', 'upgrade')
    if req_type not in models.ECR_TYPES:
        req_type = 'upgrade'
    bom_line_id = request.args.get('bom_line_id', type=int)
    line = models.get_bom_line(bom_line_id) if bom_line_id else None
    if bom_line_id and not line:
        flash('BOM 行不存在或已停用', 'error')
        return redirect(url_for('changes.list_ecrs'))

    if request.method == 'POST':
        if req_type == 'upgrade':
            return _handle_upgrade_post(req_type, line)
        result = _submit_ecr(req_type, line)
        if isinstance(result, str):
            flash(result, 'error')
            return redirect(url_for('changes.new_ecr', type=req_type,
                                    **({'bom_line_id': bom_line_id} if bom_line_id else {})))
        ecr = models.get_ecr(result)
        flash(f'工程变更申请 {ecr["ecr_number"]} 已提交，待管理员审批', 'success')
        return redirect(url_for('changes.ecr_detail', ecr_id=result))

    projects = models.get_projects()
    return render_template(
        'ecr_form.html', req_type=req_type, line=line, projects=projects,
        ecr_types=models.ECR_TYPES,
        preset_project_id=request.args.get('project_id', type=int))


def _submit_ecr(req_type, line):
    """校验并创建替换料 ECR。返回 ecr id 或错误信息字符串。"""
    reason = request.form.get('reason', '').strip()

    if not line:
        bl_id = request.form.get('bom_line_id', type=int)
        line = models.get_bom_line(bl_id) if bl_id else None
        if not line:
            return '请选择 BOM 行'

    if req_type == 'replace':
        new_part_id = request.form.get('new_part_id', type=int)
        if not new_part_id:
            return '请选择替换后的物料'
        if new_part_id == line['part_id']:
            return '替换物料不能与原物料相同'
        new_part = models.get_material(new_part_id)
        if not new_part:
            return '替换物料不存在'
        if models.has_pending_ecr(line['project_id'], line['part_id']):
            return '该项目该物料已有待审批的工程变更申请'
        return models.create_ecr(
            'replace', session['user_id'], part_id=line['part_id'],
            project_id=line['project_id'], reason=reason,
            changes_json={
                'bom_line_id': line['bom_line_id'],
                'old_part_id': line['part_id'],
                'old_part_number': line['part_number'],
                'new_part_id': new_part_id,
                'new_part_number': new_part['part_number'],
            })

    return '未知申请类型'


def _snapshot_from_materials(materials):
    """把解析出的物料列表转换为快照 dict（与 get_bom_snapshot 形状一致），
    用于与当前项目 BOM 前后对比。part_number 为空的行跳过。"""
    snapshot = {}
    for m in materials:
        pn = m.get('part_number', '')
        if not pn:
            continue
        snapshot[pn] = {
            'description': m.get('description', ''),
            'quantity': m.get('quantity', 0),
            'supplier': m.get('supplier', ''),
            'reference': m.get('reference', ''),
            'sub_item_no': m.get('sub_item_no', ''),
            'level': m.get('level', ''),
            'category': m.get('category', ''),
            'supplier_pn': m.get('supplier_pn', ''),
            'internal_pn': m.get('internal_pn', ''),
        }
    return snapshot


def _format_mismatch_flash(mismatches):
    """把 find_upgrade_mismatches 结果格式化为报错提示文本。"""
    parts = []
    for m in mismatches:
        for label, up_val, db_val in m['issues']:
            parts.append(f"{m['part_number']}（{label}：{up_val} ≠ {db_val}）")
    return f'新增物料与服务器主档信息不一致：{"; ".join(parts)}'


def _handle_upgrade_post(req_type, line):
    """BOM 升版两段式：上传解析 → 前后对比预览 → 确认创建 ECR"""
    confirm = request.form.get('confirm') == '1'
    project_id = request.form.get('project_id', type=int)
    reason = request.form.get('reason', '').strip()

    if confirm:
        saved = request.form.get('saved_file', '')
        if not project_id:
            flash('请选择项目', 'error')
            return redirect(url_for('changes.new_ecr', type='upgrade'))
        if not saved or not os.path.exists(saved):
            flash('升版文件已失效，请重新选择', 'error')
            return redirect(url_for('changes.new_ecr', type='upgrade', project_id=project_id))
        if models.has_pending_project_ecr(project_id):
            flash('该项目已有待审批的工程变更申请，请先处理', 'error')
            return redirect(url_for('changes.new_ecr', type='upgrade'))
        try:
            fmt, materials = parse_bom(saved)
            materials = enrich_with_plm(materials)
        except Exception as e:
            flash(f'解析 BOM 失败: {str(e)}', 'error')
            return redirect(url_for('changes.new_ecr', type='upgrade', project_id=project_id))
        old_snapshot = models.get_active_bom_snapshot(project_id)
        new_snapshot = _snapshot_from_materials(materials)
        diff = models.diff_material_snapshots(old_snapshot, new_snapshot)
        missing = models.find_missing_internal_pn(diff, new_snapshot)
        if missing:
            flash(f'新增物料在服务器主档没有内部料号：{", ".join(missing)}，请先入主档', 'error')
            if os.path.exists(saved):
                os.remove(saved)
            return redirect(url_for('changes.new_ecr', type='upgrade', project_id=project_id))
        mismatches = models.find_upgrade_mismatches(diff, new_snapshot)
        if mismatches:
            flash(_format_mismatch_flash(mismatches), 'error')
            if os.path.exists(saved):
                os.remove(saved)
            return redirect(url_for('changes.new_ecr', type='upgrade', project_id=project_id))
        if not (diff['added'] or diff['removed'] or diff['modified']):
            flash('新版 BOM 与当前版本完全一致，无需升版', 'warning')
            return redirect(url_for('changes.new_ecr', type='upgrade', project_id=project_id))
        ecr_id = models.create_ecr(
            'upgrade', session['user_id'], project_id=project_id, reason=reason,
            changes_json={
                'fmt': fmt,
                'file_name': os.path.basename(saved),
                'materials': materials,
                'material_map': {
                    m.get('part_number', ''): {
                        'description': m.get('description', ''),
                        'quantity': m.get('quantity', 0),
                        'internal_pn': m.get('internal_pn', ''),
                        'category': m.get('category', ''),
                        'supplier_pn': m.get('supplier_pn', ''),
                        'supplier': m.get('supplier', ''),
                    } for m in materials if m.get('part_number')
                },
                'diff': diff,
                'old_snapshot': old_snapshot,
            })
        ecr = models.get_ecr(ecr_id)
        flash(f'工程变更申请 {ecr["ecr_number"]} 已提交，待管理员审批', 'success')
        return redirect(url_for('changes.ecr_detail', ecr_id=ecr_id))

    # 第一段：上传并解析，渲染前后对比预览
    if not project_id:
        flash('请选择项目', 'error')
        return redirect(url_for('changes.new_ecr', type='upgrade'))
    if models.has_pending_project_ecr(project_id):
        flash('该项目已有待审批的工程变更申请，请先处理', 'error')
        return redirect(url_for('changes.new_ecr', type='upgrade'))
    file = request.files.get('bom_file')
    if not file or not file.filename:
        flash('请选择 BOM 文件 (.xlsx/.xls)', 'error')
        return redirect(url_for('changes.new_ecr', type='upgrade', project_id=project_id))
    if not _allowed_file(file.filename):
        flash('仅支持 .xlsx/.xls 文件', 'error')
        return redirect(url_for('changes.new_ecr', type='upgrade', project_id=project_id))
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    ext = file.filename.rsplit('.', 1)[1].lower()
    saved = os.path.join(UPLOAD_FOLDER, f'ecr_upgrade_{uuid.uuid4().hex}.{ext}')
    file.save(saved)
    try:
        fmt, materials = parse_bom(saved)
        materials = enrich_with_plm(materials)
    except Exception as e:
        flash(f'解析 BOM 失败: {str(e)}', 'error')
        return redirect(url_for('changes.new_ecr', type='upgrade', project_id=project_id))
    old_snapshot = models.get_active_bom_snapshot(project_id)
    new_snapshot = _snapshot_from_materials(materials)
    diff = models.diff_material_snapshots(old_snapshot, new_snapshot)
    missing = models.find_missing_internal_pn(diff, new_snapshot)
    if missing:
        flash(f'新增物料在服务器主档没有内部料号：{", ".join(missing)}，请先入主档', 'error')
        if os.path.exists(saved):
            os.remove(saved)
        return redirect(url_for('changes.new_ecr', type='upgrade', project_id=project_id))
    mismatches = models.find_upgrade_mismatches(diff, new_snapshot)
    if mismatches:
        flash(_format_mismatch_flash(mismatches), 'error')
        if os.path.exists(saved):
            os.remove(saved)
        return redirect(url_for('changes.new_ecr', type='upgrade', project_id=project_id))

    if not (diff['added'] or diff['removed'] or diff['modified']):
        flash('新版 BOM 与当前版本完全一致，无需升版', 'warning')
        if os.path.exists(saved):
            os.remove(saved)
        return redirect(url_for('changes.new_ecr', type='upgrade', project_id=project_id))

    projects = models.get_projects()
    return render_template(
        'ecr_form.html', req_type=req_type, line=None, projects=projects,
        ecr_types=models.ECR_TYPES, preset_project_id=project_id,
        upgrade_preview={
            'saved_file': saved,
            'file_name': file.filename,
            'fmt': fmt,
            'materials': materials,
            'new_snapshot': new_snapshot,
            'old_snapshot': old_snapshot,
            'diff': diff,
        })


@changes_bp.route('/ecr/<int:ecr_id>')
@login_required
def ecr_detail(ecr_id):
    ecr = models.get_ecr(ecr_id)
    if not ecr:
        flash('申请不存在', 'error')
        return redirect(url_for('changes.list_ecrs'))
    user = models.get_user(session['user_id'])
    is_admin = user and user['role'] == 'admin'
    is_owner = ecr['requested_by'] == session['user_id']
    if not (is_admin or is_owner):
        flash('无权查看该申请', 'error')
        return redirect(url_for('changes.list_ecrs'))
    return render_template('ecr_detail.html', ecr=ecr, is_admin=is_admin,
                           ecr_types=models.ECR_TYPES)


@changes_bp.route('/ecr/<int:ecr_id>/export-bom')
@login_required
def export_upgrade_bom(ecr_id):
    ecr = models.get_ecr(ecr_id)
    if not ecr:
        flash('申请不存在', 'error')
        return redirect(url_for('changes.list_ecrs'))
    user = models.get_user(session['user_id'])
    is_admin = user and user['role'] == 'admin'
    is_owner = ecr['requested_by'] == session['user_id']
    if not (is_admin or is_owner):
        flash('无权导出该申请', 'error')
        return redirect(url_for('changes.list_ecrs'))

    materials = (ecr.get('changes_json') or {}).get('materials') or []
    if not materials:
        flash('该申请没有可导出的 BOM 数据', 'error')
        return redirect(url_for('changes.ecr_detail', ecr_id=ecr_id))

    output = generate_bom_excel(materials)
    filename = f"{ecr['ecr_number']}_BOM.xlsx"
    return send_file(output, as_attachment=True, download_name=filename,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@changes_bp.route('/ecr/<int:ecr_id>/approve', methods=['POST'])
@admin_required
def approve_ecr(ecr_id):
    result = models.review_ecr(
        ecr_id, approve=True, reviewed_by=session['user_id'],
        review_comment=request.form.get('review_comment', '').strip())
    if result is None:
        flash('申请不存在或已审批', 'error')
    else:
        flash(f"已通过，生成执行单 ECO", 'success')
    return redirect(url_for('changes.ecr_detail', ecr_id=ecr_id))


@changes_bp.route('/ecr/<int:ecr_id>/reject', methods=['POST'])
@admin_required
def reject_ecr(ecr_id):
    result = models.review_ecr(
        ecr_id, approve=False, reviewed_by=session['user_id'],
        review_comment=request.form.get('review_comment', '').strip())
    if result is None:
        flash('申请不存在或已审批', 'error')
    else:
        flash('已驳回', 'success')
    return redirect(url_for('changes.ecr_detail', ecr_id=ecr_id))


@changes_bp.route('/eco')
@login_required
def list_ecos():
    page = request.args.get('page', 1, type=int)
    status = request.args.get('status', '')
    ecos, total = models.list_ecos(
        status=status if status else None, page=page, per_page=20)
    total_pages = (total + 19) // 20
    return render_template(
        'eco_list.html', ecos=ecos, total=total, page=page,
        total_pages=total_pages, current_status=status,
        ecr_types=models.ECR_TYPES)


@changes_bp.route('/eco/<int:eco_id>')
@login_required
def eco_detail(eco_id):
    eco = models.get_eco(eco_id)
    if not eco:
        flash('执行单不存在', 'error')
        return redirect(url_for('changes.list_ecos'))
    user = models.get_user(session['user_id'])
    is_admin = user and user['role'] == 'admin'
    return render_template('eco_detail.html', eco=eco, is_admin=is_admin,
                           ecr_types=models.ECR_TYPES)


@changes_bp.route('/eco/<int:eco_id>/execute', methods=['POST'])
@admin_required
def execute_eco(eco_id):
    result = models.execute_eco(eco_id)
    if result['status'] == 'executed':
        flash(f"ECO 已执行：{result['detail']}", 'success')
    else:
        flash(f"执行失败：{result['detail']}", 'error')
    return redirect(url_for('changes.eco_detail', eco_id=eco_id))


@changes_bp.route('/eco/<int:eco_id>/cancel', methods=['POST'])
@admin_required
def cancel_eco(eco_id):
    if models.cancel_eco(eco_id):
        flash('ECO 已作废（未应用任何变更）', 'success')
    else:
        flash('执行单不存在或不可作废', 'error')
    return redirect(url_for('changes.eco_detail', eco_id=eco_id))
