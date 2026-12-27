# Phase 5: 发货与对账（Shipment & Statement）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在现有 Flask + SQLite 应用中实现发货单（按订单未发数量、指定/默认 FIFO 成品批次、发货扣减主仓库存、推进订单/行状态）与客户对账单（按客户 + 月份 + 订单行汇总已发货数量金额、冻结快照、管理员确认、Excel 导出）。

**Architecture:** 沿用同一应用与 `models/` 包：新增 `shipment` / `shipment_line` / `statement` / `statement_line` 表（schema v5）；新增 `models/shipments.py`（发货单创建/查询/发货出库/订单状态与成品需求核销）、`models/statements.py`（对账单生成/查询/确认）；路由 `routes/shipments.py`、`routes/statements.py` 仅做表单解析、权限与渲染/导出。所有库存变化只经 `models.inventory` 原语在单个 `transaction()` 内完成，发货后调用 `refresh_demand_reservations(conn)` 保持预留不超批次数量。模板沿用 `base.html` / Bootstrap 5 中文界面；所有 POST 表单含 CSRF token。

**Tech Stack:** Flask 3.1, SQLite (WAL, `BEGIN IMMEDIATE`), Jinja2, Bootstrap 5, openpyxl, pytest.

**Spec:** `docs/superpowers/specs/2026-12-25-order-production-integration-design.md`（§3.3 订单/预留、§3.7 发货与对账、§3.8 角色、§3.9 审计、§4、§5、§7 阶段 5、§9）

## Global Constraints

- 同一 Flask 应用 + 同一 SQLite 文件；跨表写操作必须在一个 `models.transaction()`（`BEGIN IMMEDIATE`）内完成，任何失败整体回滚。
- 库存变化只能经 `stock_move` 原语（`stock_out` / `stock_move_fifo` / `stock_in` 等）更新 `stock_lot.qty` 与主仓缓存 `part.stock_qty`；禁止直接改写 `stock_qty` 或 `stock_lot.qty`。
- v1 无质检、无单位换算、无加工费/税率；金额/数量用 `REAL`，拒绝 `bool`、`None`、空白、非数字、NaN/Inf；发货数量 `> 0`，不允许超发。
- 角色保持 `admin` / `approver` / `user`，不新增角色。发货与对账单生成/查看/导出为 `login_required`；对账单确认仅 `admin`（`@admin_required`）。
- 所有 POST 表单必须含 `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`；测试 `tests/test_security.py` 扫描全部模板。模板输出用 Jinja 自动转义，禁止 `|safe`。
- DDL 幂等：`CREATE TABLE/INDEX IF NOT EXISTS`；`schema_version` 追加版本 5；旧库启动 `init_db()` 自动升级且可重复执行。
- 单号：发货单 `SH-YYYYMMDD-NNN` 使用 `models.sequence.next_document_number(conn, 'shipment', 'SH')`；对账单 `ST-YYYYMM-NNN` 使用 `sequence` 表 key `statement:{YYYY-MM}` 在事务内递增。
- 对账口径：按订单行，`qty=本期已发货数量`，`unit_price=订单行单价（快照）`，`amount=qty×unit_price`；对账单生成后明细/金额不变，确认后锁定。
- 审计：发货单创建/发货、对账单生成/确认在事务内调用 `models.audit.log_audit(conn, user_id, entity_type, entity_id, action, detail)`。
- 全部代码、flash、错误提示、页面文案用中文；每个任务独立 commit；测试命令统一 `venv/bin/python -m pytest ...`。

## Review Focus

1. **超发与重复发货**：草稿/部分发货订单多次发货、同一订单行跨批次、指定批次不足、另一订单已预留同一成品批次；`shipped_qty` 不得超过 `qty`，重复 POST 发货已发货单被拒绝且库存/状态不变。测试：Task 1 `test_create_and_ship_shipment_*`、`test_ship_rejects_over_and_repeat_atomically`、Task 3 路由测试。
2. **预留/库存不变式**：发货只经 `stock_out`（`销售出库`）扣主仓批次；使用某订单可用量 = 批次数量 − 其他订单 active 预留，不抢其他订单预留；发货核销本订单成品层 `demand` 的 active 预留并累加 `fulfilled_qty`，随后 `refresh_demand_reservations(conn)` 保证每批次 active 预留 ≤ 批次数量。测试：Task 1 `test_ship_consumes_finished_demand_reservations`、`test_shipment_does_not_steal_other_order_reservation`。
3. **对账快照与期间边界**：仅统计该客户、该月份 `shipment.status='已发货'` 且 `ship_date` 属于 `YYYY-MM` 的发货行；按订单行聚合数量 × 订单行单价；生成后改订单/再发货不影响既有 statement_line；无数据报错；已确认后禁止重复生成同客户同期间、禁止重复确认/修改。测试：Task 2 `test_generate_statement_snapshots_period_lines`、`test_statement_snapshot_frozen_after_order_change`、`test_confirm_statement_admin_lock`。
4. **坏输入与原子性**：非法/空/NaN/Inf/负数/超 64 位 ID、空行、批次不属于产品、库存不足、格式错误月份、重复确认都必须中文 `ValueError`/flash，不得留下半写数据或 500。测试：Task 1/2 校验测试 + Task 3/4 路由测试。
5. **订单生命周期与模板契约**：已确认订单只要存在未取消委外单或任意发货单即不可改单/取消（避免删除被 FK 引用订单行）；草稿不受限；订单详情显示关联发货单；新模板所有 POST 表单有 CSRF、无 `|safe`、列表/详情无未定义变量。测试：Task 1 `test_order_update_cancel_blocked_by_shipment_or_outsourcing`、Task 3/4 路由 + `tests/test_security.py`。

---

### Task 1: Phase 5 schema v5 与发货模型（创建、查询、发货出库、订单推进）

**Files:**
- Modify: `models/schema.py`（文末新增 `init_phase5_schema`）
- Modify: `models/core.py`（导入并在 `init_db()` 调用）
- Modify: `models/__init__.py`（导出 `init_phase5_schema` 与 shipments）
- Create: `models/shipments.py`
- Modify: `models/orders.py`（已确认订单改单/取消受关联单据限制）
- Modify: `tests/test_phase1_item_type.py`、`tests/test_customers.py`、`tests/test_outsourcing_models.py`（版本模拟同步 v5）
- Test: `tests/test_shipments_models.py`

**Interfaces:**
- Consumes: `models.transaction`、`models.db.get_connection`、`models.sequence.next_document_number`、`models.audit.log_audit`、`models.inventory.get_or_create_main_warehouse`/`stock_out`/`get_lots`、`models.demand.refresh_demand_reservations`。
- Produces:
  - `models.schema.init_phase5_schema(conn) -> None`：按 spec §3.7 原样 DDL 建 `shipment`、`shipment_line`、`statement`、`statement_line`（列/默认值/FK：`shipment_line.shipment_id → shipment(id) ON DELETE CASCADE`、`statement_line.statement_id → statement(id) ON DELETE CASCADE`，其余 NO ACTION），并建索引 `idx_sh_sales_order ON shipment(sales_order_id)`、`idx_sh_customer ON shipment(customer_id)`、`idx_sh_status ON shipment(status)`、`idx_shl_shipment ON shipment_line(shipment_id)`、`idx_shl_order_line ON shipment_line(order_line_id)`、`idx_stmt_customer ON statement(customer_id)`、`idx_stmt_period ON statement(period)`、`idx_stmtl_statement ON statement_line(statement_id)`；`INSERT OR IGNORE INTO schema_version (version) VALUES (5)`；不 commit/close。
  - `models/shipments.SHIPMENT_STATUSES = ['待发货', '已发货']`
  - `models.shipments.create_shipment(sales_order_id, line_requests, notes='', created_by=None) -> tuple[int, str]`
    - `line_requests`: list of `{'order_line_id': <int|str>, 'qty': <number|str>, 'lot_id': <int|str|None>}`；`notes` 清理空白；`created_by` 允许 None 或 64 位整数（否则 `创建人ID无效`）。
    - 单事务；订单必须存在且状态 ∈ (`已确认`,`生产中`,`部分发货`)，否则 `销售订单不存在` / `当前状态 {status} 不可创建发货单`；请求列表非空且至少一行 qty>0，否则 `请填写发货数量`。
    - 逐行校验 1-based 行号：`order_line_id` 合法且属于该订单，否则 `第 n 行：订单行不存在`；`qty` 有限且 >0，否则 `第 n 行：发货数量必须大于0`；同订单行累计数量 + 当前 `shipped_qty` ≤ `qty + 1e-9`，否则 `第 n 行：发货数量超过未发数量`。
    - 批次解析：给定 `lot_id` 时须存在且属于该订单行产品、主仓、余量足够（按该订单可用量，见下）；未给时按主仓批次 `(received_at, id)` FIFO 自动拆分。定义订单可用批次量 = `stock_lot.qty − 其他订单 active 预留之和`（排除本订单 demand 的 active 预留，允许使用本订单已预留成品），不足抛 `第 n 行：成品库存不足`；指定批次不足抛 `第 n 行：批次库存不足`。一个订单行可拆成多条 `shipment_line`。
    - 单号 `next_document_number(conn, 'shipment', 'SH')`；插入 `shipment(status='待发货', customer_id=订单.customer_id, ship_date='')`、`shipment_line`；审计 `log_audit(conn, user, 'shipment', id, 'create', {'shipment_no': no, 'sales_order_id': order_id, 'line_count': len(lines)})`；返回 `(shipment_id, shipment_no)`。
  - `models.shipments.ship_shipment(shipment_id, user_id=None) -> dict`：仅 `待发货` 可发货，否则 `发货单不存在` / `当前状态 {status} 不可发货`；单事务。预校验订单状态仍 ∈ (`已确认`,`生产中`,`部分发货`) 否则 `当前状态 {order_status} 不可发货`；每条 `shipment_line` 的订单行属于该订单、`line.shipped_qty + 本单该行总量 ≤ line.qty + 1e-9` 否则 `发货数量超过未发数量`；每条批次仍存在、属于主仓且产品匹配，当前订单可用量（扣除其他订单预留；按本单批次聚合）足够，否则 `成品库存不足`。随后逐条 `stock_out(conn, lot_id=..., qty=..., move_type='销售出库', ref_type='shipment', ref_id=shipment_id, operator_id=user_id, notes=shipment_no)`；累加 `sales_order_line.shipped_qty`，行状态：`shipped_qty >= qty - 1e-9` → `已发货`，否则 `部分发货`；核销本订单该行的成品层 demand：从 `demand WHERE order_id=? AND order_line_id=? AND part_id=? ORDER BY level,id` 增加 `fulfilled_qty`（不超过 `qty - fulfilled_qty` 的剩余额度，按发货数量分配），并消耗对应 active 预留（优先同批次；足额行置 `consumed`，部分则减少 active 行 qty 并插入同 demand/lot 等量的 `consumed` 行）；若本单发货量大于成品 demand 剩余容量，只核销可用容量不报错。更新 `shipment.status='已发货'`、`ship_date = COALESCE(NULLIF(ship_date,''), today ISO)`。订单状态：若全部订单行 `shipped_qty >= qty - 1e-9` → `已完成`；否则 `部分发货`；更新 `updated_at`。调用 `refresh_demand_reservations(conn)`；写审计 `action='ship'` detail 含 `shipment_no`,`sales_order_id`,`order_status`,`qty`；返回 `{'status': '已发货', 'order_status': new_order_status}`。
  - `models.shipments.get_shipments(status=None, customer_id=None, sales_order_id=None, search='') -> list[dict]`：join customer/sales_order，字段含 `shipment.*, customer_name, order_no`，可按状态/客户/订单过滤，`search` LIKE 匹配 `shipment_no/order_no/customer.name`，`id DESC`；非法/越界过滤 id 返回 `[]`。
  - `models.shipments.get_shipment(shipment_id) -> dict | None`：join customer/order；越界/不存在 None。
  - `models.shipments.get_shipment_lines(shipment_id) -> list[dict]`：join `sales_order_line`/`part`/`stock_lot`，字段含 `id, shipment_id, order_line_id, qty, lot_id, lot_no, product_part_id, internal_pn, part_number, description, unit, order_line_qty, shipped_qty`，`ORDER BY shipment_line.id`。
  - `models.orders.update_sales_order`：状态 `已确认` 时，若存在 `outsourcing_order WHERE sales_order_id=? AND status != '已取消'` 或任意 `shipment WHERE sales_order_id=?`，抛 `ValueError('订单已关联委外单或发货单，不可修改，请取消后新建')`；草稿不变。`models.orders.cancel_sales_order`：状态 `已确认` 时若存在任意 `shipment WHERE sales_order_id=?`，抛 `ValueError('订单已生成发货单，不可取消')`；草稿不变。保持既有错误文案与测试。
  - `models/__init__.py`：`from .shipments import *`（在 `orders` 之后；`shipments.py` 不 top-level import `models`，本地导入 `.demand`/`.inventory` 等避免循环），schema 导出 `init_phase5_schema`。
  - `models/core.py`：`init_db()` 在 `init_phase4_schema(conn)` 后、`conn.commit()` 前调用 `init_phase5_schema(conn)`。

- [ ] **Step 1: 写失败测试** `tests/test_shipments_models.py`

```python
import pytest
import models
from models import transaction


def _setup(make_part, qty=10, price=12.5):
    fg = make_part('FG-SH', item_type='成品')
    leaf = make_part('R-SH')
    models.add_product_bom_line(fg, 'R-SH', qty=1)
    cid = models.create_customer('发货客户')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': qty, 'unit_price': price},
    ])
    return fg, leaf, cid, oid


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        return models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                               move_type='期初', lot_no=lot_no)


def _main_lot_qty(part_id):
    conn = models.get_connection()
    row = conn.execute('''
        SELECT COALESCE(SUM(sl.qty), 0) FROM stock_lot sl
        JOIN warehouse w ON w.id = sl.warehouse_id
        WHERE sl.part_id = ? AND w.code = 'WH-MAIN'
    ''', (part_id,)).fetchone()
    conn.close()
    return float(row[0])


def test_phase5_schema_tables_indexes_version_and_upgrade(app):
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {'shipment', 'shipment_line', 'statement', 'statement_line'} <= tables
    assert {'idx_sh_sales_order', 'idx_sh_customer', 'idx_sh_status',
            'idx_shl_shipment', 'idx_shl_order_line', 'idx_stmt_customer',
            'idx_stmt_period', 'idx_stmtl_statement'} <= indexes
    assert 5 in {r[0] for r in conn.execute('SELECT version FROM schema_version')}
    for table in ('statement_line', 'statement', 'shipment_line', 'shipment'):
        conn.execute(f'DROP TABLE {table}')
    conn.execute('DELETE FROM schema_version WHERE version = 5')
    conn.commit()
    conn.close()
    models.init_db()
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'shipment', 'shipment_line', 'statement', 'statement_line'} <= tables
    assert 5 in {r[0] for r in conn.execute('SELECT version FROM schema_version')}
    conn.close()
    models.init_db()


def test_create_and_ship_shipment_updates_stock_order_and_audit(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=10, price=12.5)
    models.confirm_sales_order(oid, user_id=1)
    lot1 = _stock(fg, 4, 'FG-L1')
    lot2 = _stock(fg, 6, 'FG-L2')
    line_id = models.get_sales_order_lines(oid)[0]['id']
    shipment_id, no = models.create_shipment(
        oid, [{'order_line_id': line_id, 'qty': 7}], notes='首批', created_by=2)
    assert no.startswith('SH-') and no.endswith('-001')
    sh = models.get_shipment(shipment_id)
    assert sh['status'] == '待发货' and sh['customer_name'] == '发货客户'
    sh_lines = models.get_shipment_lines(shipment_id)
    assert [(l['lot_id'], l['qty']) for l in sh_lines] == [(lot1, 4.0), (lot2, 3.0)]
    assert _main_lot_qty(fg) == 10.0
    result = models.ship_shipment(shipment_id, user_id=3)
    assert result == {'status': '已发货', 'order_status': '部分发货'}
    assert _main_lot_qty(fg) == 3.0
    assert models.get_material(fg)['stock_qty'] == pytest.approx(3.0)
    assert models.get_sales_order_lines(oid)[0]['shipped_qty'] == 7.0
    assert models.get_sales_order_lines(oid)[0]['status'] == '部分发货'
    assert models.get_sales_order(oid)['status'] == '部分发货'
    sh = models.get_shipment(shipment_id)
    assert sh['status'] == '已发货' and sh['ship_date']
    conn = models.get_connection()
    actions = {r[0] for r in conn.execute(
        "SELECT action FROM audit_log WHERE entity_type='shipment' AND entity_id=?",
        (shipment_id,))}
    moves = conn.execute(
        "SELECT COUNT(*) FROM stock_move WHERE ref_type='shipment' AND ref_id=? AND move_type='销售出库'",
        (shipment_id,)).fetchone()[0]
    conn.close()
    assert actions == {'create', 'ship'} and moves == 2
    # 再次发货被拒且库存不变
    with pytest.raises(ValueError, match='不可发货'):
        models.ship_shipment(shipment_id, user_id=3)
    assert _main_lot_qty(fg) == 3.0


def test_ship_full_marks_order_completed_and_ship_date_period(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=5)
    models.confirm_sales_order(oid, user_id=1)
    _stock(fg, 5, 'L1')
    line_id = models.get_sales_order_lines(oid)[0]['id']
    sid, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 5}])
    result = models.ship_shipment(sid, user_id=1)
    assert result['order_status'] == '已完成'
    assert models.get_sales_order(oid)['status'] == '已完成'
    assert models.get_sales_order_lines(oid)[0]['status'] == '已发货'
    assert models.get_shipment(sid)['ship_date']


def test_ship_rejects_over_and_repeat_atomically(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=5)
    models.confirm_sales_order(oid, user_id=1)
    lot1 = _stock(fg, 3, 'L1')
    _stock(fg, 3, 'L2')
    line_id = models.get_sales_order_lines(oid)[0]['id']
    with pytest.raises(ValueError, match='超过未发数量'):
        models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 6}])
    with pytest.raises(ValueError, match='请填写发货数量'):
        models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 0}])
    with pytest.raises(ValueError, match='批次库存不足'):
        models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 4, 'lot_id': lot1}])
    sid1, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 3, 'lot_id': lot1}])
    sid2, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 3}])
    models.ship_shipment(sid1, user_id=1)
    with pytest.raises(ValueError, match='超过未发数量'):
        models.ship_shipment(sid2, user_id=1)
    assert _main_lot_qty(fg) == 3.0
    assert models.get_sales_order_lines(oid)[0]['shipped_qty'] == 3.0
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM stock_move WHERE ref_id=? AND ref_type='shipment'", (sid2,)).fetchone()[0] == 0
    conn.close()
    assert models.get_shipment(sid2)['status'] == '待发货'


def test_ship_consumes_finished_demand_reservations(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=4)
    lot_id = _stock(fg, 4, 'L1')
    models.confirm_sales_order(oid, user_id=1)
    demand = next(d for d in models.get_order_demands(oid) if d['part_id'] == fg)
    assert demand['reserved_qty'] == pytest.approx(4.0)
    line_id = models.get_sales_order_lines(oid)[0]['id']
    sid, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 2}])
    models.ship_shipment(sid, user_id=1)
    d = next(d for d in models.get_order_demands(oid) if d['part_id'] == fg)
    assert d['fulfilled_qty'] == pytest.approx(2.0)
    assert d['reserved_qty'] == pytest.approx(2.0)
    conn = models.get_connection()
    consumed = conn.execute("SELECT COALESCE(SUM(qty),0) FROM reservation WHERE demand_id=? AND status='consumed'", (d['id'],)).fetchone()[0]
    active = conn.execute("SELECT COALESCE(SUM(qty),0) FROM reservation WHERE lot_id=? AND status='active'", (lot_id,)).fetchone()[0]
    conn.close()
    assert consumed == pytest.approx(2.0) and active == pytest.approx(2.0)


def test_shipment_does_not_steal_other_order_reservation(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=3)
    _stock(fg, 3, 'L1')
    models.confirm_sales_order(oid, user_id=1)  # 本订单预留 3
    oid2, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 3, 'unit_price': 5}])
    models.confirm_sales_order(oid2, user_id=1)  # 无库存预留，缺口
    # 新进 2 个，第二单自动预留 2
    with transaction() as conn:
        models.refresh_demand_reservations(conn)
    _stock(fg, 2, 'L2')
    with transaction() as conn:
        models.refresh_demand_reservations(conn)
    line1 = models.get_sales_order_lines(oid)[0]['id']
    # 第一单只能用自己预留的 3，不能用第二单预留的 2
    with pytest.raises(ValueError, match='成品库存不足'):
        models.create_shipment(oid, [{'order_line_id': line1, 'qty': 4}])
    # 发货第一单 2，第二单仍能保留自己的 2
    sid, _ = models.create_shipment(oid, [{'order_line_id': line1, 'qty': 2}])
    models.ship_shipment(sid, user_id=1)
    conn = models.get_connection()
    active_other = conn.execute('''
        SELECT COALESCE(SUM(r.qty),0) FROM reservation r
        JOIN demand d ON d.id = r.demand_id
        WHERE d.order_id=? AND r.status='active'
    ''', (oid2,)).fetchone()[0]
    conn.close()
    assert active_other >= 2.0 - 1e-9


def test_order_update_cancel_blocked_by_shipment_or_outsourcing(app, make_part, make_supplier):
    fg, leaf, cid, oid = _setup(make_part, qty=5)
    models.confirm_sales_order(oid, user_id=1)
    _stock(fg, 5, 'L1')
    line_id = models.get_sales_order_lines(oid)[0]['id']
    sid, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': 1}])
    with pytest.raises(ValueError, match='不可修改'):
        models.update_sales_order(oid, cid, [{'product_part_id': fg, 'qty': 2}], user_id=1)
    with pytest.raises(ValueError, match='不可取消'):
        models.cancel_sales_order(oid, user_id=1)
    # 草稿仍可改/取消
    draft_id, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 1}])
    models.update_sales_order(draft_id, cid, [{'product_part_id': fg, 'qty': 2}], user_id=1)
    models.cancel_sales_order(draft_id, user_id=1)
    # 无发货单但存在未取消委外单：不可改
    oid2, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 2}])
    models.confirm_sales_order(oid2, user_id=1)
    sup = make_supplier('加工厂S')
    models.create_outsourcing_order(sup, fg, 1, sales_order_id=oid2, created_by=1)
    with pytest.raises(ValueError, match='不可修改'):
        models.update_sales_order(oid2, cid, [{'product_part_id': fg, 'qty': 1}], user_id=1)
    assert models.get_sales_order(oid2)['status'] == '已确认'


def test_validation_and_out_of_range_ids(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=5)
    with pytest.raises(ValueError, match='不可创建发货单'):
        models.create_shipment(oid, [{'order_line_id': 1, 'qty': 1}])  # 草稿
    models.confirm_sales_order(oid, user_id=1)
    line_id = models.get_sales_order_lines(oid)[0]['id']
    for bad_qty in ('nan', 'inf', 'abc', 0, -1, True, None):
        with pytest.raises(ValueError, match='数量'):
            models.create_shipment(oid, [{'order_line_id': line_id, 'qty': bad_qty}])
    with pytest.raises(ValueError, match='订单行不存在'):
        models.create_shipment(oid, [{'order_line_id': 2 ** 63, 'qty': 1}])
    with pytest.raises(ValueError, match='销售订单不存在'):
        models.create_shipment(2 ** 63, [{'order_line_id': line_id, 'qty': 1}])
    assert models.get_shipment(2 ** 63) is None
    assert models.get_shipments(sales_order_id=2 ** 63) == []
```

- [ ] **Step 2: 跑测试确认失败**

Run: `venv/bin/python -m pytest tests/test_shipments_models.py -v`
Expected: FAIL（缺少 `init_phase5_schema`/`models.create_shipment` 等）

- [ ] **Step 3: 实现**
  - `models/schema.py` 追加 `init_phase5_schema`（严格按 spec §3.7 DDL，含 8 个索引与 version 5）。
  - `models/core.py` 导入并在 `init_db()` 调用；`models/__init__.py` 导出 `init_phase5_schema` 和 `shipments`。
  - 新建 `models/shipments.py`（定义 `__all__`；不顶层 import `models`；ID/number 解析 helper 拒绝 bool/None/空白/越界；所有写操作只在 `transaction()` 内）。内部 helper `_order_lot_availability(conn, order_id, part_id) -> list[tuple[int, float]]`（主仓 `qty > 0`，`available = sl.qty - 其他订单 active 预留`，排序 `received_at, id`）、`_consume_finished_demand(conn, order_id, order_line_id, product_part_id, qty, lot_qtys)`（按 demand 剩余容量分配 `fulfilled_qty`，优先消耗发货批次的 active 预留；部分消耗拆分 active/consumed 行）。
  - `models/orders.py` 加上 Review Focus 5 的关联单据限制（在上述两个函数事务内查询）。
  - 更新既有版本测试：`tests/test_phase1_item_type.py` 的 phase0 模拟删除 v5 表/版本 5，并断言最终 `{1,2,3,4,5}`；`tests/test_customers.py` 模拟 phase1 删除 phase5/phase4/phase2 表并删除 version 3/4/5，重建含 v5；`tests/test_outsourcing_models.py` 模拟 phase3 删除 phase5 表/version 5，断言重建后 5 存在；确保旧断言不弱化。

- [ ] **Step 4: 跑测试确认通过**

Run: `venv/bin/python -m pytest tests/test_shipments_models.py tests/test_orders_models.py tests/test_order_lifecycle.py tests/test_phase1_item_type.py tests/test_customers.py tests/test_outsourcing_models.py -q`
Expected: 全部 passed；再跑全量 `venv/bin/python -m pytest -q` 不回归（原 168 + 新测试）。

- [ ] **Step 5: Commit**

```bash
git add models/schema.py models/core.py models/__init__.py models/shipments.py models/orders.py tests/test_shipments_models.py tests/test_phase1_item_type.py tests/test_customers.py tests/test_outsourcing_models.py
git commit -m "feat: add shipment schema and shipping models"
```

---

### Task 2: 对账单模型（期间汇总、冻结快照、确认锁定）

**Files:**
- Create: `models/statements.py`
- Modify: `models/__init__.py`（`from .statements import *`）
- Test: `tests/test_statements_models.py`

**Interfaces:**
- Consumes: Task 1 的 `shipment`/`shipment_line` 与已发货 `ship_date`，`sales_order_line` 单价/订单号，`models.transaction`、`models.audit.log_audit`、`sequence` 表。
- Produces（`models/statements.py`，定义 `__all__`，不顶层 import `models`）:
  - `STATEMENT_STATUSES = ['待确认', '已确认']`
  - `generate_statement(customer_id, period, notes='', user_id=None) -> tuple[int, str]`：单事务。校验 customer 存在（不存在/非法/越界 → `客户不存在`）；`period` 去空白且必须匹配 `^\d{4}-(0[1-9]|1[0-2])$`，否则 `月份格式必须为 YYYY-MM`；user_id None 或 64 位整数否则 `用户ID无效`。若同客户同期间已有 `statement.status='已确认'` → `该客户该月份对账单已确认，不能重复生成`。查询明细：`shipment s JOIN shipment_line sl ON sl.shipment_id=s.id JOIN sales_order_line sol ON sol.id=sl.order_line_id JOIN sales_order so ON so.id=s.sales_order_id`，条件 `s.status='已发货' AND s.customer_id=? AND substr(s.ship_date,1,7)=?`，`GROUP BY sl.order_line_id, sol.order_no, sol.product_part_id, sol.unit_price`，`qty=SUM(sl.qty)`, `amount=qty×unit_price`；`ORDER BY sl.order_line_id`。无行 → `该客户该月份没有已发货记录`。单号 `ST-{YYYYMM}-{NNN}`：事务内以 `name=f'statement:{period}'` 读取/插入/递增 `sequence` 表（1 起始，3 位补零）。插入 `statement`（qty/amount 合计，`status='待确认'`，notes 清理空白）、`statement_line`（快照 `order_no`, `product_part_id`, `qty`, `unit_price`, `amount`）；审计 `log_audit(conn, user, 'statement', id, 'generate', {'statement_no': no, 'customer_id':..., 'period':..., 'line_count':..., 'qty':..., 'amount':...})`；返回 `(statement_id, statement_no)`。
  - `get_statements(customer_id=None, period=None, status=None) -> list[dict]`：join customer；字段 `statement.*, customer_name, line_count, (line_count 子查询)`，过滤条件（非法/越界 customer_id → `[]`），`ORDER BY statement.id DESC`。
  - `get_statement(statement_id) -> dict | None`：join customer，含 `line_count`；非法/越界 None。
  - `get_statement_lines(statement_id) -> list[dict]`：join part 取 `internal_pn, part_number, description, unit`，字段 `id, statement_id, order_line_id, order_no, product_part_id, qty, unit_price, amount, internal_pn, part_number, description, unit`，`ORDER BY statement_line.id`。
  - `confirm_statement(statement_id, user_id=None) -> dict`：单事务；user_id 校验同 generate；单不存在 → `对账单不存在`；状态不是 `待确认` → `当前状态 {status} 不可确认`；`UPDATE statement SET status='已确认', confirmed_at=?`（`datetime.now().isoformat()`）；审计 `action='confirm'` detail `{'statement_no':..., 'customer_id':..., 'period':..., 'amount':...}`；返回 `{'status': '已确认'}`。不重算/不改明细。
  - `build_statement_workbook(statement_id) -> tuple[io.BytesIO, str]`（可放 `models/statements.py`）：自开连接取 statement + lines，不存在/越界抛 `ValueError('对账单不存在')`；用 openpyxl 新建 Workbook（sheet `对账单`），第 1 行标题「对账单 {statement_no}」，第 2 行客户/期间/状态，第 4 行表头 `['订单号', '订单行', '产品', '数量', '单价', '金额']`，逐行写 `order_no, order_line_id, f'{part_number} {description}'.strip(), qty, unit_price, amount`，末尾写 `['小计', '', '', statement.qty, '', statement.amount]`；保存到 `BytesIO` seek(0)，文件名为 `{statement_no}.xlsx`；返回 `(buffer, filename)`。表头加粗（可复用 openpyxl Font，不要求样式复杂）。

- [ ] **Step 1: 写失败测试** `tests/test_statements_models.py`

```python
import io
import pytest
from openpyxl import load_workbook
import models
from models import transaction


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        return models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                               move_type='期初', lot_no=lot_no)


def _ship(make_part, qty, price, ship_date='2026-12-15'):
    fg = make_part(f'FG-ST-{qty}', item_type='成品')
    matches = models.get_customers(search='对账客户')
    cid = matches[0]['id'] if matches else models.create_customer('对账客户')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': qty, 'unit_price': price}])
    models.confirm_sales_order(oid, user_id=1)
    _stock(fg, qty, f'L-{fg}')
    line_id = models.get_sales_order_lines(oid)[0]['id']
    sid, _ = models.create_shipment(oid, [{'order_line_id': line_id, 'qty': qty}])
    models.ship_shipment(sid, user_id=1)
    if ship_date:
        conn = models.get_connection()
        conn.execute('UPDATE shipment SET ship_date=? WHERE id=?', (ship_date, sid))
        conn.commit()
        conn.close()
    return cid, oid, sid, line_id


def test_generate_statement_snapshots_period_lines(app, make_part):
    cid, oid, sid, line1 = _ship(make_part, 2, 10.5, '2026-12-15')
    fg2 = make_part('FG-ST2', item_type='成品')
    models.add_product_bom_line(fg2, 'R-ST2', qty=1)
    # 第二行同一订单，发 3
    oid2, _ = models.create_sales_order(cid, [{'product_part_id': fg2, 'qty': 3, 'unit_price': 4}], )
    models.confirm_sales_order(oid2, user_id=1)
    _stock(fg2, 3, 'L-ST2')
    line2 = models.get_sales_order_lines(oid2)[0]['id']
    s2, _ = models.create_shipment(oid2, [{'order_line_id': line2, 'qty': 3}])
    models.ship_shipment(s2, user_id=1)
    conn = models.get_connection()
    conn.execute("UPDATE shipment SET ship_date='2026-12-20' WHERE id=?", (s2,))
    conn.commit()
    conn.close()
    # 其他月份/其他客户不应计入
    cid2 = models.create_customer('对账客户B')
    fg3 = make_part('FG-ST3', item_type='成品')
    oid3, _ = models.create_sales_order(cid2, [{'product_part_id': fg3, 'qty': 1, 'unit_price': 99}])
    models.confirm_sales_order(oid3, user_id=1)
    _stock(fg3, 1, 'L-ST3')
    l3 = models.get_sales_order_lines(oid3)[0]['id']
    s3, _ = models.create_shipment(oid3, [{'order_line_id': l3, 'qty': 1}])
    models.ship_shipment(s3, user_id=1)
    conn = models.get_connection()
    conn.execute("UPDATE shipment SET ship_date='2026-11-30' WHERE id=?", (s3,))
    conn.commit()
    conn.close()

    stmt_id, no = models.generate_statement(cid, '2026-12', notes='月结', user_id=2)
    assert no.startswith('ST-202612-') and no.endswith('-001')
    stmt = models.get_statement(stmt_id)
    assert stmt['status'] == '待确认' and stmt['customer_name'] == '对账客户'
    assert stmt['period'] == '2026-12'
    assert stmt['qty'] == pytest.approx(5.0)
    assert stmt['amount'] == pytest.approx(2 * 10.5 + 3 * 4.0)
    lines = models.get_statement_lines(stmt_id)
    assert len(lines) == 2
    assert lines[0]['order_line_id'] == line1 and lines[0]['qty'] == 2.0
    assert lines[0]['unit_price'] == 10.5 and lines[0]['amount'] == 21.0
    assert lines[0]['part_number'].startswith('FG-ST')
    _, no2 = models.generate_statement(cid, '2026-11', user_id=2)
    assert no2 == 'ST-202611-001'
    with pytest.raises(ValueError, match='没有已发货记录'):
        models.generate_statement(cid, '2026-10', user_id=2)
    with pytest.raises(ValueError, match='月份格式'):
        models.generate_statement(cid, '2026-13')
    with pytest.raises(ValueError, match='客户不存在'):
        models.generate_statement(9999, '2026-12')
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='statement' AND action='generate'").fetchone()[0] == 2
    conn.close()


def test_statement_snapshot_frozen_after_order_change(app, make_part):
    cid, oid, sid, line_id = _ship(make_part, 5, 10, '2026-12-20')
    stmt_id, _ = models.generate_statement(cid, '2026-12', user_id=1)
    # 改订单行单价/金额后，已生成对账快照保持不变
    conn = models.get_connection()
    conn.execute("UPDATE sales_order_line SET unit_price = 999, amount = 999 WHERE id = ?", (line_id,))
    conn.commit()
    conn.close()
    after = models.get_statement_lines(stmt_id)
    assert [(l['qty'], l['unit_price'], l['amount']) for l in after] == [(5.0, 10.0, 50.0)]
    assert models.get_statement(stmt_id)['amount'] == pytest.approx(50.0)
    # 同期间再次生成是新快照（未确认前允许），金额仍按新单价? 现规格：当前订单行单价快照，仅验证旧单不变
    assert models.get_statement(stmt_id)['amount'] == pytest.approx(50.0)


def test_confirm_statement_admin_lock_and_workbook(app, make_part):
    cid, oid, sid, line_id = _ship(make_part, 2, 12.5, '2026-12-05')
    stmt_id, no = models.generate_statement(cid, '2026-12', user_id=1)
    with pytest.raises(ValueError, match='用户ID无效'):
        models.confirm_statement(stmt_id, user_id=2 ** 63)
    result = models.confirm_statement(stmt_id, user_id=1)
    assert result == {'status': '已确认'}
    stmt = models.get_statement(stmt_id)
    assert stmt['status'] == '已确认' and stmt['confirmed_at']
    with pytest.raises(ValueError, match='不可确认'):
        models.confirm_statement(stmt_id, user_id=1)
    with pytest.raises(ValueError, match='已确认'):
        models.generate_statement(cid, '2026-12', user_id=1)
    with pytest.raises(ValueError, match='对账单不存在'):
        models.confirm_statement(2 ** 63, user_id=1)
    assert models.get_statement(2 ** 63) is None
    assert models.get_statements(customer_id=2 ** 63) == []
    buffer, filename = models.build_statement_workbook(stmt_id)
    assert filename == f'{no}.xlsx'
    wb = load_workbook(buffer)
    ws = wb['对账单']
    values = [[c.value for c in row] for row in ws.iter_rows()]
    flat = ' '.join(str(v) for row in values for v in row if v is not None)
    assert no in flat and '订单号' in flat and '小计' in flat and '25' in flat
    with pytest.raises(ValueError, match='对账单不存在'):
        models.build_statement_workbook(2 ** 63)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `venv/bin/python -m pytest tests/test_statements_models.py -v`
Expected: FAIL（`models.generate_statement` 等不存在）

- [ ] **Step 3: 实现** 新建 `models/statements.py`、按 Interfaces 实现并导出；确保生成/确认全程单 `transaction()`，查询函数自开连接并在 `finally` 关闭，所有 ID 在绑定 SQLite 前做 64 位范围校验；Excel 中产品名使用 `part_number` + `description`。

- [ ] **Step 4: 跑测试确认通过**

Run: `venv/bin/python -m pytest tests/test_statements_models.py tests/test_shipments_models.py -q`
Expected: 全部 passed；再跑全量 `venv/bin/python -m pytest -q` 不回归。

- [ ] **Step 5: Commit**

```bash
git add models/statements.py models/__init__.py tests/test_statements_models.py
git commit -m "feat: statement generation, confirmation and workbook models"
```

---

### Task 3: 发货路由、模板、订单详情与导航

**Files:**
- Create: `routes/shipments.py`
- Modify: `app.py`（注册 `shipments_bp`，建议在 `outsourcing_bp` 后）
- Create: `templates/shipment_list.html`, `templates/shipment_form.html`, `templates/shipment_detail.html`
- Modify: `templates/base.html`（导航）
- Modify: `routes/orders.py`、`templates/order_detail.html`（显示关联发货单与新建发货入口）
- Test: `tests/test_shipment_routes.py`

**Interfaces:**
- Consumes: Task 1 `models` 发货函数；`models.get_sales_order_view`/`get_sales_order`/`get_sales_order_lines`/`get_customers`；`models.get_lots`/`get_warehouses`；`routes.auth.login_required`。
- Produces:
  - `routes/shipments.py`: `shipments_bp = Blueprint('shipments', __name__)`，全部 `@login_required`。
    - `GET /shipments` → `shipments.list_shipments`：参数 `status`, `customer_id`, `sales_order_id`, `search`；非法/越界过滤 id 变 None；渲染 `shipment_list.html`，传 `shipments, customers, orders=models.get_sales_orders(), statuses=models.SHIPMENT_STATUSES, current_status, customer_id, sales_order_id, search`。
    - `GET/POST /shipments/new` → `shipments.new_shipment`：GET 读 `order_id`（安全 int，否则 None）；若给合法订单则查 `models.get_sales_order_view(order_id)`（仅当 status ∈ `已确认/生产中/部分发货` 时传 `selected_order` 否则 None），并为其每行预取主仓有库存批次 `models.get_lots(part_id=line['product_part_id'], warehouse_id=main_wh.id)`（传 dict `lot_options[line_id]`）；传 `orders`（仅可发货状态订单，含 view? 用 `get_sales_orders` 过滤状态）、`selected_order`、`lot_options`、`order_id`、`main_warehouse`。POST：`sales_order_id` + 遍历该订单行读取 `line_qty_{line_id}`（仅非空白）、`line_lot_{line_id}`（仅非空）构造 `line_requests`，调 `models.create_shipment(... notes, created_by=session.get('user_id'))`；`ValueError` → `flash(str(exc),'error')` 重定向当前 new（保留 order_id redirect 参数 `url_for('shipments.new_shipment', order_id=...)`）；成功 → flash `发货单 {shipment_no} 已创建，请确认发货`，重定向 `shipments.shipment_detail`。
    - `GET/POST /shipments/<int:shipment_id>` → `shipments.shipment_detail`：`get_shipment` 不存在（含越界）→ `abort(404)`；GET 取 `lines=models.get_shipment_lines`；渲染 `shipment_detail.html` 传 `shipment, lines`；POST 调 `models.ship_shipment(shipment_id, user_id=session.get('user_id'))`，成功 flash `发货成功，订单状态: {result['order_status']}`，`ValueError` flash 错误；重定向 detail。
  - `routes/orders.py order_detail` 传 `shipments=models.get_shipments(sales_order_id=order['id'])`；`templates/order_detail.html` 新增「发货单」卡片列出单号（链接 shipment detail）、状态、发货日期、数量汇总（可调用 `shipment` 字段/模板简单显示 id、shipment_no、status、ship_date）、待发货/已发货徽标；当 `order.status in ('已确认','生产中','部分发货')` 显示「新建发货单」链接 `url_for('shipments.new_shipment', order_id=order.id)`；POST 无。
  - `templates/base.html`：在「销售与计划」dropdown 追加 `<li><a class="dropdown-item" href="{{ url_for('shipments.list_shipments') }}">发货单</a></li>`（对账单链接在 Task 4 添加）。
  - 模板要求：`shipment_list.html` GET 筛选表单 + 列表（单号链接、订单号链接、客户、状态徽标、发货日期、创建时间、操作查看）空态「暂无发货单」；`shipment_form.html` 先 GET 选择订单（`order_id` select + 加载按钮，`url_for('shipments.new_shipment')`），无 `selected_order` 时提示请选择订单；有 `selected_order` 时显示订单行表（产品/订单数量/已发/未发/本次发货数量 input `name="line_qty_{{ line.id }}"` step="any" min="0"、批次 select `name="line_lot_{{ line.id }}"` 首项「自动先进先出」+ `lot_options[line.id]` 的 `lot_no（可用 qty）`），POST 表单 `action=url_for('shipments.new_shipment')`、hidden `sales_order_id`、`notes`、CSRF；`shipment_detail.html` 订单信息、状态、批次行表（产品/批次/数量）、待发货时 POST 到当前 URL 的发货确认表单（CSRF + 按钮「确认发货」`data-confirm`）、返回列表/订单链接；全部中文 Bootstrap 5、自动转义、无 `|safe`。
- [ ] **Step 1: 写失败测试** `tests/test_shipment_routes.py`：未登录访问 `/shipments`、`/shipments/new`、`/shipments/1` 重定向 `/login`；越界/不存在 `/shipments/2**63`、`/shipments/9999` GET/POST 404；POST `/shipments/new`（已登录 user）用表单 `sales_order_id`, `line_qty_{line_id}`, `line_lot_{line_id}` 成功创建重定向详情且 DB 状态待发货、指定批次被采用；空行/非法数量 flash 中文错误无 shipment；GET `/shipments/new?order_id=...` 200 且包含产品/批次选项；POST `/shipments/<id>` 发货后重定向详情、状态已发货、库存减少、订单部分发货，再 POST 重复 flash「不可发货」且库存不变；GET 详情页包含批次号/状态；订单详情页出现关联发货单链接与「新建发货单」；普通 `user` 可操作（非 admin 不 403）。所有模板 CSRF 扫描由 `tests/test_security.py` 覆盖。
- [ ] **Step 2: 跑测试确认失败**：`venv/bin/python -m pytest tests/test_shipment_routes.py -v` Expected: FAIL（404/模板缺失）。
- [ ] **Step 3: 实现** 按 Interfaces 编写路由和 3 个模板；注册蓝图；更新订单路由/模板/导航。
- [ ] **Step 4: 跑测试确认通过**：`venv/bin/python -m pytest tests/test_shipment_routes.py tests/test_security.py -q` Expected: 全部 passed；再跑全量不回归。
- [ ] **Step 5: Commit**

```bash
git add routes/shipments.py app.py templates/shipment_list.html templates/shipment_form.html templates/shipment_detail.html templates/base.html routes/orders.py templates/order_detail.html tests/test_shipment_routes.py
git commit -m "feat: shipment routes, templates and order detail integration"
```

---

### Task 4: 对账路由、模板、确认权限与 Excel 导出

**Files:**
- Create: `routes/statements.py`
- Modify: `app.py`（注册 `statements_bp`）
- Create: `templates/statement_list.html`, `templates/statement_generate.html`, `templates/statement_detail.html`
- Modify: `templates/base.html`（在「销售与计划」dropdown 加「对账单」）
- Test: `tests/test_statement_routes.py`

**Interfaces:**
- Consumes: Task 2 模型；`routes.auth.login_required`, `admin_required`；`models.get_customers`；Flask `send_file`。
- Produces:
  - `routes/statements.py`: `statements_bp = Blueprint('statements', __name__)`.
    - `GET /statements` → `statements.list_statements` `@login_required`: 参数 `customer_id`（安全 int）、`period`、`status`；渲染 `statement_list.html` 传 `statements, customers, customer_id, period, status, statuses=models.STATEMENT_STATUSES`。
    - `GET/POST /statements/generate` → `statements.generate_statement_route` `@login_required`: GET 传 `customers=models.get_customers(active_only=False)`、默认 `period=date.today().strftime('%Y-%m')`；POST 读 `customer_id, period, notes` 调 `models.generate_statement(..., user_id=session.get('user_id'))`；ValueError flash + redirect generate；成功 flash `对账单 {statement_no} 已生成` redirect `statements.statement_detail`。
    - `GET /statements/<int:statement_id>` → `statements.statement_detail` `@login_required`: `get_statement`/`get_statement_lines` 不存在/越界 404；传 `statement, lines`；渲染 `statement_detail.html`。
    - `POST /statements/<int:statement_id>/confirm` → `statements.confirm_statement_route` `@admin_required`: `get_statement` 不存在 404；调 `models.confirm_statement(statement_id, user_id=session.get('user_id'))`；ValueError flash；成功 flash `对账单已确认并锁定`；重定向 detail。
    - `GET /statements/<int:statement_id>/export` → `statements.export_statement` `@login_required`: 调 `models.build_statement_workbook(statement_id)`；`ValueError`（不存在/越界）→ abort(404)；返回 `send_file(buffer, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', as_attachment=True, download_name=filename)`。
  - `templates/base.html` 在 Task 3 的「发货单」后加 `<li><a class="dropdown-item" href="{{ url_for('statements.list_statements') }}">对账单</a></li>`。
  - 模板：`statement_list.html` GET 筛选（客户/期间/状态）+ 列表（单号、客户、期间、数量、金额、状态、生成时间、查看）；空态「暂无对账单」；`statement_generate.html` POST 表单（客户 select required、月份 input type=month 或 text placeholder YYYY-MM、备注、CSRF、提交生成）、返回列表；`statement_detail.html` 头部单号/客户/期间/状态徽标/数量/金额/备注/确认时间、明细表（订单号、订单行、产品内部料号/料号/描述、数量、单价、金额）、小计、导出 Excel 链接 `/statements/<id>/export`、`admin` 且状态待确认时显示 POST 确认表单（CSRF，data-confirm）否则不显示；返回列表。所有中文、自动转义、无 `|safe`。
- [ ] **Step 1: 写失败测试** `tests/test_statement_routes.py`：未登录 `/statements`、`/statements/generate`、`/statements/1`、`/statements/1/export` 重定向登录；普通 `user` POST `/statements/<id>/confirm` 返回 403 且状态仍待确认；admin 确认成功状态已确认；重复确认 flash 错误；越界/不存在 ID 404（含 2**63）；`POST /statements/generate` 合法（准备已发货数据）成功重定向详情，页面显示单号/客户/明细/金额；非法月份 flash 错误无 statement；`GET /statements/<id>/export` 返回 200、xlsx mimetype/attachment，用 `openpyxl.load_workbook(io.BytesIO(resp.data))` 可打开并含标题/订单号/小计金额；列表筛选。确保 `tests/test_security.py` 全模板扫描通过。
- [ ] **Step 2: 跑测试确认失败**：`venv/bin/python -m pytest tests/test_statement_routes.py -v`
- [ ] **Step 3: 实现** 按 Interfaces 编写路由、3 模板、注册蓝图、导航。
- [ ] **Step 4: 跑测试确认通过**：`venv/bin/python -m pytest tests/test_statement_routes.py tests/test_security.py -q`；再全量不回归。
- [ ] **Step 5: Commit**

```bash
git add routes/statements.py app.py templates/statement_list.html templates/statement_generate.html templates/statement_detail.html templates/base.html tests/test_statement_routes.py
git commit -m "feat: statement routes, templates, admin confirmation and Excel export"
```

---

### Task 5: 阶段 5 端到端验收与全量验证

**Files:**
- Create: `tests/test_phase5_acceptance.py`
- 不预期修改生产代码；若验收暴露真实缺陷则最小修复并在报告记录。

**Interfaces:**
- Consumes: 全部 Task 1–4 模型与路由；`tests/conftest.py` fixtures `app`, `client`, `make_part`, `make_supplier`, `make_user`, `login`。
- Produces: 端到端回归测试；全套 pytest 绿色；`import app, models` 成功。

- [ ] **Step 1: 写验收测试** `tests/test_phase5_acceptance.py`

```python
import io
import pytest
from openpyxl import load_workbook
import models
from models import transaction


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        return models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                               move_type='期初', lot_no=lot_no)


def test_phase5_acceptance_shipment_and_statement(app, client, make_part, make_supplier, make_user, login):
    user_id = make_user('shipuser', 'pw123456', 'user')
    assert login('shipuser', 'pw123456').status_code == 302
    fg = make_part('FG-P5', item_type='成品')
    r = make_part('R-P5')
    models.add_product_bom_line(fg, 'R-P5', qty=1)
    cid = models.create_customer('发货验收客户')
    oid, order_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 8, 'unit_price': 25},
    ], customer_po_no='CP-P5')
    models.confirm_sales_order(oid, user_id=user_id)
    lot1 = _stock(fg, 3, 'LOT-P5-1')
    lot2 = _stock(fg, 5, 'LOT-P5-2')
    line_id = models.get_sales_order_lines(oid)[0]['id']

    # 新建页面（带 order_id）显示未发数量与批次
    page = client.get(f'/shipments/new?order_id={oid}')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'FG-P5' in html and 'LOT-P5-1' in html and 'LOT-P5-2' in html

    # 第一批：发 3（自动 FIFO -> LOT-P5-1）
    resp = client.post('/shipments/new', data={
        'sales_order_id': str(oid), 'notes': '首批',
        f'line_qty_{line_id}': '3', f'line_lot_{line_id}': '',
        'csrf_token': '',
    })
    assert resp.status_code == 302
    sid1 = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    sh1 = models.get_shipment(sid1)
    assert sh1['status'] == '待发货' and sh1['shipment_no'].startswith('SH-')
    resp = client.post(f'/shipments/{sid1}', data={'csrf_token': ''})
    assert resp.status_code == 302
    assert models.get_shipment(sid1)['status'] == '已发货'
    assert models.get_sales_order(oid)['status'] == '部分发货'
    assert models.get_sales_order_lines(oid)[0]['shipped_qty'] == 3.0
    assert sum(l['qty'] for l in models.get_lots(part_id=fg)) == 5.0

    # 第二批：发剩余 5，指定 lot2
    resp = client.post('/shipments/new', data={
        'sales_order_id': str(oid), 'notes': '尾批',
        f'line_qty_{line_id}': '5', f'line_lot_{line_id}': str(lot2),
        'csrf_token': '',
    })
    assert resp.status_code == 302
    sid2 = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    resp = client.post(f'/shipments/{sid2}', data={'csrf_token': ''})
    assert resp.status_code == 302
    assert models.get_shipment(sid2)['status'] == '已发货'
    assert models.get_sales_order(oid)['status'] == '已完成'
    assert models.get_sales_order_lines(oid)[0]['status'] == '已发货'
    assert models.get_sales_order_lines(oid)[0]['shipped_qty'] == 8.0
    assert models.get_material(fg)['stock_qty'] == 0.0
    # 不允许超发
    resp = client.post('/shipments/new', data={
        'sales_order_id': str(oid), f'line_qty_{line_id}': '1',
        f'line_lot_{line_id}': '', 'csrf_token': '',
    }, follow_redirects=True)
    assert '不可创建发货单' in resp.get_data(as_text=True)
    assert len(models.get_shipments(sales_order_id=oid)) == 2

    # 订单详情显示发货单
    detail = client.get(f'/orders/{oid}').get_data(as_text=True)
    assert models.get_shipment(sid1)['shipment_no'] in detail
    assert models.get_shipment(sid2)['shipment_no'] in detail

    # 对账：2026-12 仅包含这两单发货（ship_date 今日 2026-12-26 或系统日期，取当前 ISO 月份）
    from datetime import date
    period = date.today().strftime('%Y-%m')
    gen = client.get('/statements/generate')
    assert gen.status_code == 200
    resp = client.post('/statements/generate', data={
        'customer_id': str(cid), 'period': period, 'notes': '验收月结',
        'csrf_token': '',
    })
    assert resp.status_code == 302
    stmt_id = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    stmt = models.get_statement(stmt_id)
    assert stmt['status'] == '待确认' and stmt['customer_name'] == '发货验收客户'
    assert stmt['qty'] == pytest.approx(8.0)
    assert stmt['amount'] == pytest.approx(200.0)
    lines = models.get_statement_lines(stmt_id)
    assert len(lines) == 1 and lines[0]['order_no'] == order_no
    assert lines[0]['qty'] == 8.0 and lines[0]['unit_price'] == 25.0
    assert lines[0]['amount'] == pytest.approx(200.0)

    # 普通用户不能确认
    resp = client.post(f'/statements/{stmt_id}/confirm', data={'csrf_token': ''})
    assert resp.status_code == 403
    assert models.get_statement(stmt_id)['status'] == '待确认'
    # admin 登录可确认
    make_user('admin_p5', 'pw123456', 'admin')
    client.get('/logout')
    assert login('admin_p5', 'pw123456').status_code == 302
    resp = client.post(f'/statements/{stmt_id}/confirm', data={'csrf_token': ''})
    assert resp.status_code == 302
    assert models.get_statement(stmt_id)['status'] == '已确认'
    # 导出 Excel
    resp = client.get(f'/statements/{stmt_id}/export')
    assert resp.status_code == 200
    wb = load_workbook(io.BytesIO(resp.data))
    ws = wb['对账单']
    text = ' '.join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
    assert stmt['statement_no'] in text and order_no in text and '200' in text

    # 审计
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='shipment' AND action='ship'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='statement' AND action IN ('generate','confirm')").fetchone()[0] == 2
    conn.close()
```

> 注：测试中 `csrf_token: ''` 在测试 fixture `WTF_CSRF_ENABLED=False` 下无影响；`client.get('/logout')` 现有 GET 登出保持可用。若现有日期不是 2026-12 以 `date.today().strftime('%Y-%m')` 为准。

- [ ] **Step 2: 跑验收测试确认** `venv/bin/python -m pytest tests/test_phase5_acceptance.py -v` Expected: PASS（失败则定位真实缺陷并修复，不得削弱断言）。

- [ ] **Step 3: 全量验证**
  - Run: `venv/bin/python -m pytest -q` Expected: 全绿（原 168 + 新增）。
  - Run: `venv/bin/python -c "import app, models; print('ok')"` Expected: `ok`。
  - Run: `git status --short` Expected: 仅待提交验收文件。

- [ ] **Step 4: Commit**

```bash
git add tests/test_phase5_acceptance.py
git commit -m "test: phase 5 shipment and statement acceptance"
```

---

## 自检

- Spec 覆盖：§3.3 发货核销成品需求预留/累加 fulfilled_qty、订单改单取消限制（Task 1）；§3.7 发货单/行、对账单/行快照、Excel 导出（Task 1/2/4）；§3.8 角色权限（Task 3/4）；§3.9 审计（Task 1/2）；§5 路由（Task 3/4）；§7 阶段 5 验收（Task 5）。
- 类型/接口一致：`ship_shipment` 返回 `{'status','order_status'}` 路由按 `result['order_status']` flash；`generate_statement` 返回 `(id,no)` 两处路由解包；`build_statement_workbook` 返回 `(BytesIO, filename)` 导出路由直接使用；`models/__init__` 顺序 `shipments` 在 `orders` 后、`statements` 后置，无循环导入（shipments 使用 `.demand`/`.inventory`/`.db`/`.audit`/`.sequence`，statements 只用 `.db`/`.audit`/`.sequence`/`.inventory`? 实际 statements 只读 SQL + openpyxl，不 import orders）。
- Review Focus 每项均在 Task 测试明确断言。
- 未纳入：计划页 `outsourcing-draft` 按钮（阶段 4 已说明不在范围）；发货单取消/作废；对账单修改；加工厂对账/税率（非目标）；阶段 6 追溯报表。无 schema phase3（按既有版本序列 0/1/2/4/5）。

## Execution Handoff

计划完成并保存到 `docs/superpowers/plans/2026-12-25-phase5-shipment-statement.md`。请审阅计划，确认是否符合预期；确认后沿用 subagent-driven 或 native 执行方式由用户选择。
