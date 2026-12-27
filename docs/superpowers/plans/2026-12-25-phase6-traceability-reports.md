# Phase 6: 追溯与报表（批次追溯 / 呆滞 / 缺料 / 齐套 / 看板）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在现有 Flask + SQLite 物料管理中完成单据级批次追溯（批次 → 来源单据/委外单发料批次/来源 PO，以及流向单据与流水）和呆滞库存、缺料、齐套三类报表，并把待审批 PO、待齐套订单、缺料 TOP、待发委外接入仪表盘。

**Architecture:** 沿用同一应用与 SQLite，纯读模型不新增表/列（schema_version 保持 5）。`models/trace.py` 负责 `trace_lot(lot_id)` 的单据级追溯聚合；`models/reports.py` 负责 `get_stagnant_stock`、`get_shortage_report`、`get_kitting_report`、`get_operations_dashboard`，复用 `models/demand.py` 的 `get_shortages` / `get_order_demands` / `summarize_kitting` 与 `stock_move` / `stock_lot` / `shipment_line` / `purchase_order` / `outsourcing_*` 现有数据。`routes/reports.py` 提供 `/reports` 与 `/reports/trace` 页面（全部 `login_required`），模板沿用 Bootstrap 5 + `base.html`，中文文案、Jinja 自动转义。仪表盘路由追加 `ops` 数据，不改既有 `get_dashboard_stats()` 键。

**Tech Stack:** Flask 3.1、SQLite（WAL、只读查询、`get_connection()`）、Jinja2、Bootstrap 5、pytest。

**Spec:** `docs/superpowers/specs/2026-12-25-order-production-integration-design.md`（§3.6 追溯粒度、§3.7 发货对账、§3.8 角色、§3.9 审计、§4/§5 仪表盘改造、§7 阶段 6 验收）

## Global Constraints

- 同一 Flask 应用 + SQLite；本阶段只读查询，不新增表/列、不提升 `schema_version`，不写 `stock_lot`/`stock_move`/`part.stock_qty`；不新增依赖。
- 所有库存数字必须来自 `stock_lot.qty` / `stock_move` 当前持久值；缺口/齐套数字必须复用 `get_shortages()`、`get_order_demands()`、`summarize_kitting()` 的计算结果，保证与流水和已有页面一致。
- 角色保持 `admin` / `approver` / `user`，不新增角色；`/reports`、`/reports/trace` 均为 `@login_required`，无新写接口。
- 所有模型/路由 ID 与数字参数必须先做有符号 64 位整数安全解析；非法/越界输入返回 `None`/空列表或 404，不得触发 `OverflowError`/500。日期时间解析失败抛中文 `ValueError`（模型层），路由层安全兜底。
- 页面全部继承 `templates/base.html`，Bootstrap 5 + 中文文案；禁止 `|safe`；所有输出用 `{{ }}` 自动转义。新增页面无 POST 表单（GET 筛选/查询），若新增任何 POST 必须包含 `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`（`tests/test_security.py` 扫描所有模板）。
- 配送/来源单据链接仅使用既有端点：`shipments.shipment_detail`、`outsourcing.outsourcing_detail`、`po.po_detail`、`orders.order_detail`、`materials.material_detail`、`inventory.stock_overview`。
- 全部提示/标签中文；每个任务独立 commit；测试命令 `venv/bin/python -m pytest ...`（worktree 根目录）；全套基线 187 passed 不得回归。

## Review Focus

1. **追溯链完整且不遗漏历史批次**：`origin_lots` 即使当前余量为 0 也必须返回（主仓批次被发料耗尽后仍能追到上游）；来源单据为采购/委外/调整/期初时 `source` 标签与编号正确；委外成品批次的 `issued_lots` 必须列出外协仓该单全部发料批次；流水关联单据（发货单/委外单/采购单）能解析出编号与关联方。
2. **数字与既有流水/计算一致**：呆滞报表数量之和不得超过 `stock_lot` 当前非零批次，`last_move_at` 取该批次流水最大时间（无流水回退 `received_at`）；缺料报表按物料汇总的 `gap_qty` 必须等于 `get_shortages()` 中同物料缺口之和；齐套报表状态/需求/覆盖/缺口必须与 `get_order_demands()` + `summarize_kitting()` / 订单详情一致。
3. **坏输入与越界 ID**：`trace_lot` 对不存在、非数字、`2**63`、100 位数字、`bool` 均返回 `None`；`get_stagnant_stock` 对非法天数/日期抛中文 `ValueError`，非法仓库返回 `[]`；路由 `/reports/trace?lot_id=...` 对非法/不存在返回 404（无 500），`/reports?days=abc&warehouse_id=abc` 仍 200 并中文提示。
4. **口径与范围**：呆滞按“当前仍有库存且距最后一次流水超过 N 天”统计（默认 30 天，支持仓库过滤与 0 天）；缺料只统计已确认订单未满足缺口（不含在途提示扣减）；齐套报表统计 `已确认/生产中/部分发货` 订单，排除草稿/已取消/已完成；不引入税额、单位换算、质检、加工费。
5. **页面与权限契约**：未登录访问 `/reports`、`/reports/trace` 重定向登录；`/reports` 同时展示追溯表单 + 三张报表与过滤表单；`/reports/trace` 展示批次、来源单据、来源/发料批次、流水；`/stock` 批次行提供跳转追溯链接；仪表盘新增待审批采购单、待齐套订单、待发委外卡片及缺料 TOP 表，原有仪表盘内容不回归。

---

### Task 1: 批次追溯模型 (`models/trace.py`)

**Files:**
- Create: `models/trace.py`
- Modify: `models/__init__.py`（`from .trace import *`）
- Test: `tests/test_trace_models.py`

**Interfaces:**
- Consumes: `models.db.get_connection`、既有 `stock_lot`/`stock_move`/`part`/`warehouse`/`supplier`/`users`/`purchase_order`/`outsourcing_order`/`outsourcing_material`/`shipment`/`sales_order`/`customer` 表。
- Produces:
  - `models.trace.trace_lot(lot_id) -> dict[str, Any] | None`（`__all__ = ['trace_lot']`）：
    - 解析有符号 64 位 ID；非法/越界/不存在返回 `None`。
    - 返回 `{'lot', 'source', 'origin_lots', 'issued_lots', 'moves'}`：
      - `lot`: `stock_lot.*` + `internal_pn, part_number, description, unit, item_type, warehouse_name, warehouse_code, warehouse_type, supplier_name`。
      - `source`: `{'doc_type', 'doc_id', 'label', 'doc_no', 'status', 'supplier_name', 'sales_order_no'}`。`source_type='purchase'` 查 `purchase_order`（`doc_type='purchase_order', label='采购订单', doc_no=order_number`，含供应商/状态）；`source_type IN ('outsourcing','outsourcing_issue')` 查 `outsourcing_order`（`doc_type='outsourcing_order', label='委外单', doc_no=out_no`，含供应商/状态/来源销售订单号）；`adjust` → `label='库存调整'`；`initial` → `label='期初库存'`；其余 label 为空串。无对应单据时保留 label、`doc_id=None`、编号/状态空串。
      - `origin_lots`: 当来源为委外单（`source.doc_type=='outsourcing_order'`）时，查询该单在调用连接内**主仓发料流水**：`stock_move.move_type='委外发料' AND ref_type='outsourcing_order' AND ref_id=?` 关联 `stock_lot`（`DISTINCT` 批次，含当前余量即使为 0），返回 `id, lot_no, part_id, internal_pn, part_number, description, warehouse_name, warehouse_code, qty, source_type, source_id, source_doc_no`（`source_doc_no` 按该来源批次的 `source_type/source_id` 解析采购单号/委外单号）；非委外单来源返回 `[]`。
      - `issued_lots`: 当来源为委外单时，查询 `stock_lot.source_type='outsourcing_issue' AND source_id=?` 全部批次（即使余量 0），字段同上（`source_doc_no` 为委外单号）；否则 `[]`。
      - `moves`: `stock_move WHERE lot_id=? ORDER BY id`，join part/from/to warehouse/users，返回 `id, move_type, qty, lot_id, part_id, from_warehouse_id, to_warehouse_id, from_warehouse_name, to_warehouse_name, ref_type, ref_id, operator_id, operator_name, notes, created_at, doc_type, doc_id, doc_no, doc_status, party_name, related_order_no`；按 `ref_type/ref_id` 解析：`shipment` → 发货单号/状态/客户名/订单号；`outsourcing_order` → 委外单号/状态/加工厂名/来源销售订单号；`purchase_order` → 采购单号/状态/供应商名；其他保留 type/id、其余空串。解析单据 ID 时同样防越界。
    - 全部查询通过单个连接并在 `finally` 关闭。

- [ ] **Step 1: 写失败测试** `tests/test_trace_models.py`

```python
import pytest
import models
from models import transaction


def test_trace_purchase_lot_source_and_moves(app, make_part, make_supplier):
    part_id = make_part('R-TR-PO')
    supplier_id = make_supplier('采购供应商-TR')
    po_id, po_no = models.create_po(supplier_id, None, [
        {'part_number': 'R-TR-PO', 'quantity': 10, 'unit_price': 2},
    ])
    models.approve_po(po_id, 1)
    item = models.get_po_items(po_id)[0]
    models.receive_po(po_id, {item['id']: 10}, user_id=1)
    lot = models.get_lots(part_id=part_id)[0]

    trace = models.trace_lot(lot['id'])
    assert trace['lot']['id'] == lot['id']
    assert trace['lot']['part_number'] == 'R-TR-PO'
    assert trace['lot']['warehouse_code'] == 'WH-MAIN'
    assert trace['source'] == {
        'doc_type': 'purchase_order', 'doc_id': po_id, 'label': '采购订单',
        'doc_no': po_no, 'status': '已完成', 'supplier_name': '采购供应商-TR',
        'sales_order_no': '',
    }
    assert trace['origin_lots'] == [] and trace['issued_lots'] == []
    assert len(trace['moves']) == 1
    move = trace['moves'][0]
    assert move['move_type'] == '采购入库' and move['qty'] == 10.0
    assert move['doc_type'] == 'purchase_order' and move['doc_no'] == po_no
    assert move['party_name'] == '采购供应商-TR'


def test_trace_outsourcing_lot_origin_issue_lots_and_shipment_flow(
        app, make_part, make_supplier):
    raw_id = make_part('R-TR-OUT')
    fg_id = make_part('FG-TR-OUT', item_type='成品')
    models.add_product_bom_line(fg_id, 'R-TR-OUT', qty=1)
    supplier_id = make_supplier('加工厂-TR')
    customer_id = models.create_customer('追溯客户-TR')

    po_id, po_no = models.create_po(supplier_id, None, [
        {'part_number': 'R-TR-OUT', 'quantity': 10, 'unit_price': 2},
    ])
    models.approve_po(po_id, 1)
    item = models.get_po_items(po_id)[0]
    models.receive_po(po_id, {item['id']: 10}, user_id=1)
    raw_lot = models.get_lots(part_id=raw_id)[0]

    out_id, out_no = models.create_outsourcing_order(
        supplier_id, fg_id, 2, created_by=1)
    models.issue_outsourcing_materials(out_id, user_id=1)
    models.receive_outsourcing_order(out_id, 2, user_id=1)
    finished_lot = models.get_lots(part_id=fg_id)[0]

    sub_wh = next(w for w in models.get_warehouses() if w['code'] == f'WH-SUB-{supplier_id}')
    issue_lot = next(
        lot for lot in models.get_lots(part_id=raw_id, warehouse_id=sub_wh['id'],
                                       include_zero=True)
        if lot['source_type'] == 'outsourcing_issue'
    )

    trace = models.trace_lot(finished_lot['id'])
    assert trace['source']['doc_type'] == 'outsourcing_order'
    assert trace['source']['doc_no'] == out_no
    assert trace['source']['supplier_name'] == '加工厂-TR'
    assert [l['id'] for l in trace['origin_lots']] == [raw_lot['id']]
    assert trace['origin_lots'][0]['source_doc_no'] == po_no
    assert [l['id'] for l in trace['issued_lots']] == [issue_lot['id']]

    order_id, _ = models.create_sales_order(customer_id, [
        {'product_part_id': fg_id, 'qty': 2, 'unit_price': 50},
    ])
    models.confirm_sales_order(order_id, 1)
    line = models.get_sales_order_lines(order_id)[0]
    ship_id, ship_no = models.create_shipment(order_id, [
        {'order_line_id': line['id'], 'qty': 2, 'lot_id': finished_lot['id']},
    ], created_by=1)
    models.ship_shipment(ship_id, user_id=1)

    trace2 = models.trace_lot(finished_lot['id'])
    types = [m['move_type'] for m in trace2['moves']]
    assert '委外入库' in types and '销售出库' in types
    sale = next(m for m in trace2['moves'] if m['move_type'] == '销售出库')
    assert sale['doc_type'] == 'shipment' and sale['doc_no'] == ship_no
    assert sale['party_name'] == '追溯客户-TR' and sale['related_order_no']

    raw_trace = models.trace_lot(raw_lot['id'])
    raw_types = [m['move_type'] for m in raw_trace['moves']]
    assert raw_types == ['采购入库', '委外发料']
    issue_move = raw_trace['moves'][1]
    assert issue_move['doc_type'] == 'outsourcing_order'
    assert issue_move['doc_no'] == out_no
    assert raw_trace['source']['doc_no'] == po_no


def test_trace_adjust_lot_and_invalid_ids(app, make_part):
    part_id = make_part('R-TR-ADJ')
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        lot_id = models.stock_in(
            conn, part_id=part_id, warehouse_id=wh, qty=5,
            move_type='库存调整', lot_no='ADJ-TR', source_type='adjust',
            ref_type='adjust',
        )
    trace = models.trace_lot(lot_id)
    assert trace['source']['doc_type'] == '' and trace['source']['label'] == '库存调整'
    assert trace['origin_lots'] == [] and trace['issued_lots'] == []
    assert [m['move_type'] for m in trace['moves']] == ['库存调整']

    assert models.trace_lot('abc') is None
    assert models.trace_lot(True) is None
    assert models.trace_lot(2 ** 63) is None
    assert models.trace_lot(999999) is None
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_trace_models.py -v`
Expected: FAIL（`AttributeError: module 'models' has no attribute 'trace_lot'`）。

- [ ] **Step 3: 实现 `models/trace.py`** 并按 Interfaces 导出到 `models/__init__.py`；所有辅助函数以 `_` 开头，`__all__ = ['trace_lot']`。注意 `source_type='outsourcing_issue'` 的外协仓批次本身也通过 `source_id` 指向委外单；主仓来源批次当前余量可能为 0 不得过滤。

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_trace_models.py -q`
Expected: 3 passed。

- [ ] **Step 5: Commit**

```bash
git add models/trace.py models/__init__.py tests/test_trace_models.py
git commit -m "feat: add lot-level traceability model"
```

---

### Task 2: 报表模型（呆滞 / 缺料 / 齐套 / 看板指标）

**Files:**
- Create: `models/reports.py`
- Modify: `models/__init__.py`（`from .reports import *`）
- Test: `tests/test_reports_models.py`

**Interfaces:**
- Consumes: `models.db.get_connection`、`models.demand.get_shortages` / `get_order_demands` / `summarize_kitting`、`stock_lot`、`stock_move`、`sales_order` 等现有表。
- Produces（`__all__` 全部导出）：
  - `get_stagnant_stock(days=30, as_of=None, warehouse_id=None) -> list[dict]`：
    - `days` 接受整数或数字字符串，拒绝 `bool`/小数/非数字/负数，失败抛 `ValueError('呆滞天数必须为非负整数')`；`as_of` 为 `None` 时取 `datetime.now()`，否则接受 `datetime` 或 ISO 日期/时间字符串（`YYYY-MM-DD` / `YYYY-MM-DD HH:MM:SS` / ISO `T`），非法抛 `ValueError('日期格式无效')`；`warehouse_id` 为空则全部，有值但非法/越界返回 `[]`。
    - 仅统计 `stock_lot.qty > 1e-9` 的批次；对每批次取最后流水时间 `MAX(stock_move.created_at) WHERE lot_id = sl.id`，无流水回退 `sl.received_at`；`idle_days = floor((as_of - last_time).total_seconds() / 86400)`；保留 `idle_seconds >= days*86400` 的批次。返回字段：`id, part_id, internal_pn, part_number, description, unit, item_type, lot_no, qty, source_type, source_id, received_at, warehouse_id, warehouse_name, warehouse_code, last_move_at, idle_days`；按 `idle_days DESC, id ASC` 排序。
  - `get_shortage_report() -> list[dict]`：调用 `get_shortages()` 并按 `part_id` 聚合；字段 `part_id, internal_pn, part_number, description, unit, item_type, gap_qty`（同物料缺口求和）、`demand_count`（需求行数）、`order_count`（去重订单数）、`order_nos`（去重订单号按首次出现顺序用 `', '` 连接）；按 `gap_qty DESC, part_id ASC` 排序。
  - `get_kitting_report() -> list[dict]`：查询 `sales_order.status IN ('已确认','生产中','部分发货')` 的订单（`ORDER BY so.id DESC`），对每个订单调用 `get_order_demands(order_id)` 与 `summarize_kitting()`；字段 `order_id, order_no, customer_id, customer_name, order_date, due_date, status, line_count, kitting_status, required_qty, covered_qty, gap_qty`。
  - `get_operations_dashboard() -> dict[str, Any]`：返回 `{'pending_po_count', 'pending_kitting_order_count', 'pending_outsourcing_count', 'shortage_top'}`：`pending_po_count` = `purchase_order.status='待审批'` 数量；`pending_kitting_order_count` = 齐套报表中 `kitting_status != '已齐套'` 订单数；`pending_outsourcing_count` = `outsourcing_order.status='待发料'` 数量；`shortage_top` = 缺料报表前 5 条，每项 `{'part_id','internal_pn','part_number','description','unit','gap_qty'}`。
  - 所有函数自带连接并在 `finally` 关闭；无写操作。

- [ ] **Step 1: 写失败测试** `tests/test_reports_models.py`

```python
from datetime import datetime
import pytest
import models
from models import transaction


def _stock_in(part_id, qty, lot_no, source_type='adjust'):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        return models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                               move_type='库存调整', lot_no=lot_no,
                               source_type=source_type)


def test_stagnant_stock_days_warehouse_and_validation(app, make_part):
    part_id = make_part('R-IDLE-T')
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        old_id = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=5,
                                 move_type='库存调整', lot_no='OLD', source_type='adjust')
        recent_id = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=3,
                                    move_type='库存调整', lot_no='RECENT', source_type='adjust')
        gone_id = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=4,
                                  move_type='库存调整', lot_no='GONE', source_type='adjust')
        conn.execute("UPDATE stock_lot SET received_at = '2026-11-01 00:00:00' WHERE id = ?", (old_id,))
        conn.execute("UPDATE stock_move SET created_at = '2026-11-01 00:00:00' WHERE lot_id = ?", (old_id,))
        conn.execute("UPDATE stock_lot SET received_at = '2026-12-20 00:00:00' WHERE id = ?", (recent_id,))
        conn.execute("UPDATE stock_move SET created_at = '2026-12-20 00:00:00' WHERE lot_id = ?", (recent_id,))
        models.stock_out(conn, lot_id=gone_id, qty=4, move_type='库存调整')
    rows = models.get_stagnant_stock(days=30, as_of='2026-12-31')
    assert [r['id'] for r in rows] == [old_id]
    assert rows[0]['idle_days'] == 60 and rows[0]['qty'] == 5.0
    assert rows[0]['lot_no'] == 'OLD' and rows[0]['warehouse_code'] == 'WH-MAIN'
    ids0 = [r['id'] for r in models.get_stagnant_stock(days=0, as_of='2026-12-31')]
    assert ids0 == [old_id, recent_id]
    assert models.get_stagnant_stock(days=0, as_of='2026-12-31', warehouse_id=99999) == []
    for bad in (-1, True, 'abc', 1.5, None):
        with pytest.raises(ValueError, match='呆滞天数必须为非负整数'):
            models.get_stagnant_stock(days=bad)
    with pytest.raises(ValueError, match='日期格式无效'):
        models.get_stagnant_stock(days=1, as_of='not-a-date')


def test_shortage_report_aggregates_parts_and_matches_shortages(app, make_part):
    fg = make_part('FG-RPT-T', item_type='成品')
    r1 = make_part('R-RPT1-T')
    r2 = make_part('R-RPT2-T')
    models.add_product_bom_line(fg, 'R-RPT1-T', qty=2)
    models.add_product_bom_line(fg, 'R-RPT2-T', qty=1)
    cid = models.create_customer('报表客户-T')
    o1, no1 = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 5, 'unit_price': 1}])
    o2, no2 = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 2, 'unit_price': 1}])
    models.confirm_sales_order(o1, 1)
    models.confirm_sales_order(o2, 1)

    rows = models.get_shortage_report()
    assert [r['part_id'] for r in rows] == [r1, r2]
    r1_row = rows[0]
    assert r1_row['gap_qty'] == pytest.approx(14.0)
    assert r1_row['demand_count'] == 2 and r1_row['order_count'] == 2
    assert no1 in r1_row['order_nos'] and no2 in r1_row['order_nos']
    assert r1_row['gap_qty'] == pytest.approx(sum(
        s['gap_qty'] for s in models.get_shortages() if s['part_id'] == r1))


def test_shortage_report_empty(app):
    assert models.get_shortage_report() == []


def test_kitting_report_tracks_partial_full_and_excludes_draft_cancelled(app, make_part):
    fg = make_part('FG-KIT-T', item_type='成品')
    leaf = make_part('R-KIT-T')
    models.add_product_bom_line(fg, 'R-KIT-T', qty=2)
    cid = models.create_customer('齐套客户-T')
    oid, order_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 3, 'unit_price': 10},
    ])
    models.confirm_sales_order(oid, 1)
    draft_id, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 1, 'unit_price': 10},
    ])

    rows = models.get_kitting_report()
    assert [r['order_id'] for r in rows] == [oid]
    row = rows[0]
    assert row['order_no'] == order_no and row['line_count'] == 1
    assert row['kitting_status'] == '待齐套'
    assert row['required_qty'] == pytest.approx(6.0)
    assert row['covered_qty'] == pytest.approx(0.0)
    assert row['gap_qty'] == pytest.approx(6.0)

    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=2,
                        move_type='库存调整', lot_no='K1', source_type='adjust')
        models.refresh_demand_reservations(conn)
    row = models.get_kitting_report()[0]
    assert row['kitting_status'] == '部分齐套'
    assert row['covered_qty'] == pytest.approx(2.0)
    assert row['gap_qty'] == pytest.approx(4.0)
    assert models.get_sales_order_view(oid)['kitting']['kitting_status'] == '部分齐套'

    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=4,
                        move_type='库存调整', lot_no='K2', source_type='adjust')
        models.refresh_demand_reservations(conn)
    row = models.get_kitting_report()[0]
    assert row['kitting_status'] == '已齐套' and row['gap_qty'] == pytest.approx(0.0)

    with transaction() as conn:
        conn.execute("UPDATE sales_order SET status = '已取消' WHERE id = ?", (draft_id,))
    assert [r['order_id'] for r in models.get_kitting_report()] == [oid]


def test_operations_dashboard_counts_and_shortage_top(app, make_part, make_supplier):
    fg = make_part('FG-OPS-T', item_type='成品')
    leaf = make_part('R-OPS-T')
    models.add_product_bom_line(fg, 'R-OPS-T', qty=2)
    supplier_id = make_supplier('看板供应商-T')
    cid = models.create_customer('看板客户-T')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 3, 'unit_price': 1},
    ])
    models.confirm_sales_order(oid, 1)
    models.create_po(supplier_id, None, [
        {'part_number': 'R-OPS-T', 'quantity': 2, 'unit_price': 1},
    ])
    models.create_outsourcing_order(supplier_id, fg, 1)

    ops = models.get_operations_dashboard()
    assert ops['pending_po_count'] == 1
    assert ops['pending_kitting_order_count'] == 1
    assert ops['pending_outsourcing_count'] == 1
    assert len(ops['shortage_top']) == 1
    top = ops['shortage_top'][0]
    assert top['part_id'] == leaf and top['gap_qty'] == pytest.approx(6.0)
    assert top['part_number'] == 'R-OPS-T'
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_reports_models.py -v`
Expected: FAIL（缺少 `get_stagnant_stock` / `get_shortage_report` / `get_kitting_report` / `get_operations_dashboard`）。

- [ ] **Step 3: 实现 `models/reports.py`** 并导出到 `models/__init__.py`。注意 `get_stagnant_stock` 校验 `days` 时不要接受 `bool`；`get_kitting_report` 用 `SUM`/`COUNT` 或查询订单行数，`line_count` 必须为订单行数；`get_operations_dashboard` 复用缺料/齐套报表避免重复口径。

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_reports_models.py -q`
Expected: 5 passed。

- [ ] **Step 5: Commit**

```bash
git add models/reports.py models/__init__.py tests/test_reports_models.py
git commit -m "feat: add stagnant, shortage, kitting and dashboard report models"
```

---

### Task 3: 仪表盘接入待审批 PO / 待齐套订单 / 缺料 TOP / 待发委外

**Files:**
- Modify: `routes/dashboard.py`（`index()` 增加 `ops = models.get_operations_dashboard()` 并传入模板）
- Modify: `templates/dashboard.html`（新增三张指标卡 + 缺料 TOP5 表格）
- Test: `tests/test_dashboard_ops.py`

**Interfaces:**
- Consumes: Task 2 `models.get_operations_dashboard()`；既有 `models.get_dashboard_stats()`、`get_projects()`、`PROCUREMENT_STATUS` 保持不变。
- Produces:
  - `GET /dashboard` 模板新增 `ops` 变量：`ops.pending_po_count`、`ops.pending_kitting_order_count`、`ops.pending_outsourcing_count`、`ops.shortage_top`（列表项含 `part_id, internal_pn, part_number, description, unit, gap_qty`）。
  - 卡片标题必须精确包含 `待审批采购单`、`待齐套订单`、`待发委外`，数值分别显示 `ops.pending_po_count`、`ops.pending_kitting_order_count`、`ops.pending_outsourcing_count`；缺料卡片标题包含 `缺料 TOP` 并展示列表。
  - 卡片链接：待审批采购单 → `url_for('po.list_pos', status='待审批')`；待齐套订单 → `url_for('planning.planning')`；待发委外 → `url_for('outsourcing.list_outsourcing', status='待发料')`；缺料 TOP 卡片/更多链接 → `url_for('reports.index')`。
  - 缺料 TOP 表列：内部料号、料号、描述、单位、缺口数量；空时显示 `暂无缺料`。

- [ ] **Step 1: 写失败测试** `tests/test_dashboard_ops.py`

```python
import models


def test_dashboard_shows_operation_cards_and_shortage_top(
        client, login, make_user, make_part, make_supplier):
    make_user('dashuser', 'pw123456', 'user')
    login('dashuser', 'pw123456')
    fg = make_part('FG-DASH-OPS', item_type='成品')
    leaf = make_part('R-DASH-OPS')
    models.add_product_bom_line(fg, 'R-DASH-OPS', qty=2)
    supplier_id = make_supplier('看板供应商-OPS')
    cid = models.create_customer('看板客户-OPS')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 3, 'unit_price': 1},
    ])
    models.confirm_sales_order(oid, 1)
    models.create_po(supplier_id, None, [
        {'part_number': 'R-DASH-OPS', 'quantity': 2, 'unit_price': 1},
    ])
    models.create_outsourcing_order(supplier_id, fg, 1)

    page = client.get('/dashboard')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    for text in ('待审批采购单', '待齐套订单', '待发委外', '缺料 TOP', 'R-DASH-OPS',
                 '/purchase-orders?status=', '/planning', '/outsourcing?status=', '/reports'):
        assert text in html
    ops = models.get_operations_dashboard()
    assert ops['pending_po_count'] == 1 and ops['pending_outsourcing_count'] == 1
    assert ops['pending_kitting_order_count'] == 1 and ops['shortage_top'][0]['part_id'] == leaf


def test_dashboard_empty_shortage_message(client, login, make_user):
    make_user('dashuser2', 'pw123456', 'user')
    login('dashuser2', 'pw123456')
    html = client.get('/dashboard').get_data(as_text=True)
    assert '暂无缺料' in html
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_dashboard_ops.py -v`
Expected: FAIL（页面无新标签 / `ops` 未传入）。

- [ ] **Step 3: 实现** 仪表盘路由与模板；保留原有统计卡与 Chart.js 脚本不变，仅追加新 row/card/table，所有输出 `{{ }}` 自动转义。

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_dashboard_ops.py tests/test_security.py -q`
Expected: 全部 passed。

- [ ] **Step 5: Commit**

```bash
git add routes/dashboard.py templates/dashboard.html tests/test_dashboard_ops.py
git commit -m "feat: surface PO, kitting, shortage and outsourcing metrics on dashboard"
```

---

### Task 4: 报表/追溯路由、模板、导航与库存页链接

**Files:**
- Create: `routes/reports.py`、`templates/reports.html`、`templates/trace_detail.html`
- Modify: `app.py`（注册 `reports_bp`）、`templates/base.html`（导航新增「报表与追溯」）、`templates/stock.html`（批次表新增追溯链接列）
- Test: `tests/test_reports_routes.py`

**Interfaces:**
- Consumes: Task 1 `trace_lot`、Task 2 `get_stagnant_stock` / `get_shortage_report` / `get_kitting_report`；`routes.auth.login_required`；`models.get_warehouses`、`get_lots`。
- Produces 路由（`reports_bp = Blueprint('reports', __name__)`，全部 `@login_required`）：
  - `reports.index` — `GET /reports`：参数 `days`（空→30；合法整数 0..3650 否则 flash `呆滞天数必须为 0~3650 的整数` 并用 30）、`warehouse_id`（安全解析否则视为全部）；模板变量 `days, warehouse_id, warehouses, stagnant, shortages, kitting`。调用 `get_stagnant_stock` 出错时 flash 中文错误并置 `stagnant=[]`（防御性）。
  - `reports.trace_lot` — `GET /reports/trace`：参数 `lot_id`；为空渲染 `trace_detail.html`（`trace=None, lot_id=''`，200 显示查询表单）；非法/越界/不存在 → `abort(404)`；存在渲染 `trace_detail.html`（`trace, lot_id`）。
  - 模板 `reports.html`：标题「报表与追溯」；追溯查询卡（GET `/reports/trace`，`lot_id` 数字输入 + 提交「追溯批次」+ 库存页链接）；呆滞库存卡（GET `/reports` 隐藏/保留 filter：`days` 数字输入、仓库下拉、提交筛选；表列：物料、仓库、批次号、数量、来源类型、入库时间、最后变动、呆滞天数、操作→追溯）；缺料汇总表（内部料号/料号/描述/单位/缺口数量/需求行数/订单数/涉及订单；空 `暂无缺料`）；齐套报表（订单号链接订单详情、客户、交期、订单状态、齐套状态徽标、需求/覆盖/缺口；空 `暂无齐套数据`）。
  - 模板 `trace_detail.html`：标题「批次追溯」；`trace is none` 时渲染 lot 查询表单；否则批次信息卡（料号/内部料号/描述/仓库/批次号/数量/来源类型/来源ID/供应商/收货时间）、来源单据卡（来源标签/单号/状态/供应商/销售订单号，按 doc_type 链接 `po.po_detail` 或 `outsourcing.outsourcing_detail`）、来源发料批次表（`origin_lots`，无则 `无上游批次`）、外协仓发料批次表（`issued_lots`，无则 `无关联发料批次`）、库存流水表（`moves`：时间/类型/数量/调出仓/调入仓/关联单据（链接/编号）/状态/关联方/备注，空 `暂无库存流水`）。来源/发料批次每行附 `url_for('reports.trace_lot', lot_id=lot.id)` 追溯链接。
  - `templates/base.html`：在「委外加工」后新增 `<li class="nav-item"><a class="nav-link" href="{{ url_for('reports.index') }}"><i class="bi bi-graph-up"></i> 报表与追溯</a></li>`。
  - `templates/stock.html`：库存批次表头加「追溯」，每行加 `<a href="{{ url_for('reports.trace_lot', lot_id=lot.id) }}">追溯</a>`，空行 colspan 加 1。
  - `app.py`：注册 `from routes.reports import reports_bp; app.register_blueprint(reports_bp)`（放在 `statements_bp` 之后）。

- [ ] **Step 1: 写失败测试** `tests/test_reports_routes.py`

```python
import models
from models import transaction


def _lot(part_id, qty=5, lot_no='RPT-LOT'):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        return models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                               move_type='库存调整', lot_no=lot_no, source_type='adjust')


def test_reports_and_trace_require_login(client):
    for path in ('/reports', '/reports/trace', '/reports/trace?lot_id=1'):
        resp = client.get(path)
        assert resp.status_code == 302 and '/login' in resp.headers['Location']


def test_reports_page_renders_sections_filters_and_trace_link(
        app, client, login, make_user, make_part):
    make_user('rptuser', 'pw123456', 'user')
    login('rptuser', 'pw123456')
    fg = make_part('FG-RPT-RT', item_type='成品')
    leaf = make_part('R-RPT-RT')
    models.add_product_bom_line(fg, 'R-RPT-RT', qty=2)
    cid = models.create_customer('报表路由客户')
    oid, order_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 2, 'unit_price': 5},
    ])
    models.confirm_sales_order(oid, 1)
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        old_lot = models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=1,
                                  move_type='库存调整', lot_no='OLD-RPT-RT',
                                  source_type='adjust')
        conn.execute("UPDATE stock_lot SET received_at = '2020-01-01 00:00:00' WHERE id = ?", (old_lot,))
        conn.execute("UPDATE stock_move SET created_at = '2020-01-01 00:00:00' WHERE lot_id = ?", (old_lot,))
        models.refresh_demand_reservations(conn)
    wh_id = models.get_warehouses()[0]['id']

    page = client.get(f'/reports?days=30&warehouse_id={wh_id}')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    for text in ('报表与追溯', '呆滞库存', '缺料汇总', '齐套报表', order_no,
                 'FG-RPT-RT', 'R-RPT-RT', 'OLD-RPT-RT', '部分齐套',
                 f'/reports/trace?lot_id={old_lot}'):
        assert text in html

    bad = client.get('/reports?days=abc&warehouse_id=abc')
    assert bad.status_code == 200
    assert '呆滞天数必须为 0~3650 的整数' in bad.get_data(as_text=True)


def test_trace_page_renders_lot_source_and_moves_and_404s(
        app, client, login, make_user, make_part):
    make_user('rptuser2', 'pw123456', 'user')
    login('rptuser2', 'pw123456')
    part_id = make_part('R-TRACE-RT')
    lot_id = _lot(part_id, qty=7, lot_no='TR-RT-LOT')

    empty = client.get('/reports/trace')
    assert empty.status_code == 200 and '批次追溯' in empty.get_data(as_text=True)
    page = client.get(f'/reports/trace?lot_id={lot_id}')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    for text in ('批次追溯', 'R-TRACE-RT', 'TR-RT-LOT', '库存调整', '库存流水'):
        assert text in html
    for bad in ('abc', str(2 ** 63), '99999999'):
        assert client.get(f'/reports/trace?lot_id={bad}').status_code == 404


def test_stock_page_links_to_lot_trace(client, login, make_user, make_part):
    make_user('rptuser3', 'pw123456', 'user')
    login('rptuser3', 'pw123456')
    part_id = make_part('R-STOCK-LINK')
    lot_id = _lot(part_id, qty=2, lot_no='LINK-LOT')
    html = client.get('/stock').get_data(as_text=True)
    assert '追溯' in html and f'/reports/trace?lot_id={lot_id}' in html
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_reports_routes.py -v`
Expected: FAIL（路由/模板不存在，404/无新导航）。

- [ ] **Step 3: 实现** 路由、两个模板、导航与 `stock.html` 链接；确认端点名与既有链接一致，所有模板无 `|safe`，页面 GET 表单无需 CSRF；若新增 POST 表单需加 CSRF（本计划不新增 POST）。

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_reports_routes.py tests/test_security.py tests/test_inventory_routes.py -q`
Expected: 全部 passed（含模板扫描）。

- [ ] **Step 5: Commit**

```bash
git add routes/reports.py app.py templates/base.html templates/stock.html templates/reports.html templates/trace_detail.html tests/test_reports_routes.py
git commit -m "feat: add traceability and report pages with navigation"
```

---

### Task 5: 阶段 6 端到端验收与全量验证

**Files:**
- Create: `tests/test_phase6_acceptance.py`
- 不预期修改生产代码（若验收暴露真实缺陷，修复并记录原因）。

**Interfaces:**
- Consumes: Task 1–4 全部接口；`app`/`client`/`make_part`/`make_supplier`/`make_user`/`login` fixtures。
- Produces: 端到端验证据；全套 pytest 与 `import app, models` 验证。

- [ ] **Step 1: 写验收测试** `tests/test_phase6_acceptance.py`

```python
from datetime import datetime
import pytest
import models
from models import transaction


def test_phase6_trace_reports_dashboard_end_to_end(
        app, client, make_part, make_supplier, make_user, login):
    user_id = make_user('p6user', 'pw123456', 'user')
    assert login('p6user', 'pw123456').status_code == 302
    supplier_id = make_supplier('加工厂-P6')
    fg = make_part('FG-P6', item_type='成品')
    raw = make_part('R-P6')
    models.add_product_bom_line(fg, 'R-P6', qty=2)

    po_id, po_no = models.create_po(supplier_id, None, [
        {'part_number': 'R-P6', 'quantity': 5, 'unit_price': 2},
    ])
    models.approve_po(po_id, user_id)
    item = models.get_po_items(po_id)[0]
    models.receive_po(po_id, {item['id']: 5}, user_id=user_id)
    raw_lot = models.get_lots(part_id=raw)[0]

    out_id, out_no = models.create_outsourcing_order(
        supplier_id, fg, 2, created_by=user_id)
    models.issue_outsourcing_materials(out_id, user_id=user_id)
    models.receive_outsourcing_order(out_id, 2, user_id=user_id)
    fg_lot = models.get_lots(part_id=fg)[0]
    assert fg_lot['source_type'] == 'outsourcing' and fg_lot['source_id'] == out_id

    cid = models.create_customer('验收客户-P6')
    order1, order1_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 2, 'unit_price': 50},
    ])
    models.confirm_sales_order(order1, user_id)
    line1 = models.get_sales_order_lines(order1)[0]
    ship_id, ship_no = models.create_shipment(order1, [
        {'order_line_id': line1['id'], 'qty': 2, 'lot_id': fg_lot['id']},
    ], created_by=user_id)
    models.ship_shipment(ship_id, user_id=user_id)
    assert models.get_sales_order(order1)['status'] == '已完成'

    # 追溯：成品批次 -> 委外单 -> 主仓来源发料批次（可追到采购单）-> 销售出库
    trace = models.trace_lot(fg_lot['id'])
    assert trace['source']['doc_no'] == out_no
    assert raw_lot['id'] in [l['id'] for l in trace['origin_lots']]
    assert trace['origin_lots'][0]['source_doc_no'] == po_no
    assert trace['issued_lots']
    moves = {m['move_type']: m for m in trace['moves']}
    assert moves['委外入库']['doc_no'] == out_no
    assert moves['销售出库']['doc_no'] == ship_no and moves['销售出库']['party_name'] == '验收客户-P6'
    raw_trace = models.trace_lot(raw_lot['id'])
    assert raw_trace['source']['doc_no'] == po_no
    assert [m['move_type'] for m in raw_trace['moves']] == ['采购入库', '委外发料']

    # 待齐套订单与缺料
    order2, order2_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 4, 'unit_price': 50},
    ])
    models.confirm_sales_order(order2, user_id)
    shortages = models.get_shortages(order2)
    assert shortages
    for row in models.get_shortage_report():
        part_gap = sum(s['gap_qty'] for s in models.get_shortages()
                       if s['part_id'] == row['part_id'])
        assert row['gap_qty'] == pytest.approx(part_gap)
    kitting = models.get_kitting_report()
    assert any(r['order_id'] == order2 for r in kitting)
    row2 = next(r for r in kitting if r['order_id'] == order2)
    view2 = models.get_sales_order_view(order2)
    assert row2['kitting_status'] == view2['kitting']['kitting_status']
    assert row2['gap_qty'] == pytest.approx(view2['kitting']['gap_qty'])

    # 看板：待审批 PO、待齐套订单、待发委外、缺料 TOP
    models.create_po(supplier_id, None, [
        {'part_number': 'R-P6', 'quantity': 2, 'unit_price': 1},
    ])
    models.create_outsourcing_order(supplier_id, fg, 1, created_by=user_id)
    dash_html = client.get('/dashboard').get_data(as_text=True)
    for text in ('待审批采购单', '待齐套订单', '待发委外', '缺料 TOP', 'R-P6'):
        assert text in dash_html

    # 呆滞报表与页面
    idle_part = make_part('R-IDLE-P6')
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        idle_lot = models.stock_in(conn, part_id=idle_part, warehouse_id=wh,
                                   qty=2, move_type='库存调整',
                                   lot_no='IDLE-P6', source_type='adjust')
        conn.execute("UPDATE stock_lot SET received_at = '2020-01-01 00:00:00' WHERE id = ?", (idle_lot,))
        conn.execute("UPDATE stock_move SET created_at = '2020-01-01 00:00:00' WHERE lot_id = ?", (idle_lot,))
    idle_rows = models.get_stagnant_stock(days=30, as_of='2020-02-01')
    assert [r['id'] for r in idle_rows] == [idle_lot]
    assert idle_rows[0]['idle_days'] == 31

    reports_html = client.get('/reports?days=30').get_data(as_text=True)
    for text in ('报表与追溯', 'IDLE-P6', 'R-IDLE-P6', order2_no, '缺料汇总', '齐套报表'):
        assert text in reports_html
    trace_html = client.get(f'/reports/trace?lot_id={fg_lot["id"]}').get_data(as_text=True)
    for text in (out_no, po_no, ship_no, '委外入库', '销售出库'):
        assert text in trace_html
    assert client.get('/reports').status_code == 200
```

- [ ] **Step 2: 运行验收测试确认通过**

Run: `venv/bin/python -m pytest tests/test_phase6_acceptance.py -v`
Expected: 1 passed。

- [ ] **Step 3: 全套测试 + import 核验**

Run: `venv/bin/python -m pytest -q`
Expected: 全套 passed（基线 187 + 本阶段新增 15 = 202 passed）。

Run: `venv/bin/python -c "import app, models; print('ok')"`
Expected: 输出 `ok`。

- [ ] **Step 4: Commit**

```bash
git add tests/test_phase6_acceptance.py
# 若修复了实现文件，一并 git add；否则仅测试文件
git commit -m "test: phase 6 traceability and reports acceptance"
```

---

## 阶段 6 完成定义

- 任一批次（采购、委外成品、外协发料、调整/期初）可通过 `/reports/trace?lot_id=` 查看来源单据、关联发料/来源批次（含余量为 0 的历史批次）与全部库存流水及关联单据；采购→委外→发货链路可前后追溯。
- `/reports` 提供呆滞库存（天数/仓库过滤）、缺料汇总（按物料与 `get_shortages` 一致）、齐套报表（按订单与 `get_sales_order_view` 一致）；`/stock` 批次行可跳到追溯页。
- `/dashboard` 新增待审批采购单、待齐套订单、待发委外指标与缺料 TOP5。
- 全套 pytest（基线 187 + 新增）通过，`import app, models` 正常；无 schema 变更（`schema_version` 保持 5）。

## 计划自检

- **Spec coverage**：§7 阶段 6「单据级追溯：批次 → 委外单 → 发料批次/来源 PO」→ Task 1；「呆滞、缺料、齐套报表」→ Task 2/4；「任一批次可追到来源单据及流向」→ Task 1/4/5；「报表数字与流水一致」→ Task 2/5；§5 `/dashboard` 增加待审批 PO、待齐套订单、缺料 TOP、待发委外 → Task 2/3；§3.6 追溯粒度与 `outsourcing_receipt.lot_id`/`stock_move(委外发料)` 关系 → Task 1；§3.7 发货/对账（Shipment/Statement）数据复用 → Task 1/2；§3.8 角色（登录即可）→ Task 4；§3.9 审计不新增写操作 → 纯读。未纳入：阶段 6 未要求的报表 Excel 导出、交期预测、税额/单位换算、质检、加工费对账。
- **Step scan**：每个任务都给出准确文件、接口/字段、失败测试代码、RED/GREEN 命令与预期、提交命令；无占位“处理边界情况”。
- **Type consistency**：`trace_lot` 返回键 `lot/source/origin_lots/issued_lots/moves` 在 Task 4/5 模板与断言中一致；`source.doc_type/doc_id/doc_no/status/party_name/related_order_no` 命名前后一致；`get_stagnant_stock`/`get_shortage_report`/`get_kitting_report`/`get_operations_dashboard` 名称与字段在 Task 2/3/4/5 中一致。
- **Review Focus**：每条均已映射测试（历史零余量批次与来源单/流水 → Task 1 测试；数字一致性 → Task 2/5；坏输入/越界 ID → Task 1/2/4；呆滞/缺料/齐套口径 → Task 2/5；页面权限/导航/库存链接 → Task 4/5）。
- **Proportion**：计划以接口、测试断言和关键规则为主，未转写完整实现；无 schema 变更，工作量聚焦 2 个只读模型 + 1 个蓝图/4 个模板位点。
