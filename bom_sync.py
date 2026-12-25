"""BOM 与物料主档同步：BOM 电子元器件按 料号↔主档供应商料号(mpn) 对齐，
缺失的主档料按命名规则生成内部料号补录，实现所有 BOM 元器件可在主档找到。

匹配优先级：
  1. 精确：part.part_number == part.mpn
  2. 回退：part.internal_pn 已在主档存在（BOM 料号为简化写法）
  3. 前缀唯一命中：如 FTSH-105-01-L-DV-K -> FTSH-105-01-L-DV-K-P-TR

补录分类取值顺序（高置信才自动补录）：
  1. part.category（命名规则英文分类）
  2. 同料号在其他项目的英文分类
  3. 描述关键词推断（CAP/MLCC->Capacitor、TVS/LED->Diode、Choke->Inductor、
     Connector->SMT connector、Power SW->Power、RS485/PHY->Interface 等）
  4. 无法确定 -> 列入报告，不补录
"""
import os
import sqlite3
from datetime import datetime

import naming_rules


def _load_electronic_categories():
    cm = naming_rules.build_category_map()
    out = set()
    for name, rule in cm.items():
        if all(ord(c) < 128 for c in name):
            out.add(name)
    # PCB/PCBA 虽为中文分类但属于电子相关，允许补录
    out.add('Misc（包含 PCB、SMD 泡棉）')
    out.add('PCBA（不带软件）')
    out.add('PCBA（带软件）')
    return out


ELECTRONIC_CATS = _load_electronic_categories()

# 非电子料分类（结构件/辅料等，不进主档）
_HARD_SKIP_CATS = {'结构件', '辅料类', 'Base Model'}

# 无法解析分类时的非电子关键词 -> 跳过
_NON_ELECTRONIC_HINTS = ('CR-', 'CR2450', 'BATTERY', '电池', 'SSD', 'SCREW', '螺丝',
                         'GLUE', '胶', 'THERMAL', 'LABEL', '标签', 'COVER', 'HOUSING',
                         '壳体', 'PILLAR', 'FITTING', '接头', 'COATING')


def _norm_key(key):
    """匹配键规范化：去空白、多行取第一行、同料变体别名归一"""
    if not key:
        return ''
    k = key.strip().split('\n')[0].strip()
    return _KEY_ALIASES.get(k, k)


# 同料不同后缀的料号变体 -> 主档标准料号
_KEY_ALIASES = {
    'TPS22811LRPWR': 'TPS22811',
    '88X3310PA1-BUS4C000': '88X3310PA1-BUS4I000',
}


# 描述 -> 分类 的高置信推断规则（按优先级顺序匹配）
_DESC_RULES = [
    (('PCBA',), 'PCBA（不带软件）'),
    (('PCB',), 'Misc（包含 PCB、SMD 泡棉）'),
    (('CAP, MLCC', 'CAP MLCC', 'MLCC', 'CAP,', 'CAPACITOR'), 'Capacitor'),
    (('Common Chock', 'Common Choke', 'Chock', 'Choke', 'Transformer', 'Inductor'), 'Inductor'),    (('Diode', 'TVS', 'LED'), 'Diode'),
    (('RS485', 'PHY', 'BASE-T', 'Ethernet Switch', 'multiplexer', 'mux', 'RS232', 'CAN'), 'Interface'),
    (('Power SW', 'Power Switch', 'Buck', 'DC-DC', 'LDO', 'Voltage Regulator'), 'Power'),
    (('SOC', 'Module'), 'Module'),
    (('HCTL',), 'Switch'),
    (('SW,',), 'Switch'),
    (('Res', 'RES-'), 'Resistor'),
    (('Connector', 'Connectors', 'PCIe', 'HDMI', 'USB', 'JTAG', 'Battery base',
      'Jumper', 'Card Edge', 'SMT', '短路帽', 'BS24'), 'SMT connector'),
    (('Crystal', 'Oscillator'), 'Crystal'),
    (('Bead', 'Ferrite'), 'Bead'),
    (('Fuse',), 'Fuse'),
]


def _infer_category_from_desc(desc, key):
    """按描述关键词推断分类；无把握返回 None"""
    text = f'{desc or ""} {key or ""}'.upper()
    for keywords, cat in _DESC_RULES:
        if any(k.upper() in text for k in keywords):
            return cat
    return None


def _build_key_categories(all_rows):
    """构建 料号 -> 分类 的全局映射：
    优先使用任一行已有分类字段，否则用描述推断。同料号跨项目共享分类。"""
    key_cats = {}
    for m in all_rows:
        key = _norm_key(m['mpn'] or m['part_number'])
        if not key:
            continue
        cat = (m['category'] or '').strip()
        if cat not in ELECTRONIC_CATS:
            cat = _infer_category_from_desc(m['description'], key)
        if cat is None:
            continue
        prev = key_cats.get(key)
        # 已确定的分类字段优先于推断结果
        if prev is None or ((m['category'] or '').strip() in ELECTRONIC_CATS
                            and prev not in (m['category'] or '').strip()):
            key_cats[key] = cat
    return key_cats


def _resolve_category(m, key_cats):
    """确定 BOM 料的电子分类：优先本行字段，其次全局 key 映射。"""
    cat = (m['category'] or '').strip()
    if cat in ELECTRONIC_CATS:
        return cat
    key = _norm_key(m['mpn'] or m['part_number'])
    return key_cats.get(key)


def _next_internal_pn(conn, prefix):
    """同前缀下已有最大流水号 +1，生成 10 位内部料号"""
    rows = conn.execute(
        "SELECT internal_pn FROM part WHERE internal_pn LIKE ? "
        "AND length(internal_pn)=10", (f'{prefix}%',)
    ).fetchall()
    max_seq = 0
    for (pn,) in rows:
        try:
            seq = int(pn[-4:]) if pn.startswith(prefix) else 0
        except ValueError:
            seq = 0
        max_seq = max(max_seq, seq)
    return f'{prefix}{max_seq + 1:04d}'


def sync_bom_with_plm(db_path, dry_run=False):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    cm = naming_rules.build_category_map()

    all_rows = conn.execute(
        "SELECT p.*, bl.id AS bl_id, bl.project_id, bl.item_no, bl.quantity, bl.reference "
        "FROM bom_line bl JOIN part p ON bl.part_id = p.id "
        "WHERE bl.is_active=1 ORDER BY bl.project_id, bl.id"
    ).fetchall()

    report = {'synced': [], 'inserted': [], 'skipped_non_electronic': [],
              'unresolved_category': [], 'already': 0}
    planned_inserts = {}
    planned_updates = []

    def _match_plm(key, internal_pn):
        """返回主档记录或 None（精确 -> internal_pn -> 前缀唯一）"""
        plm = conn.execute('SELECT * FROM part WHERE mpn = ?', (key,)).fetchone()
        if plm is None and internal_pn:
            plm = conn.execute('SELECT * FROM part WHERE internal_pn = ?',
                               (internal_pn,)).fetchone()
        if plm is None:
            cands = conn.execute('SELECT * FROM part WHERE mpn LIKE ? LIMIT 2',
                                 (f'{key}%',)).fetchall()
            if len(cands) == 1:
                plm = cands[0]
        return plm

    # 第一批：能匹配主档的料 -> 对齐主档料号/分类
    for m in all_rows:
        key = _norm_key(m['mpn'] or m['part_number'])
        if not key:
            continue
        plm = _match_plm(key, m['internal_pn'])
        if plm is None:
            continue
        updates = {}
        if (plm['mpn'] or '') and (m['mpn'] != plm['mpn']):
            updates['mpn'] = plm['mpn']
        if m['category'] != plm['category'] and (plm['category'] or ''):
            updates['category'] = plm['category']
        if updates:
            planned_updates.append((m['id'], updates))
            report['synced'].append({'id': m['id'], 'key': key,
                                     'internal_pn': plm['internal_pn'],
                                     'changes': updates})
        else:
            report['already'] += 1

    # 第二批：主档缺失的料 -> 补录计划（电子料）
    key_cats = _build_key_categories(all_rows)
    for m in all_rows:
        key = _norm_key(m['mpn'] or m['part_number'])
        if not key:
            continue
        if _match_plm(key, m['internal_pn']) is not None:
            continue
        mcat = (m['category'] or '').strip()
        cat = _resolve_category(m, key_cats)
        if cat is None:
            if mcat in _HARD_SKIP_CATS:
                report['skipped_non_electronic'].append(
                    {'id': m['id'], 'project_id': m['project_id'], 'key': key,
                     'desc': (m['description'] or '')[:40], 'category': mcat})
                continue
            text = f'{key} {m["description"] or ""}'.upper()
            if any(h in text for h in _NON_ELECTRONIC_HINTS):
                report['skipped_non_electronic'].append(
                    {'id': m['id'], 'project_id': m['project_id'], 'key': key,
                     'desc': (m['description'] or '')[:40], 'category': mcat})
                continue
            report['unresolved_category'].append(
                {'id': m['id'], 'project_id': m['project_id'], 'key': key,
                 'desc': (m['description'] or '')[:40],
                 'category': m['category']})
            continue
        rule = cm.get(cat)
        if rule is None:
            report['unresolved_category'].append(
                {'id': m['id'], 'project_id': m['project_id'], 'key': key,
                 'desc': (m['description'] or '')[:40], 'category': cat})
            continue
        if key in planned_inserts:
            planned_inserts[key]['part_ids'].append(m['id'])
            continue
        planned_inserts[key] = {
            'key': key, 'category': cat,
            'name': (m['description'] or m['part_number'] or '')[:200],
            'manufacturer': (m['manufacturer'] or ''),
            'spec': (m['description'] or ''),
            'part_ids': [m['id']],
        }
        report['inserted'].append(
            {'key': key, 'category': cat,
             'name': planned_inserts[key]['name'],
             'materials': planned_inserts[key]['part_ids']})

    if dry_run:
        conn.close()
        return {'dry_run': True, **report, 'n_inserts': len(planned_inserts),
                'n_updates': len(planned_updates),
                'counts': {'synced': len(report['synced']),
                           'inserted': len(report['inserted']),
                           'already': report['already'],
                           'unresolved': len(report['unresolved_category'])}}

    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    # 执行批量更新（对齐主档字段）
    before = conn.total_changes
    for pid, updates in planned_updates:
        set_clause = ', '.join(f'{k} = ?' for k in updates)
        vals = list(updates.values())
        conn.execute(f'UPDATE part SET {set_clause}, updated_at = ? WHERE id = ?',
                     vals + [now, pid])
    updated_count = conn.total_changes - before

    # 执行补录
    inserted_count = 0
    for key, ins in planned_inserts.items():
        internal_pn = _next_internal_pn(conn, cm[ins['category']].prefix)
        conn.execute(
            'INSERT INTO part (internal_pn, mpn, part_number, category, '
            'manufacturer, description, source, created_at) '
            "VALUES (?, ?, ?, ?, ?, ?, 'bom-sync', ?)",
            (internal_pn, key, ins['name'], ins['category'],
             ins['manufacturer'], ins['spec'], now))
        for pid in ins['part_ids']:
            conn.execute('UPDATE part SET internal_pn = ?, category = ?, '
                         'mpn = ?, updated_at = ? WHERE id = ?',
                         (internal_pn, ins['category'], key, now, pid))
        ins['internal_pn'] = internal_pn
        inserted_count += 1

    conn.commit()
    conn.close()
    report['updated_count'] = updated_count
    report['inserted_count'] = inserted_count
    report['dry_run'] = False
    return report


if __name__ == '__main__':
    import sys
    db = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'materials.db')
    dry = '--dry-run' in sys.argv
    res = sync_bom_with_plm(db, dry_run=dry)
    counts = res.get('counts') or {
        'synced': len(res.get('synced', [])),
        'inserted': len(res.get('inserted', [])),
        'already': res.get('already', 0),
        'unresolved': len(res.get('unresolved_category', []))}
    print(f"synced={counts['synced']}, inserted={counts['inserted']}, "
          f"already={counts['already']}, unresolved={counts['unresolved']}")
    if not dry:
        print(f"updated={res.get('updated_count', 0)} rows, "
              f"inserted={res.get('inserted_count', 0)} parts")
    if dry:
        for it in res['inserted']:
            print(f'  INSERT {it["key"]} [{it["category"]}] {it["name"][:40]} '
                  f'-> {len(it["materials"])} material(s)')
        for u in res['unresolved_category']:
            print(f"  UNRES proj={u['project_id']} {u['key'][:40]} | {u['desc'][:40]}")
