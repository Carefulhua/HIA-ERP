import os
from flask import Blueprint, render_template, request, redirect, url_for, flash, send_from_directory, abort
from routes.auth import login_required
import models

DOCS_FOLDER = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data', 'documents')
ALLOWED_EXT = {'pdf', 'png', 'jpg', 'jpeg', 'doc', 'docx', 'xls', 'xlsx', 'zip', 'txt', 'step', 'stp', 'igs', 'stl'}

docs_bp = Blueprint('docs', __name__)


def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXT


@docs_bp.route('/material/<int:material_id>/documents/upload', methods=['POST'])
@login_required
def upload_document(material_id):
    material = models.get_material(material_id)
    if not material:
        flash('物料不存在', 'error')
        return redirect(url_for('materials.list_materials'))

    if 'file' not in request.files:
        flash('请选择文件', 'error')
        return redirect(url_for('materials.material_detail', material_id=material_id))

    file = request.files['file']
    if file.filename == '' or not allowed_file(file.filename):
        flash(f'不支持的文件格式，支持: {", ".join(sorted(ALLOWED_EXT))}', 'error')
        return redirect(url_for('materials.material_detail', material_id=material_id))

    os.makedirs(DOCS_FOLDER, exist_ok=True)
    import uuid
    ext = file.filename.rsplit('.', 1)[1].lower()
    saved_name = f'mat{material_id}_{uuid.uuid4().hex}.{ext}'
    saved_path = os.path.join(DOCS_FOLDER, saved_name)
    file.save(saved_path)

    description = request.form.get('description', '')
    file_size = os.path.getsize(saved_path)

    models.add_material_document(material_id, saved_name, file.filename, file_size, ext, description)
    flash('文件上传成功', 'success')
    return redirect(url_for('materials.material_detail', material_id=material_id))


@docs_bp.route('/documents/<filename>/download')
@login_required
def download_document(filename):
    # Security: prevent path traversal
    if '..' in filename or '/' in filename:
        abort(404)
    return send_from_directory(DOCS_FOLDER, filename)


@docs_bp.route('/documents/<int:doc_id>/delete', methods=['POST'])
@login_required
def delete_document(doc_id):
    # Find the document record to get the material_id for redirect
    conn = models.get_connection()
    doc = conn.execute('SELECT * FROM material_document WHERE id = ?', (doc_id,)).fetchone()
    if not doc:
        conn.close()
        flash('文件不存在', 'error')
        return redirect(url_for('materials.list_materials'))
    doc = dict(doc)

    # Delete file from disk
    filepath = os.path.join(DOCS_FOLDER, doc['filename'])
    if os.path.exists(filepath):
        os.remove(filepath)

    models.delete_material_document(doc_id)
    conn.close()
    flash('文件已删除', 'success')
    return redirect(url_for('materials.material_detail', material_id=doc['material_id']))
