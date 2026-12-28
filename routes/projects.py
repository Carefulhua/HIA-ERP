import json
import os
import uuid
from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, send_file
from routes.auth import login_required
import models
from config import Config
from bom_parser import parse_bom, parse_aicm_bom, enrich_with_plm
from routes.export import generate_bom_excel

UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data', 'uploads')
ALLOWED_EXTENSIONS = {'xlsx', 'xls'}


def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


projects_bp = Blueprint('projects', __name__)


def _create_initial_version(project_id, project_name, materials, file_name=''):
    """Create version 1 for a newly imported project"""
    models.create_version(
        project_id=project_id,
        version_number=1,
        file_name=file_name or project_name,
        material_count=len(materials),
        changes_json={
            'added': sorted(m['part_number'] for m in materials),
            'added_count': len(materials),
            'removed_count': 0,
            'modified_count': 0,
        },
    )


def _parse_bom_with_changes(bom_path):
    """Parse BOM, returning (fmt, materials, change_list). AICM format also
    yields its embedded 'Change list' sheet."""
    fmt, materials = parse_bom(bom_path)
    change_list = []
    if fmt == 'AICM':
        _, change_list = parse_aicm_bom(bom_path)
    return fmt, materials, change_list


def _migrate_existing_versions():
    """Create version 1 for projects that were imported before version tracking existed"""
    conn = models.get_connection()
    projects = conn.execute('SELECT * FROM project').fetchall()
    for p in projects:
        exists = conn.execute(
            'SELECT 1 FROM bom_version WHERE project_id = ? LIMIT 1',
            (p['id'],)
        ).fetchone()
        if not exists:
            materials = conn.execute(
                'SELECT p.part_number, p.description, bl.quantity, p.manufacturer, bl.reference '
                'FROM bom_line bl JOIN part p ON bl.part_id = p.id '
                'WHERE bl.project_id = ?', (p['id'],)
            ).fetchall()
            conn.execute(
                'INSERT INTO bom_version (project_id, version_number, file_name, material_count, changes_json) '
                'VALUES (?, 1, ?, ?, ?)',
                (p['id'], os.path.basename(p['bom_file_path']) if p['bom_file_path'] else '',
                 len(materials), json.dumps({
                     'added': [r['part_number'] for r in materials],
                     'added_count': len(materials),
                     'removed_count': 0,
                     'modified_count': 0,
                 }, ensure_ascii=False))
            )
    conn.commit()
    conn.close()


def auto_import_boms():
    projects = models.get_projects()
    if projects:
        _migrate_existing_versions()
        return

    for project_name, bom_path in Config.BOM_FILES.items():
        if not os.path.exists(bom_path):
            flash(f'BOM文件不存在: {bom_path}', 'warning')
            continue

        try:
            fmt, materials, change_list = _parse_bom_with_changes(bom_path)
            materials = enrich_with_plm(materials)
            project_id = models.create_project(
                name=project_name,
                description=f'{fmt} Project BOM',
                bom_file_path=bom_path,
            )
            models.insert_materials(project_id, materials)
            if change_list:
                models.insert_bom_changes(project_id, change_list)
            _create_initial_version(project_id, fmt, materials, os.path.basename(bom_path))
            flash(f'已自动导入 {fmt} 项目 ({len(materials)} 个物料)', 'success')
        except Exception as e:
            flash(f'导入 {project_name} 失败: {str(e)}', 'error')


@projects_bp.route('/projects')
@login_required
def list_projects():
    auto_import_boms()
    projects = models.get_projects()
    return render_template('projects.html', projects=projects)


@projects_bp.route('/project/<int:project_id>')
@login_required
def project_detail(project_id):
    project = models.get_project(project_id)
    if not project:
        flash('项目不存在', 'error')
        return redirect(url_for('projects.list_projects'))

    page = request.args.get('page', 1, type=int)
    status = request.args.get('status', '')
    search = request.args.get('search', '')

    conn = models.get_connection()
    hierarchical = conn.execute(
        "SELECT COUNT(*) FROM bom_line WHERE project_id = ? AND level != ''",
        (project_id,)
    ).fetchone()[0] > 0
    root_row = conn.execute(
        "SELECT p.id FROM bom_line bl JOIN part p ON p.id = bl.part_id "
        "WHERE bl.project_id = ? AND bl.is_active = 1 AND bl.level = '0' "
        "AND p.item_type IN ('成品', '半成品') ORDER BY bl.id LIMIT 1",
        (project_id,)
    ).fetchone()
    conn.close()
    root_product_id = root_row['id'] if root_row else None

    per_page = 2000 if hierarchical else 50

    materials, total = models.get_materials(
        project_id=project_id,
        status=status if status else None,
        search=search if search else None,
        page=page,
        per_page=per_page,
    )

    total_pages = (total + per_page - 1) // per_page

    hierarchy_levels = []
    if hierarchical:
        conn = models.get_connection()
        rows = conn.execute(
            "SELECT level, COUNT(*) as cnt FROM bom_line "
            "WHERE project_id = ? AND level != '' AND is_active = 1 "
            "GROUP BY level ORDER BY LENGTH(level) - LENGTH(REPLACE(level, '.', ''))",
            (project_id,)
        ).fetchall()
        conn.close()
        for r in rows:
            hierarchy_levels.append({'depth': r['level'].count('.'), 'level': r['level'], 'count': r['cnt']})

    return render_template(
        'project_detail.html',
        project=project,
        materials=materials,
        page=page,
        total_pages=total_pages,
        total=total,
        current_status=status,
        current_search=search,
        change_list=models.get_bom_changes(project_id),
        hierarchical=hierarchical,
        hierarchy_levels=hierarchy_levels,
        root_product_id=root_product_id,
    )


@projects_bp.route('/project/<int:project_id>/export-bom')
@login_required
def export_project_bom(project_id):
    project = models.get_project(project_id)
    if not project:
        flash('项目不存在', 'error')
        return redirect(url_for('projects.list_projects'))

    materials = models.get_materials_for_export(project_id=project_id)
    if not materials:
        flash('该项目没有可导出的 BOM 数据', 'error')
        return redirect(url_for('projects.project_detail', project_id=project_id))

    output = generate_bom_excel(materials)
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    filename = f"{project['name']}_BOM_{timestamp}.xlsx"
    return send_file(output, as_attachment=True, download_name=filename,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@projects_bp.route('/projects/upload', methods=['GET', 'POST'])
@login_required
def upload_bom():
    if request.method == 'GET':
        return render_template('upload_bom.html')

    if 'bom_file' not in request.files:
        flash('请选择BOM文件', 'error')
        return redirect(url_for('projects.upload_bom'))

    file = request.files['bom_file']
    if file.filename == '' or not allowed_file(file.filename):
        flash('请选择有效的Excel文件 (.xlsx)', 'error')
        return redirect(url_for('projects.upload_bom'))

    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    ext = file.filename.rsplit('.', 1)[1].lower()
    saved_name = f'bom_upload_{uuid.uuid4().hex}.{ext}'
    saved_path = os.path.join(UPLOAD_FOLDER, saved_name)
    file.save(saved_path)

    try:
        fmt, materials, change_list = _parse_bom_with_changes(saved_path)
        materials = enrich_with_plm(materials)
    except Exception as e:
        os.remove(saved_path)
        flash(f'BOM解析失败: {str(e)}', 'error')
        return redirect(url_for('projects.upload_bom'))

    if not materials:
        os.remove(saved_path)
        flash('BOM文件中没有有效的物料数据', 'error')
        return redirect(url_for('projects.upload_bom'))

    project_name = request.form.get('project_name', '').strip()
    if not project_name:
        project_name = fmt or os.path.splitext(file.filename)[0]
    try:
        new_id = models.create_project(
            name=project_name,
            description=f'从 {file.filename} 导入',
            bom_file_path=saved_path,
        )
        models.insert_materials(new_id, materials)
        if change_list:
            models.insert_bom_changes(new_id, change_list)
        _create_initial_version(new_id, fmt or project_name, materials, file.filename)
        flash(f'已创建项目 "{project_name}"，导入 {len(materials)} 个物料', 'success')
        return redirect(url_for('projects.project_detail', project_id=new_id))
    except Exception as e:
        os.remove(saved_path)
        flash(f'创建项目失败: {str(e)}', 'error')
        return redirect(url_for('projects.upload_bom'))


@projects_bp.route('/project/<int:project_id>/versions')
@login_required
def version_history(project_id):
    project = models.get_project(project_id)
    if not project:
        flash('项目不存在', 'error')
        return redirect(url_for('projects.list_projects'))

    versions = models.get_versions(project_id, limit=50)
    return render_template('version_history.html', project=project, versions=versions)


@projects_bp.route('/project/<int:project_id>/compare')
@login_required
def version_compare(project_id):
    v1_num = request.args.get('v1', type=int)
    v2_num = request.args.get('v2', type=int)
    if not v1_num or not v2_num:
        flash('请选择两个版本进行比较', 'warning')
        return redirect(url_for('projects.version_history', project_id=project_id))

    project = models.get_project(project_id)
    if not project:
        flash('项目不存在', 'error')
        return redirect(url_for('projects.list_projects'))

    # Get both versions by project_id + version_number
    conn = models.get_connection()
    v1_row = conn.execute(
        'SELECT * FROM bom_version WHERE project_id = ? AND version_number = ?',
        (project_id, v1_num)
    ).fetchone()
    v2_row = conn.execute(
        'SELECT * FROM bom_version WHERE project_id = ? AND version_number = ?',
        (project_id, v2_num)
    ).fetchone()
    conn.close()

    if not v1_row or not v2_row:
        flash('版本不存在', 'error')
        return redirect(url_for('projects.version_history', project_id=project_id))

    v1 = dict(v1_row)
    v2 = dict(v2_row)
    try:
        v1['changes_json'] = json.loads(v1['changes_json'])
    except (ValueError, TypeError):
        v1['changes_json'] = {}
    try:
        v2['changes_json'] = json.loads(v2['changes_json'])
    except (ValueError, TypeError):
        v2['changes_json'] = {}

    return render_template(
        'version_compare.html',
        project=project,
        v1=v1,
        v2=v2,
    )


@projects_bp.route('/version/<int:version_id>')
@login_required
def version_detail(version_id):
    version = models.get_version(version_id)
    if not version:
        flash('版本不存在', 'error')
        return redirect(url_for('projects.list_projects'))

    project = models.get_project(version['project_id'])
    if not project:
        flash('项目不存在', 'error')
        return redirect(url_for('projects.list_projects'))

    return redirect(url_for('projects.version_history', project_id=project['id']))
