from flask import Blueprint, render_template, request, send_file, flash, redirect, url_for
from routes.auth import login_required
import models
import os
import csv
import io
import tempfile
from datetime import datetime
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

export_bp = Blueprint('export', __name__)

# Export field definitions
EXPORT_FIELDS = [
    ('project_name', '项目'),
    ('part_number', '料号'),
    ('description', '描述'),
    ('quantity', '用量'),
    ('reference', '位号'),
    ('supplier', '供应商'),
    ('part', '简称'),
    ('procurement_status', '采购状态'),
    ('stock_qty', '库存数量'),
    ('unit_price', '单价'),
    ('total_price', '总价'),
    ('lead_time_days', '交期(天)'),
    ('moq', '最小起订量'),
    ('lifecycle_status', '生命周期'),
    ('alternative_parts', '替代料'),
    ('notes', '备注'),
    ('datasheet_link', '链接'),
    ('item_no', '序号'),
]

# BOM 导出字段：与项目详情页 BOM 表格列顺序及表头保持一致。
BOM_EXPORT_FIELDS = [
    ('item_no', '行号'),
    ('sub_item_no', '子项项次'),
    ('level', '展开级别'),
    ('quantity', 'Qty'),
    ('rev', '料号版本'),
    ('internal_pn', '内部料号'),
    ('part_number', '名称'),
    ('category', '分类'),
    ('supplier_pn', '供应商料号'),
    ('supplier', '供应商'),
    ('description', '规格'),
    ('reference', '位号'),
    ('notes', '备注'),
]


def generate_excel(materials):
    """Generate Excel file from materials data"""
    wb = Workbook()
    ws = wb.active
    ws.title = '物料报表'

    # Header styling
    header_font = Font(name='微软雅黑', bold=True, color='FFFFFF', size=11)
    header_fill = PatternFill(start_color='1a73e8', end_color='1a73e8', fill_type='solid')
    header_alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    thin_border = Border(
        left=Side(style='thin'),
        right=Side(style='thin'),
        top=Side(style='thin'),
        bottom=Side(style='thin'),
    )

    # Write headers
    for col_idx, (field, label) in enumerate(EXPORT_FIELDS, 1):
        cell = ws.cell(row=1, column=col_idx, value=label)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment
        cell.border = thin_border

    # Write data
    for row_idx, mat in enumerate(materials, 2):
        for col_idx, (field, label) in enumerate(EXPORT_FIELDS, 1):
            value = mat.get(field, '')
            if value is None:
                value = ''
            cell = ws.cell(row=row_idx, column=col_idx, value=value)
            cell.border = thin_border
            cell.alignment = Alignment(vertical='center')

    # Auto-adjust column widths
    for col_idx, (field, label) in enumerate(EXPORT_FIELDS, 1):
        max_len = len(label)
        for row_idx in range(2, min(len(materials) + 2, 100)):
            val = str(ws.cell(row=row_idx, column=col_idx).value or '')
            max_len = max(max_len, len(val))
        ws.column_dimensions[chr(64 + col_idx)].width = min(max_len + 4, 50)

    # Save to BytesIO
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output


def generate_csv(materials):
    """Generate CSV file from materials data"""
    output = io.StringIO()
    writer = csv.writer(output)

    # Write header
    writer.writerow([label for _, label in EXPORT_FIELDS])

    # Write data
    for mat in materials:
        row = []
        for field, _ in EXPORT_FIELDS:
            value = mat.get(field, '')
            if value is None:
                value = ''
            row.append(str(value))
        writer.writerow(row)

    # Convert to bytes
    output.seek(0)
    return io.BytesIO(output.getvalue().encode('utf-8-sig'))


def generate_bom_excel(materials):
    """Generate BOM Excel matching the project detail BOM table columns."""
    wb = Workbook()
    ws = wb.active
    ws.title = 'BOM'

    header_font = Font(name='微软雅黑', bold=True, color='FFFFFF', size=11)
    header_fill = PatternFill(start_color='1a73e8', end_color='1a73e8', fill_type='solid')
    header_alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    thin_border = Border(
        left=Side(style='thin'),
        right=Side(style='thin'),
        top=Side(style='thin'),
        bottom=Side(style='thin'),
    )

    for col_idx, (field, label) in enumerate(BOM_EXPORT_FIELDS, 1):
        cell = ws.cell(row=1, column=col_idx, value=label)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment
        cell.border = thin_border

    for row_idx, mat in enumerate(materials, 2):
        for col_idx, (field, label) in enumerate(BOM_EXPORT_FIELDS, 1):
            value = mat.get(field, '')
            if value is None:
                value = ''
            cell = ws.cell(row=row_idx, column=col_idx, value=value)
            cell.border = thin_border
            cell.alignment = Alignment(vertical='center')

    for col_idx, (field, label) in enumerate(BOM_EXPORT_FIELDS, 1):
        max_len = len(label)
        for row_idx in range(2, min(len(materials) + 2, 100)):
            val = str(ws.cell(row=row_idx, column=col_idx).value or '')
            max_len = max(max_len, len(val))
        ws.column_dimensions[chr(64 + col_idx)].width = min(max_len + 4, 50)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output


@export_bp.route('/export', methods=['GET'])
@login_required
def index():
    """Export page"""
    projects = models.get_projects()
    return render_template(
        'export.html',
        projects=projects,
        status_list=models.PROCUREMENT_STATUS,
    )


@export_bp.route('/export/download', methods=['GET'])
@login_required
def download():
    """Download export file"""
    project_id = request.args.get('project_id', type=int)
    status = request.args.get('status', '')
    file_format = request.args.get('format', 'xlsx')

    materials = models.get_materials_for_export(
        project_id=project_id if project_id else None,
        status=status if status else None,
    )

    if not materials:
        flash('没有符合条件的物料数据', 'warning')
        return redirect(url_for('export.index'))

    # Generate filename
    now = datetime.now().strftime('%Y%m%d_%H%M%S')
    project_label = 'all'
    if project_id:
        project = models.get_project(project_id)
        if project:
            project_label = project['name']

    filename = f'{project_label}_物料报表_{now}'

    if file_format == 'csv':
        data = generate_csv(materials)
        filename += '.csv'
        mimetype = 'text/csv'
    else:
        data = generate_excel(materials)
        filename += '.xlsx'
        mimetype = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'

    return send_file(
        data,
        mimetype=mimetype,
        as_attachment=True,
        download_name=filename,
    )
