from flask import Blueprint, render_template, request, redirect, url_for, flash
from routes.auth import login_required, admin_required
import models
from config import Config
import os

plm_bp = Blueprint('plm', __name__)


@plm_bp.route('/plm')
@login_required
def plm_list():
    # Auto-import PLM data if not yet imported
    models.import_plm_to_db()

    page = request.args.get('page', 1, type=int)
    search = request.args.get('search', '')
    category = request.args.get('category', '')

    parts, total = models.get_plm_parts(search=search, category=category, page=page)
    total_pages = (total + 199) // 200
    categories = models.get_plm_categories()

    return render_template(
        'plm_list.html',
        parts=parts,
        page=page,
        total_pages=total_pages,
        total=total,
        search=search,
        category=category,
        categories=categories,
    )


@plm_bp.route('/plm/<int:part_id>')
@login_required
def plm_detail(part_id):
    part = models.get_plm_part(part_id)
    if not part:
        return render_template('plm_list.html', error='PLM 零件不存在')

    # Find related BOM materials matching by MPN
    related = []
    if part['mpn']:
        conn = models.get_connection()
        rows = conn.execute(
            'SELECT p.id AS id, p.part_number, p.description, p.manufacturer AS supplier, '
            'pr.name as project_name '
            'FROM bom_line bl JOIN part p ON bl.part_id = p.id '
            'LEFT JOIN project pr ON bl.project_id = pr.id '
            'WHERE p.is_active = 1 AND (p.part_number = ? OR p.mpn = ?)',
            (part['mpn'], part['mpn'])
        ).fetchall()
        conn.close()
        related = [dict(r) for r in rows]

    return render_template('plm_detail.html', part=part, related=related)


@plm_bp.route('/plm/import-old-db', methods=['POST'])
@login_required
@admin_required
def import_old_db():
    """从 01_Database 导入老物料库到物料主档（part）"""
    from old_db_import import import_old_db as run_import

    result = run_import(Config.DB_PATH)
    if 'error' in result:
        flash(f'导入失败: {result["error"]}', 'error')
        return redirect(url_for('plm.plm_list'))

    flash(
        f'老物料库导入完成: 共 {result["total"]} 条, '
        f'主档更新 {result["plm_updated"]} 条, 新增 {result["plm_inserted"]} 条', 'success')
    return redirect(url_for('plm.plm_list'))
