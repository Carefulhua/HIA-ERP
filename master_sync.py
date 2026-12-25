"""以 BOM 引用的物料主档(part)为准，规范化 part 主档中由 BOM 生成的记录。

- 聚合规则：同一 internal_pn 的多条 part 记录（BOM 来源），逐字段取最优值，
  清洗旧 Thor 数据源的 supplier/description 列错位问题。
- 不删除主档未被引用的记录。
"""
import os
import re
import sqlite3
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import naming_rules


def _looks_vendor(text):
    """判断文本是否像供应商名（短、无数字、无标点）"""
    t = text.strip()
    return len(t) <= 12 and not re.search(r'[0-9]', t) and not re.search(r'[,\.Ω，、]', t)


def _looks_description(text):
    """判断文本是否像完整描述（足够长或含描述特征）"""
    t = text.strip()
    return len(t) >= 15 or bool(re.search(r'(SMD|MLCC|CAP,|Res,|IC |Ω|mR|V,|uF|K,|MHz)', t, re.I))


def aggregate_fields(rows):
    """从同一 internal_pn 的多条 part 行聚合主档字段，返回 dict 或 None。

    数据质量问题：旧 proj=2(Thor) 的 description列存供应商名、supplier列存描述（列错位），
    逐字段取全部行中的最优值并过滤供应商名。
    """
    descs = []
    part_numbers = []
    manufacturers = []
    mpns = []
    footprints = []
    categories = []
    for r in rows:
        d = (r['description'] or '').strip()
        pn = (r['part_number'] or '').strip()
        mfg = (r['manufacturer'] or '').strip()
        mpn = (r['mpn'] or '').strip()
        fp = (r['footprint'] or '').strip()
        cat = (r['category'] or '').strip()
        if d and '\n' not in d and not _looks_vendor(d):
            descs.append(d)
        if pn and '\n' not in pn and not _looks_vendor(pn):
            part_numbers.append(pn)
        if mfg and not _looks_description(mfg) and not _looks_vendor(mfg):
            manufacturers.append(mfg)
        if mpn:
            mpns.append(mpn)
        if fp:
            footprints.append(fp)
        if cat:
            categories.append(cat)

    name = max(descs, key=len, default='')
    if not name:
        name = max(part_numbers, key=len, default='')

    mpn = mpns[0] if mpns else ''
    if not mpn:
        for pn in part_numbers:
            if not _looks_vendor(pn):
                mpn = pn
                break
    category = categories[0] if categories else ''
    manufacturer = manufacturers[0] if manufacturers else ''
    footprint = footprints[0] if footprints else ''
    spec = max(descs, key=len, default='')
    return {
        'name': name, 'mpn': mpn, 'category': category,
        'manufacturer': manufacturer, 'footprint': footprint, 'spec': spec,
    }


def _prefer(existing, candidate):
    """字段值选择：主档现有值若非占位符且已完整，保留；否则采用聚合值"""
    e = (existing or '').strip()
    c = (candidate or '').strip()
    if not c:
        return e
    if not e:
        return c
    if _looks_vendor(e):
        return c
    if len(e) >= 15 and len(e) >= len(c) - 8:
        return e
    return c


def _prefer_manufacturer(existing, candidate):
    """制造商：主档现有非空品牌名则保留，避免大小写/别名无意义变更"""
    e = (existing or '').strip()
    c = (candidate or '').strip()
    if e and not _looks_description(e):
        return e
    return c or e


def sync_master_from_bom(db_path, dry_run=True):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    rows = conn.execute(
        "SELECT * FROM part WHERE is_active=1 "
        "AND internal_pn IS NOT NULL AND internal_pn != '' "
        "AND source IN ('material', 'material-bom', 'material-nopn')"
    ).fetchall()
    by_ipn = {}
    for r in rows:
        by_ipn.setdefault(r['internal_pn'], []).append(r)

    report = {'updates': [], 'inserts': [], 'skipped': 0}
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    cm = naming_rules.build_category_map()

    for ipn, parts in sorted(by_ipn.items()):
        fields = aggregate_fields(parts)
        if not fields['name'] and not fields['mpn']:
            report['skipped'] += 1
            continue
        if not fields['category'] or fields['category'] not in cm:
            report['skipped'] += 1
            continue
        existing = conn.execute(
            'SELECT * FROM part WHERE internal_pn = ?', (ipn,)
        ).fetchone()
        if existing is None:
            report['inserts'].append({'internal_pn': ipn, **fields})
            continue
        changes = {}
        for key, picker in (('name', _prefer), ('spec', _prefer),
                            ('category', _prefer), ('footprint', _prefer),
                            ('manufacturer', _prefer_manufacturer)):
            new = picker(existing[key], fields[key])
            old = (existing[key] or '') if existing[key] is not None else ''
            if new != old:
                changes[key] = {'old': old, 'new': new}
        mpn_new = (fields['mpn'] or '').strip()
        mpn_old = (existing['mpn'] or '').strip()
        if mpn_new and mpn_new != mpn_old:
            changes['mpn'] = {'old': mpn_old, 'new': mpn_new}
        if changes:
            report['updates'].append({'internal_pn': ipn, 'changes': changes})

    if dry_run:
        conn.close()
        return report

    for ins in report['inserts']:
        rule = cm.get(ins['category'])
        conn.execute(
            'INSERT INTO part (internal_pn, mpn, part_number, category, '
            'manufacturer, description, footprint, source, created_at) '
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'material-sync', ?)",
            (ins['internal_pn'], ins['mpn'], ins['name'], ins['category'],
             ins['manufacturer'], ins['spec'], ins['footprint'], now))
    for upd in report['updates']:
        sets = ', '.join(f'{k} = ?' for k in upd['changes'])
        vals = [upd['changes'][k]['new'] for k in upd['changes']]
        conn.execute(f'UPDATE part SET {sets}, updated_at = ? WHERE internal_pn = ?',
                     vals + [now, upd['internal_pn']])
    conn.commit()
    conn.close()
    report['updated_rows'] = len(report['updates'])
    report['inserted_rows'] = len(report['inserts'])
    report['dry_run'] = False
    return report


if __name__ == '__main__':
    db = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'materials.db')
    dry = '--dry-run' in sys.argv
    res = sync_master_from_bom(db, dry_run=dry)
    print(f"updates={len(res['updates'])}, inserts={len(res['inserts'])}, "
          f"skipped={res.get('skipped', 0)}")
    for upd in res['updates'][:15]:
        print(f"  UPD {upd['internal_pn']}")
        for k, c in upd['changes'].items():
            print(f"    {k}: {str(c['old'])[:40]!r} -> {str(c['new'])[:40]!r}")
    for ins in res['inserts']:
        print(f"  INS {ins['internal_pn']} [{ins['category']}] "
              f"name={ins['name'][:35]!r} mpn={ins['mpn']!r}")
