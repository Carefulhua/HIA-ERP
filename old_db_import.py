"""老物料数据库导入模块

扫描《01_Database》目录下的电子元器件主档 Excel，并入物料主档 part，
并以老库的「料号名称」（Description 列）为准更新已存在的物料。

文件列映射（用户指定）：
    A  HIA PN        → internal_pn  (料号/内部料号)
    B  HJ Old PN     → 忽略
    C  Type          → category    (分类)
    D  Part_Type     → 忽略
    E  Value         → spec 的组成部分 (规格)
    F  Description   → name        (料号名称，以老库为准)
    G-J Tolerance/Rating/Dielectric/Auto_Grade → 忽略
    K  Package       → footprint   (封装名称)
    L  Part Number   → mpn         (供应商料号)
    M  Datasheet     → 忽略
    N  Supplier      → manufacturer(供应商)
    O  Schematic_Part→ 忽略
    P  PCB Footprint → footprint_lib (封装库名)
    Q-AA             → 忽略
    AB Create_Time   → created_at  (创建时间)
    AC-AE            → 忽略

规则：
    - part 主档：internal_pn 命中则强制覆盖为老库值，未命中则插入
    - 以老库为唯一权威，不保留旧表中冲突的信息
"""
import os
import glob
import sqlite3
import openpyxl

OLD_DB_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    'BOM Master', '01_Database')

# 列索引（0-based）
COL_HIA_PN = 0
COL_TYPE = 2
COL_VALUE = 4
COL_DESC = 5
COL_PACKAGE = 10
COL_MPN = 11
COL_MANUFACTURER = 13
COL_FOOTPRINT_LIB = 15
COL_CREATE_TIME = 27

# 老库 Type 名 → 物料命名规则权威分类名（防重导把统一分类冲回旧名）
CATEGORY_UNIFY = {
    'BJT_MOS': 'BJT&MOS',
    'Connector': 'SMT connector',
    'Misc': 'Misc（包含 PCB、SMD 泡棉）',
}


def load_old_db(dir_path=None):
    """扫描目录下所有 xlsx，返回 [{internal_pn, category, spec, name,
    footprint, mpn, manufacturer, footprint_lib, created_at}]"""
    dir_path = dir_path or OLD_DB_DIR
    records = []
    counts = {}
    for f in sorted(glob.glob(os.path.join(dir_path, '*.xlsx'))):
        wb = openpyxl.load_workbook(f, data_only=True)
        ws = wb[wb.sheetnames[0]]
        n = 0
        for row in ws.iter_rows(values_only=True):
            # openpyxl 返回的元组长度 = 该行实际单元格数，补足到最大所需列
            if len(row) <= COL_CREATE_TIME:
                row = row + (None,) * (COL_CREATE_TIME + 1 - len(row))
            # 跳过表头（HIA PN 不是 10 位数字开头时）
            hia = row[COL_HIA_PN]
            if hia is None:
                continue
            hia = str(hia).strip()
            if not hia.isdigit():
                continue
            desc = str(row[COL_DESC]).strip() if row[COL_DESC] else ''
            if not desc:
                continue
            value = str(row[COL_VALUE]).strip() if row[COL_VALUE] else ''
            records.append({
                'internal_pn': hia,
                'category': CATEGORY_UNIFY.get(str(row[COL_TYPE]).strip(), str(row[COL_TYPE]).strip()) if row[COL_TYPE] else '',
                'spec': value,  # Value 列作为规格
                'name': desc,   # Description 列作为料号名称
                'footprint': str(row[COL_PACKAGE]).strip() if row[COL_PACKAGE] else '',
                'mpn': str(row[COL_MPN]).strip() if row[COL_MPN] else '',
                'manufacturer': str(row[COL_MANUFACTURER]).strip() if row[COL_MANUFACTURER] else '',
                'footprint_lib': str(row[COL_FOOTPRINT_LIB]).strip() if row[COL_FOOTPRINT_LIB] else '',
                'created_at': str(row[COL_CREATE_TIME]).strip() if row[COL_CREATE_TIME] else '',
            })
            n += 1
        counts[os.path.basename(f)] = n
    return records, counts


def _import_plm(conn, records):
    """并入 part 主档：命中则强制覆盖为老库值，未命中插入"""
    updated = inserted = 0
    for r in records:
        row = conn.execute(
            'SELECT id FROM part WHERE internal_pn = ?', (r['internal_pn'],)
        ).fetchone()
        if row:
            conn.execute('''
                UPDATE part SET
                    category = ?, part_number = ?, description = ?, manufacturer = ?,
                    mpn = ?, footprint = ?, footprint_lib = ?, created_at = ?
                WHERE internal_pn = ?
            ''', (r['category'], r['name'], r['spec'], r['manufacturer'],
                  r['mpn'], r['footprint'], r['footprint_lib'],
                  r['created_at'], r['internal_pn']))
            updated += 1
        else:
            conn.execute('''
                INSERT INTO part (internal_pn, mpn, part_number, category,
                                  manufacturer, description, footprint, footprint_lib,
                                  created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (r['internal_pn'], r['mpn'], r['name'], r['category'],
                  r['manufacturer'], r['spec'], r['footprint'],
                  r['footprint_lib'], r['created_at']))
            inserted += 1
    return updated, inserted


def import_old_db(db_path, dry_run=False):
    """导入老数据库。dry_run=True 时只返回统计不写库。

    返回 dict: {total, plm_updated, plm_inserted, counts}
    """
    records, counts = load_old_db()
    if not records:
        return {'error': '未找到有效记录'}

    conn = sqlite3.connect(db_path)

    if dry_run:
        existing_part = set(
            r[0] for r in conn.execute(
                'SELECT internal_pn FROM part WHERE internal_pn != ""').fetchall())
        conn.close()
        return {
            'total': len(records),
            'plm_updated': sum(1 for r in records if r['internal_pn'] in existing_part),
            'plm_inserted': sum(1 for r in records if r['internal_pn'] not in existing_part),
            'counts': counts,
        }

    conn.row_factory = sqlite3.Row
    updated, inserted = _import_plm(conn, records)
    conn.commit()
    conn.close()
    return {
        'total': len(records),
        'plm_updated': updated,
        'plm_inserted': inserted,
        'counts': counts,
    }


if __name__ == '__main__':
    import sys
    db = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'materials.db')
    dry = '--dry-run' in sys.argv
    result = import_old_db(db, dry_run=dry)
    print(result)