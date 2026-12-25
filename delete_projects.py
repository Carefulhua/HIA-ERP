"""删除 MEC(id=1)/Thor(id=2)/TestUpload(id=3) 项目全部数据。主档 plm_part 保留。"""
import sqlite3
import shutil
import os
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, 'data', 'materials.db')


def main(project_ids=(1, 2, 3)):
    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    backup = os.path.join(BASE, 'data', f'backup_before_delete_projects_{ts}.db')
    shutil.copy2(DB, backup)
    print(f'备份: {backup}')

    conn = sqlite3.connect(DB)
    cur = conn.cursor()
    placeholders = ','.join('?' for _ in project_ids)
    counts = {}
    # material_document / inventory_log 无 project_id，需先取物料 id 再删
    cur.execute(f'SELECT id FROM material WHERE project_id IN ({placeholders})', project_ids)
    mat_ids = [r[0] for r in cur.fetchall()]
    if mat_ids:
        pid = ','.join('?' for _ in mat_ids)
        cur.execute(f'DELETE FROM material_document WHERE material_id IN ({pid})', mat_ids)
        counts['material_document'] = cur.rowcount
        cur.execute(f'DELETE FROM inventory_log WHERE material_id IN ({pid})', mat_ids)
        counts['inventory_log'] = cur.rowcount
    else:
        counts['material_document'] = 0
        counts['inventory_log'] = 0

    # purchase_order_item 无 project_id，需先取采购单 id 再删
    cur.execute(f'SELECT id FROM purchase_order WHERE project_id IN ({placeholders})', project_ids)
    po_ids = [r[0] for r in cur.fetchall()]
    if po_ids:
        qid = ','.join('?' for _ in po_ids)
        cur.execute(f'DELETE FROM purchase_order_item WHERE po_id IN ({qid})', po_ids)
        counts['purchase_order_item'] = cur.rowcount
        cur.execute(f'DELETE FROM purchase_order WHERE id IN ({qid})', po_ids)
        counts['purchase_order'] = cur.rowcount
    else:
        counts['purchase_order_item'] = 0
        counts['purchase_order'] = 0

    for t in ['bom_change', 'bom_version', 'material']:
        cur.execute(f'SELECT COUNT(*) FROM {t} WHERE project_id IN ({placeholders})', project_ids)
        n = cur.fetchone()[0]
        if n:
            cur.execute(f'DELETE FROM {t} WHERE project_id IN ({placeholders})', project_ids)
        counts[t] = n

    cur.execute(f'DELETE FROM project WHERE id IN ({placeholders})', project_ids)
    counts['project'] = cur.rowcount
    conn.commit()
    conn.close()

    check = sqlite3.connect(DB)
    remaining = check.execute('SELECT id, name FROM project').fetchall()
    plm_count = check.execute('SELECT COUNT(*) FROM plm_part').fetchone()[0]
    check.close()
    print('删除计数:', counts)
    print('剩余项目:', remaining)
    print('plm_part 计数:', plm_count)


if __name__ == '__main__':
    main()