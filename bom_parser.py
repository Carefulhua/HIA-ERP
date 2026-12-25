import os
from openpyxl import load_workbook

_PLM_DATA = None


PLM_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    'BOM Master', 'PLM_电子料总表整理版_20230207.xls'
)


def _clean_value(val):
    """Clean cell value - convert None to empty string, strip whitespace"""
    if val is None:
        return ''
    return str(val).strip()


def _int_value(val):
    """Convert value to int, default 0"""
    if val is None:
        return 0
    try:
        return int(float(str(val)))
    except (ValueError, TypeError):
        return 0


def parse_mec_bom(filepath):
    """
    Parse MEC BOM format.
    Columns: Item | Quantity | Reference | Part Number | Supplier | Description | Part | (unused)
    """
    if not os.path.exists(filepath):
        raise FileNotFoundError(f'BOM file not found: {filepath}')

    wb = load_workbook(filepath, data_only=True)
    ws = wb.active

    materials = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if len(row) < 7:
            continue

        item_no = _clean_value(row[0])
        quantity = _int_value(row[1])
        reference = _clean_value(row[2])
        part_number = _clean_value(row[3])
        supplier = _clean_value(row[4])
        description = _clean_value(row[5])
        part = _clean_value(row[6]) if len(row) > 6 else ''

        # Skip empty rows
        if not part_number and not description:
            continue

        materials.append({
            'item_no': item_no,
            'quantity': quantity,
            'reference': reference,
            'part_number': part_number,
            'supplier': supplier,
            'description': description,
            'part': part,
        })

    wb.close()
    return materials


def parse_thor_bom(filepath):
    """
    Parse Thor BOM format.
    Columns: Item | Quantity | Reference | Part | Part Number | Description | Supplier | (unused)
    """
    if not os.path.exists(filepath):
        raise FileNotFoundError(f'BOM file not found: {filepath}')

    wb = load_workbook(filepath, data_only=True)
    ws = wb.active

    materials = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if len(row) < 7:
            continue

        item_no = _clean_value(row[0])
        quantity = _int_value(row[1])
        reference = _clean_value(row[2])
        part = _clean_value(row[3])
        part_number = _clean_value(row[4])
        description = _clean_value(row[5])
        supplier = _clean_value(row[6])

        # Skip empty rows
        if not part_number and not description:
            continue

        # Thor format: col 3 is "Part" (short alias), col 4 is "Part Number" (full P/N)
        if not part_number:
            part_number = part
            part = ''

        materials.append({
            'item_no': item_no,
            'quantity': quantity,
            'reference': reference,
            'part_number': part_number,
            'supplier': supplier,
            'description': description,
            'part': part,
        })

    wb.close()
    return materials


def parse_aicm_bom(filepath):
    """Parse AICM multi-level BOM: 13-column table + 'Change list' sheet.
    Returns (materials, change_list)."""
    if not os.path.exists(filepath):
        raise FileNotFoundError(f'BOM file not found: {filepath}')

    wb = load_workbook(filepath, data_only=True)

    main_sheet = None
    for name in wb.sheetnames:
        if 'BOM' in name and 'Change' not in name:
            main_sheet = wb[name]
            break
    if main_sheet is None:
        main_sheet = wb[wb.sheetnames[0]]
    ws = main_sheet

    materials = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row:
            continue
        row_no = _clean_value(row[0]) if len(row) > 0 else ''
        sub_item_no = _clean_value(row[1]) if len(row) > 1 else ''
        level = _clean_value(row[2]) if len(row) > 2 else ''
        quantity = _int_value(row[3]) if len(row) > 3 else 0
        rev = _clean_value(row[4]) if len(row) > 4 else ''
        internal_pn = _clean_value(row[5]) if len(row) > 5 else ''
        name = _clean_value(row[6]) if len(row) > 6 else ''
        category = _clean_value(row[7]) if len(row) > 7 else ''
        supplier_pn = _clean_value(row[8]) if len(row) > 8 else ''
        supplier = _clean_value(row[9]) if len(row) > 9 else ''
        spec = _clean_value(row[10]) if len(row) > 10 else ''
        reference = _clean_value(row[11]) if len(row) > 11 else ''
        notes = _clean_value(row[12]) if len(row) > 12 else ''

        if not name and not row_no:
            continue

        materials.append({
            'item_no': row_no,
            'row_no': row_no,
            'sub_item_no': sub_item_no,
            'level': level,
            'quantity': quantity,
            'rev': rev,
            'internal_pn': internal_pn,
            'part_number': name,
            'category': category,
            'supplier_pn': supplier_pn,
            'supplier': supplier,
            'description': spec,
            'reference': reference,
            'notes': notes,
            'part': category,
        })

    change_list = []
    change_sheet = None
    for name in wb.sheetnames:
        if 'Change' in name:
            change_sheet = wb[name]
            break
    if change_sheet is not None:
        ch_ws = change_sheet
        header_row = None
        for r in range(1, min(ch_ws.max_row + 1, 8)):
            vals = [_clean_value(ch_ws.cell(row=r, column=c).value).lower()
                    for c in range(1, 9)]
            if any('date' in v or '日期' in v for v in vals) and \
               any('content' in v or '描述' in v or 'description' in v for v in vals):
                header_row = r
                break
        if header_row is not None:
            hdr = [_clean_value(ch_ws.cell(row=header_row, column=c).value).lower()
                   for c in range(1, 9)]
            idx = {
                'date': next((i for i, h in enumerate(hdr) if 'date' in h or '日期' in h), 0),
                'desc': next((i for i, h in enumerate(hdr) if 'content' in h or '描述' in h or 'description' in h), 1),
                'rev': next((i for i, h in enumerate(hdr) if 'revision' in h or '版本' in h), None),
                'by': next((i for i, h in enumerate(hdr) if 'change' in h and 'by' in h or '修改人' in h or 'changed' in h), None),
                'comment': next((i for i, h in enumerate(hdr) if 'comment' in h or '备注' in h or '评论' in h), None),
            }
            for r in range(header_row + 1, ch_ws.max_row + 1):
                date = _clean_value(ch_ws.cell(row=r, column=idx['date'] + 1).value)
                desc = _clean_value(ch_ws.cell(row=r, column=idx['desc'] + 1).value)
                rev = _clean_value(ch_ws.cell(row=r, column=(idx['rev'] + 1)).value) if idx['rev'] is not None else ''
                by = _clean_value(ch_ws.cell(row=r, column=(idx['by'] + 1)).value) if idx['by'] is not None else ''
                comment = _clean_value(ch_ws.cell(row=r, column=(idx['comment'] + 1)).value) if idx['comment'] is not None else ''
                if date or desc:
                    change_list.append({
                        'change_date': date,
                        'description': desc,
                        'revision': rev,
                        'changed_by': by,
                        'comment': comment,
                    })

    wb.close()
    return materials, change_list


def _detect_format_by_filename(filepath):
    """Detect format based on filename patterns."""
    basename = os.path.basename(filepath)
    if 'AICM' in basename:
        return 'AICM'
    if 'MEC' in basename:
        return 'MEC'
    elif 'Thor' in basename:
        return 'Thor'
    return None


def _detect_format_by_headers(filepath):
    """Detect format by reading the header row of the Excel file."""
    wb = load_workbook(filepath, data_only=True)
    ws = wb.active
    for name in wb.sheetnames:
        if 'BOM' in name and 'Change' not in name:
            ws = wb[name]
            break
    headers = [_clean_value(ws.cell(row=1, column=c).value).lower()
               for c in range(1, 14)]
    wb.close()

    if len(headers) >= 13:
        if '行号' in headers[0] and '子项项次' in headers[1] and '展开级别' in headers[2]:
            return 'AICM'
    if len(headers) >= 7:
        if any('supplier' in h for h in headers[4:5]) and 'part number' in (headers[3] if len(headers) > 3 else ''):
            return 'MEC'
        if headers[3] == 'part' and 'part number' in (headers[4] if len(headers) > 4 else ''):
            return 'Thor'
    return None


def detect_bom_format(filepath):
    """Detect BOM format by filename or header row. Returns 'AICM', 'MEC', 'Thor', or None."""
    fmt = _detect_format_by_filename(filepath)
    if fmt:
        return fmt
    return _detect_format_by_headers(filepath)


def parse_bom(filepath):
    """
    Auto-detect format and parse BOM file.
    Checks file exists first, then detects format and parses.
    Returns (format, materials_list)
    """
    if not os.path.exists(filepath):
        raise FileNotFoundError(f'BOM file not found: {filepath}')

    fmt = detect_bom_format(filepath)
    if fmt == 'MEC':
        materials = parse_mec_bom(filepath)
    elif fmt == 'Thor':
        materials = parse_thor_bom(filepath)
    elif fmt == 'AICM':
        materials, _ = parse_aicm_bom(filepath)
    else:
        raise ValueError(f'Unknown BOM format for file: {filepath}')

    return fmt, materials


def load_plm():
    global _PLM_DATA
    if _PLM_DATA is not None:
        return _PLM_DATA

    try:
        import xlrd
    except ImportError:
        _PLM_DATA = {}
        return _PLM_DATA

    if not os.path.exists(PLM_PATH):
        _PLM_DATA = {}
        return _PLM_DATA

    wb = xlrd.open_workbook(PLM_PATH)
    ws = wb.sheet_by_index(0)
    _PLM_DATA = {}
    for r in range(1, ws.nrows):
        mpn = str(ws.cell_value(r, 1)).strip()
        if mpn and mpn != 'None':
            _PLM_DATA[mpn] = {
                'internal_pn': str(ws.cell_value(r, 0)).strip(),
                'name': str(ws.cell_value(r, 3)).strip(),
                'status': str(ws.cell_value(r, 4)).strip(),
                'category': str(ws.cell_value(r, 5)).strip(),
                'manufacturer': str(ws.cell_value(r, 6)).strip(),
                'spec': str(ws.cell_value(r, 7)).strip(),
                'notes': str(ws.cell_value(r, 11)).strip(),
            }
    return _PLM_DATA


def enrich_with_plm(materials):
    """Enrich a list of material dicts with PLM data by matching part_number against manufacturer PN."""
    plm = load_plm()
    if not plm:
        return materials

    for m in materials:
        mpn = m.get('part_number', '').strip()
        if not mpn or mpn not in plm:
            continue
        p = plm[mpn]
        if not m.get('supplier') and p['manufacturer'] and p['manufacturer'] != 'None':
            m['supplier'] = p['manufacturer']
        if p['status'] and p['status'] != 'None':
            m['lifecycle_status'] = p['status']
        plm_notes = []
        if p['category'] and p['category'] != 'None':
            plm_notes.append(f'分类:{p["category"]}')
        if p['internal_pn'] and p['internal_pn'] != 'None':
            plm_notes.append(f'PLM#{p["internal_pn"]}')
        if p['name'] and p['name'] != 'None':
            plm_notes.append(f'名称:{p["name"]}')
        if plm_notes:
            existing = (m.get('notes') or '').strip()
            plm_section = f'[PLM] {"; ".join(plm_notes)}'
            if plm_section not in existing:
                m['notes'] = (existing + '\n' + plm_section) if existing else plm_section
    return materials
