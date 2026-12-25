# Phase 4: 委外加工（建单 / 发料 / 完工入库 / 损耗与取消）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在现有 Flask + SQLite 应用中实现委外加工：委外单建单时展开成品/半成品全部叶子物料，主仓按 FIFO 分批发料至加工厂外协仓，多次完工入库并生成主仓可用成品批次，按标准耗用扣减外协仓物料并记录在外余料/损耗，支持取消前置校验和页面操作。

**Architecture:** 沿用同一应用与 `models/` 包。新增 schema v4 三张表 `outsourcing_order` / `outsourcing_material` / `outsourcing_receipt`；新增 `models/outsourcing.py` 承担建单、发料、收货、取消与查询，所有写操作在单个 `models.transaction()` 内；复用 `models/inventory.py` 的 `stock_move_fifo` / `stock_in` / `stock_out` 及 `get_or_create_subcontract_warehouse`，复用 `models/products.py` 的 BOM 展开逻辑（提供同一连接版本避免事务内另开连接），库存变动后调用 `models/demand.py` 的 `refresh_demand_reservations(conn)` 维护订单预留。路由 `routes/outsourcing.py` 只做表单解析、登录校验与渲染；模板沿用 Bootstrap 5 中文风格。

**Tech Stack:** Flask 3.1 + SQLite（WAL / `BEGIN IMMEDIATE`）/ Jinja2 / Bootstrap 5 / pytest

**Spec:** `docs/superpowers/specs/2026-12-25-order-production-integration-design.md`（§3.6、§3.8、§3.9、§4、§5、§7 阶段 4、§9）

## Global Constraints

- 同一 Flask 应用 + SQLite；所有跨表写操作必须在单个 `models.transaction()`（`BEGIN IMMEDIATE`）内完成，任何异常整体回滚。
- 库存变化只能经 `stock_in` / `stock_out` / `stock_move_fifo` 同一事务内更新 `stock_lot.qty` 与主仓 `part.stock_qty` 缓存；禁止其他入口修改 `stock_qty`。外协仓（`type='subcontract'`，编码 `WH-SUB-{supplier_id}`）的库存不影响 `part.stock_qty`。
- 委外单每张只对应一个加工厂；全部叶子物料向同一加工厂发料，不做分阶委外；可部分发料；发齐后状态 `已发料`；只有 `已发料`/`部分完工` 可收货；可多次收货，收满后 `已完工`。
- `unit_qty` = 单套标准用量（BOM 累计用量含损耗率 `(1 + loss_rate)`）；`required_qty = unit_qty × 委外数量`；`loss_qty = issued_qty − unit_qty × 累计收货数量`（在外余料/损耗，最小值 0）。
- 外协仓物料不参与订单需求预留；每次发料/收货/取消及库存变动后，调用 `refresh_demand_reservations(conn)` 保持主仓预留不超批次余量。
- v1 无质检（无 `qc_status`）、不做单位换算、不管理加工费；角色保持 `admin` / `approver` / `user`，本阶段 `/outsourcing` 路由全部 `@login_required`（不新增角色/权限枚举）。
- 新表使用 `CREATE TABLE IF NOT EXISTS`，新索引 `CREATE INDEX IF NOT EXISTS`，`schema_version` 追加版本 4；`init_db()` 在 `init_phase2_schema(conn)` 之后、`conn.commit()` 之前调用 `init_phase4_schema(conn)`，可重复执行。
- 数量/金额用有限浮点数；拒绝 `bool`、`None`、空白、`NaN`、`Inf`、非数字；所有 ID 参数须在 SQLite 有符号 64 位范围内，越界/非法不得抛出 `OverflowError` 或返回 500。
- 所有新增 POST 表单必须包含 `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`；模板自动转义，禁止 `|safe`；全部代码/提示/页面文案用中文。
- 测试命令统一 `venv/bin/python -m pytest ...`（worktree 根目录运行）；每个任务独立一次 commit。

## Review Focus

1. **多物料发料/收货原子性**：后一个物料库存不足或外协仓不足时，前面已处理的物料、批次、流水、状态、审计必须整体回滚；不得留下部分发料/部分完工入库。测试：Task 2 `test_issue_is_atomic_on_insufficient_stock`、Task 3 `test_receive_shortage_rolls_back_all_materials`。
2. **外协仓与订单预留隔离**：发料从主仓扣减可能消耗已被订单预留的批次，发料后必须刷新预留使 `active 预留 ≤ 批次余量`、缺口/齐套随之变化；外协仓库存不得被订单预留。测试：Task 2 `test_issue_refreshes_demand_reservations_and_external_not_reserved`。
3. **按批次耗用与损耗计算**：收货只耗用本委外单发到外协仓的物料批次（`source_type='outsourcing_issue'` 且 `source_id=out_id`），按 `unit_qty × 本次收货数量` FIFO 扣减；成品入主仓并带 `source_type='outsourcing'`、`source_id=out_id`；`loss_qty` 随累计收货递减、完工归零。测试：Task 3 `test_receive_partial_and_final_consumes_external_and_tracks_loss`。
4. **取消与外协仓余料**：外协仓仍有本单物料时取消必须拒绝（中文提示），清理后允许取消；`部分完工`/`已完工`/`已取消` 不可取消；直接取消 `待发料` 且无外协余料成功。测试：Task 1 基础取消、Task 3 `test_cancel_blocked_by_external_stock_until_cleared`。
5. **非法输入与页面健壮性**：缺失/非法/超 64 位 ID、空 BOM、环 BOM、坏数量（NaN/Inf/bool/负数/0/非数字）、坏销售订单、超收、错误状态都要中文报错且无副作用；路由不得 500；新建页按该产品最近委外供应商预选；模板给所有 POST 表单带 CSRF 并保持 Jinja 转义。测试：Task 1 校验测试、Task 4 路由与越界 ID 测试、`tests/test_security.py`。

---

### Task 1: schema v4 与委外建单/查询/取消模型

**Files:**
- Modify: `models/schema.py`（文末新增 `init_phase4_schema`）
- Modify: `models/core.py`（导入并调用 `init_phase4_schema`）
- Modify: `models/products.py`（抽取 `expand_product_bom_on_conn(conn, product_part_id, qty=1.0)`，公开并导出）
- Modify: `models/__init__.py`（导出 `init_phase4_schema`、`expand_product_bom_on_conn`、`from .outsourcing import *`）
- Modify: `tests/test_phase1_item_type.py`、`tests/test_customers.py`（旧库升级模拟与版本断言更新到 v4）
- Create: `models/outsourcing.py`
- Test: `tests/test_outsourcing_models.py`

**Interfaces:**
- `models.schema.init_phase4_schema(conn) -> None`：按 spec §3.6 逐字建表（`CREATE TABLE IF NOT EXISTS`）：
  - `outsourcing_order(id INTEGER PRIMARY KEY AUTOINCREMENT, out_no TEXT NOT NULL UNIQUE, supplier_id INTEGER NOT NULL, product_part_id INTEGER NOT NULL, qty REAL NOT NULL, sales_order_id INTEGER, status TEXT NOT NULL DEFAULT '待发料', due_date TEXT DEFAULT '', notes TEXT DEFAULT '', created_by INTEGER, issued_at TIMESTAMP, completed_at TIMESTAMP, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, FOREIGN KEY (supplier_id) REFERENCES supplier(id), FOREIGN KEY (product_part_id) REFERENCES part(id), FOREIGN KEY (sales_order_id) REFERENCES sales_order(id))`
  - `outsourcing_material(id INTEGER PRIMARY KEY AUTOINCREMENT, out_id INTEGER NOT NULL, part_id INTEGER NOT NULL, unit_qty REAL NOT NULL DEFAULT 0, required_qty REAL NOT NULL DEFAULT 0, issued_qty REAL NOT NULL DEFAULT 0, loss_qty REAL NOT NULL DEFAULT 0, FOREIGN KEY (out_id) REFERENCES outsourcing_order(id) ON DELETE CASCADE, FOREIGN KEY (part_id) REFERENCES part(id))`
  - `outsourcing_receipt(id INTEGER PRIMARY KEY AUTOINCREMENT, out_id INTEGER NOT NULL, qty REAL NOT NULL, lot_id INTEGER, received_by INTEGER, received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, notes TEXT DEFAULT '', FOREIGN KEY (out_id) REFERENCES outsourcing_order(id) ON DELETE CASCADE)`
  - 索引：`idx_os_supplier ON outsourcing_order(supplier_id)`、`idx_os_product ON outsourcing_order(product_part_id)`、`idx_os_sales_order ON outsourcing_order(sales_order_id)`、`idx_os_status ON outsourcing_order(status)`、`idx_om_out ON outsourcing_material(out_id)`、`idx_om_part ON outsourcing_material(part_id)`、`idx_or_out ON outsourcing_receipt(out_id)`；`INSERT OR IGNORE INTO schema_version (version) VALUES (4)`。不 commit/close。
- `models.products.expand_product_bom_on_conn(conn, product_part_id: int, qty: float = 1.0) -> list[dict]`：与现有 `expand_product_bom` 相同校验/递归/损耗/环/20 层规则，但只使用传入 `conn`（不连接/不 commit/不 close）；`expand_product_bom` 改为打开连接调用它并保证 close。导出两者。
- `models.outsourcing.OUTSOURCING_STATUSES = ['待发料', '已发料', '部分完工', '已完工', '已取消']`
- `create_outsourcing_order(supplier_id, product_part_id, qty, sales_order_id=None, due_date='', notes='', created_by=None) -> tuple[int, str]`：单事务内校验供应商存在（`供应商不存在`）、产品存在且 `item_type` 为成品/半成品（`产品不存在或不是成品/半成品`）、数量有限且大于 0（布尔/None/空白/非数字/NaN/Inf 均 `数量必须是大于 0 的数字`）、可选销售订单存在（`销售订单不存在`）；通过 `expand_product_bom_on_conn(conn, product_part_id, 1.0)` 得到叶子；无叶子抛 `产品尚未维护 BOM`；取号 `next_document_number(conn, 'outsourcing_order', 'OS')`；插入主表（status `待发料`）和 `outsourcing_material`（`unit_qty = leaf['qty']`，`required_qty = unit_qty * qty`，`issued_qty=0, loss_qty=0`）；写审计 `entity_type='outsourcing_order'`, `action='create'`, detail 含 `out_no/supplier_id/product_part_id/qty/material_count`；返回 `(out_id, out_no)`。任何失败整体回滚且不消耗单号。
- `get_outsourcing_orders(status=None, supplier_id=None, sales_order_id=None, search='') -> list[dict]`：join supplier/part/sales_order，字段含 `o.*, supplier_name, product_internal_pn, product_part_number, product_description, product_item_type, sales_order_no`；可按状态/供应商ID/销售订单ID过滤，`search` 对 `out_no/supplier.name/product.part_number/product.internal_pn/product.description/sales_order.order_no` 模糊匹配；按 `o.id DESC`。越界/非法过滤 ID 安全返回空列表。
- `get_outsourcing_order(out_id) -> dict | None`：同上字段并加 `received_qty`（`COALESCE(SUM(outsourcing_receipt.qty),0)`）；非法/越界 ID 或不存在返回 `None`。
- `get_outsourcing_materials(out_id) -> list[dict]`：join part，返回 `om.*, internal_pn, part_number, description, unit, item_type, remaining_qty`（`remaining_qty = max(required_qty - issued_qty, 0)`），按 `part_id, id`；非法/越界返回 `[]`。
- `get_default_outsourcing_supplier(product_part_id) -> int | None`：该产品最近一张委外单（按 id 倒序）的 `supplier_id`；无则 `None`；非法 ID 返回 `None`。
- `get_outsourcing_supplier_defaults() -> dict[int, int]`：每个产品最近一张委外单的 `{product_part_id: supplier_id}`。
- `cancel_outsourcing_order(out_id, user_id=None) -> None`：仅 `待发料`/`已发料` 可取消，否则 `当前状态 {status} 不可取消`；订单不存在 `委外订单不存在`；若 `WH-SUB-{supplier_id}` 中该单 `source_type='outsourcing_issue'`、`source_id=out_id` 的库存（`qty > 1e-9`）仍大于 0，抛 `外协仓仍有物料，请先退回主仓或核销后再取消`；否则置 `已取消`、更新 `updated_at`，写审计 `action='cancel'`, detail 含 `out_no/from_status`。单事务，不写库存。

- [ ] **Step 1: 写失败测试**

先更新既有版本模拟测试，防止新 schema 打破开箱基线：
- `tests/test_phase1_item_type.py::test_init_db_migrates_phase0_database_with_aicm_data`：在删除 Phase 2 表之前先删除 `outsourcing_receipt`、`outsourcing_material`、`outsourcing_order`；`DELETE FROM schema_version WHERE version IN (2, 3, 4)`；两次版本断言改为 `{1, 2, 3, 4}`。
- `tests/test_customers.py::test_phase2_schema_tables_version_and_idempotent_upgrade`：先删除三张 `outsourcing_*` 表，再删除 Phase 2 表；删除版本 `IN (3, 4)`；重新 `init_db()` 后断言 Phase 2 与三张委外表恢复且 `3 in versions`、`4 in versions`。

新增 `tests/test_outsourcing_models.py`：

```python
import pytest
import models


def _bom(make_part):
    fg = make_part('FG-OS', item_type='成品')
    sub = make_part('SUB-OS', item_type='半成品')
    r1 = make_part('R-OS1')
    r2 = make_part('R-OS2')
    models.add_product_bom_line(fg, 'SUB-OS', qty=1)
    models.add_product_bom_line(fg, 'R-OS2', qty=0.5)
    models.add_product_bom_line(sub, 'R-OS1', qty=2, loss_rate=0.1)  # 2.2 / 套
    return fg, sub, r1, r2


def test_outsourcing_schema_v4_tables_indexes_and_upgrade(app):
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {'outsourcing_order', 'outsourcing_material', 'outsourcing_receipt'} <= tables
    assert {'idx_os_supplier', 'idx_os_product', 'idx_os_sales_order', 'idx_os_status',
            'idx_om_out', 'idx_om_part', 'idx_or_out'} <= indexes
    order_cols = {r[1] for r in conn.execute('PRAGMA table_info(outsourcing_order)')}
    assert {'id', 'out_no', 'supplier_id', 'product_part_id', 'qty', 'sales_order_id',
            'status', 'due_date', 'notes', 'created_by', 'issued_at', 'completed_at',
            'created_at', 'updated_at'} <= order_cols
    material_cols = {r[1] for r in conn.execute('PRAGMA table_info(outsourcing_material)')}
    assert {'id', 'out_id', 'part_id', 'unit_qty', 'required_qty', 'issued_qty', 'loss_qty'} <= material_cols
    receipt_cols = {r[1] for r in conn.execute('PRAGMA table_info(outsourcing_receipt)')}
    assert {'id', 'out_id', 'qty', 'lot_id', 'received_by', 'received_at', 'notes'} <= receipt_cols
    assert 4 in {r[0] for r in conn.execute('SELECT version FROM schema_version')}
    # 模拟旧库升级：删除 Phase 4 表与 version 4 后重复 init_db
    for table in ('outsourcing_receipt', 'outsourcing_material', 'outsourcing_order'):
        conn.execute(f'DROP TABLE {table}')
    conn.execute('DELETE FROM schema_version WHERE version = 4')
    conn.commit()
    conn.close()
    models.init_db()
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'outsourcing_order', 'outsourcing_material', 'outsourcing_receipt'} <= tables
    assert 4 in {r[0] for r in conn.execute('SELECT version FROM schema_version')}
    conn.close()
    models.init_db()  # 幂等


def test_create_outsourcing_order_expands_bom_and_queries(app, make_part, make_supplier):
    fg, sub, r1, r2 = _bom(make_part)
    sid = make_supplier('加工厂A')
    out_id, out_no = models.create_outsourcing_order(
        sid, fg, 5, due_date='2027-01-10', notes='首批', created_by=2)
    assert out_no.startswith('OS-') and out_no.endswith('-001')
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '待发料' and order['supplier_name'] == '加工厂A'
    assert order['product_part_number'] == 'FG-OS' and order['qty'] == 5.0
    assert order['received_qty'] == 0.0
    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert set(mats) == {r1, r2}
    assert mats[r1]['unit_qty'] == pytest.approx(2.2)
    assert mats[r1]['required_qty'] == pytest.approx(11.0)
    assert mats[r1]['remaining_qty'] == pytest.approx(11.0)
    assert mats[r2]['unit_qty'] == pytest.approx(0.5)
    assert mats[r2]['required_qty'] == pytest.approx(2.5)
    listed = models.get_outsourcing_orders(search=out_no)
    assert len(listed) == 1 and listed[0]['id'] == out_id
    assert listed[0]['supplier_name'] == '加工厂A'
    assert models.get_outsourcing_orders(status='待发料', supplier_id=sid)[0]['id'] == out_id
    assert models.get_outsourcing_orders(status='已发料') == []
    assert models.get_default_outsourcing_supplier(fg) == sid
    assert models.get_outsourcing_supplier_defaults()[fg] == sid
    _, out_no2 = models.create_outsourcing_order(sid, fg, 1, created_by=2)
    assert out_no2.endswith('-002')
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='outsourcing_order' AND action='create'"
    ).fetchone()[0] == 2
    conn.close()


def test_create_outsourcing_validations_are_atomic(app, make_part, make_supplier):
    fg, sub, r1, r2 = _bom(make_part)
    sid = make_supplier('加工厂A')
    raw = make_part('RAW-X')
    nobom = make_part('FG-NOBOM', item_type='成品')
    with pytest.raises(ValueError, match='供应商不存在'):
        models.create_outsourcing_order(9999, fg, 1)
    with pytest.raises(ValueError, match='产品不存在或不是成品/半成品'):
        models.create_outsourcing_order(sid, raw, 1)
    for bad in (0, -1, 'abc', float('nan'), float('inf'), True, None, ''):
        with pytest.raises(ValueError, match='数量必须是大于 0 的数字'):
            models.create_outsourcing_order(sid, fg, bad)
    with pytest.raises(ValueError, match='产品尚未维护 BOM'):
        models.create_outsourcing_order(sid, nobom, 1)
    with pytest.raises(ValueError, match='销售订单不存在'):
        models.create_outsourcing_order(sid, fg, 1, sales_order_id=9999)
    with pytest.raises(ValueError, match='供应商不存在'):
        models.create_outsourcing_order(2 ** 63, fg, 1)
    with pytest.raises(ValueError, match='产品不存在或不是成品/半成品'):
        models.create_outsourcing_order(sid, 2 ** 63, 1)
    assert models.get_outsourcing_orders() == []
    # 环引用
    c_fg = make_part('FG-CYC', item_type='成品')
    c_sub = make_part('SUB-CYC', item_type='半成品')
    models.add_product_bom_line(c_fg, 'SUB-CYC', qty=1)
    conn = models.get_connection()
    conn.execute('INSERT INTO product_bom_line (product_part_id, child_part_id, qty) VALUES (?, ?, 1)',
                 (c_sub, c_fg))
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match='BOM 存在循环引用'):
        models.create_outsourcing_order(sid, c_fg, 1)
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM outsourcing_order').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM outsourcing_material').fetchone()[0] == 0
    conn.close()
    # 失败不消耗单号
    _, out_no = models.create_outsourcing_order(sid, fg, 1)
    assert out_no.endswith('-001')


def test_cancel_outsourcing_basic(app, make_part, make_supplier):
    fg, sub, r1, r2 = _bom(make_part)
    sid = make_supplier('加工厂A')
    out_id, out_no = models.create_outsourcing_order(sid, fg, 5)
    models.cancel_outsourcing_order(out_id, user_id=2)
    assert models.get_outsourcing_order(out_id)['status'] == '已取消'
    with pytest.raises(ValueError, match='不可取消'):
        models.cancel_outsourcing_order(out_id, user_id=2)
    # 已发料但外协仓无余料可直接取消
    out2, _ = models.create_outsourcing_order(sid, fg, 5)
    conn = models.get_connection()
    conn.execute("UPDATE outsourcing_order SET status='已发料' WHERE id=?", (out2,))
    conn.commit()
    conn.close()
    models.cancel_outsourcing_order(out2, user_id=2)
    assert models.get_outsourcing_order(out2)['status'] == '已取消'
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='outsourcing_order' AND action='cancel'"
    ).fetchone()[0] == 2
    conn.close()
```

- [ ] **Step 2: 运行确认失败**

Run: `venv/bin/python -m pytest tests/test_outsourcing_models.py -q`
Expected: FAIL（`init_phase4_schema`/`outsourcing` 模型缺失，schema v4 表不存在）。

- [ ] **Step 3: 实现**
  - `models/schema.py` 末尾新增 `init_phase4_schema(conn)`，逐列按 Interfaces/DDL，使用 `CREATE TABLE IF NOT EXISTS` 与 `CREATE INDEX IF NOT EXISTS`，最后 `INSERT OR IGNORE INTO schema_version (version) VALUES (4)`。
  - `models/core.py` 导入并在 `init_db()` 的 `init_phase2_schema(conn)` 后、`conn.commit()` 前调用 `init_phase4_schema(conn)`；`models/__init__.py` 导出。
  - `models/products.py` 抽出同一连接的递归展开函数 `expand_product_bom_on_conn(conn, product_part_id, qty=1.0)`（保持原错误文案/聚合/环/20 层逻辑），`expand_product_bom` 用 `get_connection()` 包一层并 close；导出新函数。
  - 新建 `models/outsourcing.py`：定义 `__all__`、数量/ID 解析 helper（拒 `bool`/`None`/空白/NaN/Inf/非数字；64 位 ID 范围，否则按各接口文案报错或返回空）；实现 Interfaces 中的常量、建单、查询、默认供应商和取消函数。`models/outsourcing.py` 不顶层 `import models`；从 `.db`、`.sequence`、`.audit`、`.inventory`、`.products` 导入；`cancel` 的外协仓余料查询按 `warehouse.code = f'WH-SUB-{supplier_id}'` + `stock_lot.source_type='outsourcing_issue'` + `source_id=out_id` + `qty > 1e-9`。

- [ ] **Step 4: 运行确认通过**

Run: `venv/bin/python -m pytest tests/test_outsourcing_models.py tests/test_phase1_item_type.py tests/test_customers.py -q`
Expected: 全 passed；再跑 `venv/bin/python -m pytest -q`，原有 155 个测试不回归（总数增加）。

- [ ] **Step 5: Commit**

```bash
git add models/schema.py models/core.py models/products.py models/__init__.py models/outsourcing.py tests/test_phase1_item_type.py tests/test_customers.py tests/test_outsourcing_models.py
git commit -m "feat: outsourcing schema and order creation models"
```

---

### Task 2: 委外发料模型（FIFO、外协仓批次、预留刷新）

**Files:**
- Modify: `models/outsourcing.py`
- Test: `tests/test_outsourcing_issue.py`

**Interfaces:**
- `models.outsourcing.issue_outsourcing_materials(out_id, issues=None, user_id=None) -> dict`：
  - 单事务；校验订单存在（`委外订单不存在`）、状态仅 `待发料` 可发料（否则 `当前状态 {status} 不可发料`）。
  - 读取该单 `outsourcing_material`（按 `id`）。`issues` 为 `{material_row_id: 数量}`；`issues is None` 表示所有尚有未发量的明细按剩余量发料。
  - 数值解析：`bool`/`None`/空白/非数字/NaN/Inf → `ValueError('发料数量格式错误')`；`<= 0` 忽略；未知/不属于本单的 `material_row_id` → `ValueError('发料明细不存在')`；超过剩余需求（`id` 按累计后超过 `required_qty - issued_qty + 1e-9`）→ `ValueError(f'物料 {part_number} 发料数量超过需求量')`；过滤后正数总量为空 → `ValueError('请填写发料数量')`。所有行先校验完再写库。
  - 对每个有发料量的物料，按 `material id` 顺序：
    1. `main_wh = get_or_create_main_warehouse(conn)`，`sub_wh = get_or_create_subcontract_warehouse(conn, supplier_id)`。
    2. 主仓 FIFO：`stock_move_fifo(conn, part_id=part_id, warehouse_id=main_wh, qty=amt, move_type='委外发料', ref_type='outsourcing_order', ref_id=out_id, operator_id=user_id, notes=out_no)`（库存不足由原语抛 `ValueError('库存不足')`，事务整体回滚）。
    3. 外协仓入库：`stock_in(conn, part_id=part_id, warehouse_id=sub_wh, qty=amt, move_type='委外发料', lot_no=f'{out_no}-{part_id}', supplier_id=supplier_id, source_type='outsourcing_issue', source_id=out_id, ref_type='outsourcing_order', ref_id=out_id, operator_id=user_id, notes=out_no)`。
    4. 更新该物料 `issued_qty = issued_qty + amt`。
  - 重新计算所有明细的 `loss_qty = max(0.0, issued_qty - unit_qty * 累计收货数量)`（累计收货来自 `outsourcing_receipt`），微小负数归零；若全部明细 `issued_qty >= required_qty - 1e-9` → 订单状态 `已发料`，置 `issued_at = COALESCE(issued_at, CURRENT_TIMESTAMP)`（仅在首次全发齐时设置），否则状态保持 `待发料`；更新 `updated_at`。
  - 事务内调用 `refresh_demand_reservations(conn)`（可函数内延迟 `from .demand import refresh_demand_reservations` 避免循环）。
  - 写审计 `log_audit(conn, user_id, 'outsourcing_order', out_id, 'issue', {'out_no': out_no, 'issued': {str(mid): amt}, 'status': new_status})`。
  - 返回 `{'status': new_status, 'issued': {material_row_id: float(amt), ...}}`（仅本次实际发料的明细）。
- `models.outsourcing.get_outsourcing_moves(out_id) -> list[dict]`：读连接，查询 `stock_move` 中 `ref_type='outsourcing_order' AND ref_id=out_id`（按 `sm.id` 升序），join part / stock_lot / from_warehouse / to_warehouse，字段含 `sm.*, internal_pn, part_number, description, lot_no, from_warehouse_name, to_warehouse_name`；非法/越界 ID 返回 `[]`。导出该函数。

- [ ] **Step 1: 写失败测试** `tests/test_outsourcing_issue.py`

```python
import pytest
import models
from models import transaction


def _bom(make_part):
    fg = make_part('FG-ISS', item_type='成品')
    r1 = make_part('R-ISS1')
    r2 = make_part('R-ISS2')
    models.add_product_bom_line(fg, 'R-ISS1', qty=2, loss_rate=0.1)  # 2.2
    models.add_product_bom_line(fg, 'R-ISS2', qty=1)                  # 1.0
    return fg, r1, r2


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def _wh_id(code):
    return next(w['id'] for w in models.get_warehouses() if w['code'] == code)


def _sum_lot(part_id, warehouse_id):
    conn = models.get_connection()
    row = conn.execute(
        'SELECT COALESCE(SUM(qty), 0) FROM stock_lot WHERE part_id=? AND warehouse_id=?',
        (part_id, warehouse_id),
    ).fetchone()
    conn.close()
    return float(row[0])


def test_issue_partial_full_fifo_and_trace(app, make_part, make_supplier):
    fg, r1, r2 = _bom(make_part)
    sid = make_supplier('加工厂I')
    _stock(r1, 7, 'L1')
    _stock(r1, 4, 'L2')
    _stock(r2, 2.5, 'L3')
    out_id, out_no = models.create_outsourcing_order(sid, fg, 5, created_by=1)
    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    m1, m2 = mats[r1]['id'], mats[r2]['id']

    res = models.issue_outsourcing_materials(out_id, {m1: 4}, user_id=3)
    assert res['status'] == '待发料'
    assert res['issued'] == {m1: pytest.approx(4.0)}
    mats_after = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_after[r1]['issued_qty'] == pytest.approx(4.0)
    assert mats_after[r1]['loss_qty'] == pytest.approx(4.0)
    assert models.get_material(r1)['stock_qty'] == pytest.approx(7.0)
    assert models.get_material(r2)['stock_qty'] == pytest.approx(2.5)
    assert _sum_lot(r1, _wh_id(f'WH-SUB-{sid}')) == pytest.approx(4.0)

    with pytest.raises(ValueError, match='发料明细不存在'):
        models.issue_outsourcing_materials(out_id, {9999: 1})
    with pytest.raises(ValueError, match='发料数量格式错误'):
        models.issue_outsourcing_materials(out_id, {m1: 'abc'})
    with pytest.raises(ValueError, match='发料数量格式错误'):
        models.issue_outsourcing_materials(out_id, {m1: float('nan')})
    with pytest.raises(ValueError, match='请填写发料数量'):
        models.issue_outsourcing_materials(out_id, {})
    with pytest.raises(ValueError, match='请填写发料数量'):
        models.issue_outsourcing_materials(out_id, {m1: 0})
    with pytest.raises(ValueError, match='超过需求量'):
        models.issue_outsourcing_materials(out_id, {m1: 7.1})

    res2 = models.issue_outsourcing_materials(out_id, {m1: 7, m2: 2.5}, user_id=3)
    assert res2['status'] == '已发料'
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '已发料' and order['issued_at']
    mats_final = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_final[r1]['issued_qty'] == pytest.approx(11.0)
    assert mats_final[r1]['required_qty'] == pytest.approx(11.0)
    assert mats_final[r1]['remaining_qty'] == pytest.approx(0.0)
    assert mats_final[r2]['issued_qty'] == pytest.approx(2.5)
    assert models.get_material(r1)['stock_qty'] == pytest.approx(0.0)
    assert models.get_material(r2)['stock_qty'] == pytest.approx(0.0)
    main_wh = _wh_id('WH-MAIN')
    sub_wh = _wh_id(f'WH-SUB-{sid}')
    assert _sum_lot(r1, sub_wh) == pytest.approx(11.0)
    assert _sum_lot(r2, sub_wh) == pytest.approx(2.5)
    moves = models.get_outsourcing_moves(out_id)
    assert len(moves) == 6
    assert all(m['move_type'] == '委外发料' and m['ref_type'] == 'outsourcing_order'
               and m['ref_id'] == out_id for m in moves)
    assert sum(1 for m in moves if m['from_warehouse_id'] == main_wh) == 3
    assert sum(1 for m in moves if m['to_warehouse_id'] == sub_wh) == 3
    assert {m['part_id'] for m in moves} == {r1, r2}
    assert all(m['operator_id'] == 3 and m['notes'] == out_no for m in moves)
    with pytest.raises(ValueError, match='不可发料'):
        models.issue_outsourcing_materials(out_id, None)
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='outsourcing_order' AND action='issue'"
    ).fetchone()[0] == 2
    conn.close()


def test_issue_is_atomic_on_insufficient_stock(app, make_part, make_supplier):
    fg, r1, r2 = _bom(make_part)
    sid = make_supplier('加工厂I2')
    _stock(r1, 11, 'L1')  # R2 无库存：第二个物料失败必须回滚 R1
    out_id, _ = models.create_outsourcing_order(sid, fg, 5, created_by=1)
    with pytest.raises(ValueError, match='库存不足'):
        models.issue_outsourcing_materials(out_id, None, user_id=3)
    assert models.get_material(r1)['stock_qty'] == pytest.approx(11.0)
    assert models.get_material(r2)['stock_qty'] == pytest.approx(0.0)
    assert models.get_outsourcing_order(out_id)['status'] == '待发料'
    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats[r1]['issued_qty'] == pytest.approx(0.0)
    assert mats[r2]['issued_qty'] == pytest.approx(0.0)
    sub_wh = _wh_id(f'WH-SUB-{sid}')
    assert _sum_lot(r1, sub_wh) == pytest.approx(0.0)
    assert models.get_outsourcing_moves(out_id) == []
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='outsourcing_order' AND action='issue'"
    ).fetchone()[0] == 0
    conn.close()


def test_issue_refreshes_demand_reservations_and_external_not_reserved(app, make_part, make_supplier):
    fg = make_part('FG-RES', item_type='成品')
    leaf = make_part('R-RES')
    models.add_product_bom_line(fg, 'R-RES', qty=1)
    _stock(leaf, 10, 'L1')
    cid = models.create_customer('客户R')
    order_id, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 6}])
    models.confirm_sales_order(order_id, user_id=1)
    demand = models.get_order_demands(order_id)[0]
    assert demand['reserved_qty'] == pytest.approx(6.0)
    assert demand['open_qty'] == pytest.approx(0.0)

    sid = make_supplier('加工厂R')
    out_id, _ = models.create_outsourcing_order(sid, fg, 8, created_by=1)
    models.issue_outsourcing_materials(out_id, None, user_id=1)
    assert models.get_material(leaf)['stock_qty'] == pytest.approx(2.0)
    demand = models.get_order_demands(order_id)[0]
    assert demand['reserved_qty'] == pytest.approx(2.0)
    assert demand['open_qty'] == pytest.approx(4.0)
    assert models.get_shortages(order_id)[0]['gap_qty'] == pytest.approx(4.0)
    # 外协仓 8 件不参与订单预留
    assert _sum_lot(leaf, _wh_id(f'WH-SUB-{sid}')) == pytest.approx(8.0)
```

- [ ] **Step 2: 运行确认失败**

Run: `venv/bin/python -m pytest tests/test_outsourcing_issue.py -q`
Expected: FAIL（`issue_outsourcing_materials`/`get_outsourcing_moves` 缺失）。

- [ ] **Step 3: 实现**
  - 在 `models/outsourcing.py` 追加 `issue_outsourcing_materials` 与 `get_outsourcing_moves`（加入 `__all__`）；实现要点按 Interfaces：先全量校验 `issues`，再单事务逐物料主仓 FIFO 出库→外协仓入库→累计 `issued_qty`；事务内调用 `refresh_demand_reservations(conn)`；重新计算 `loss_qty`、状态和 `issued_at`；写审计。库存原语不 commit/close，异常由 `transaction()` 回滚。`user_id` 可空；传入时须为合法 64 位整数，否则 `ValueError('用户ID无效')`（路由 session 正常为 int）。

- [ ] **Step 4: 运行确认通过**

Run: `venv/bin/python -m pytest tests/test_outsourcing_issue.py tests/test_outsourcing_models.py -q`
Expected: 全部 passed；再跑 `venv/bin/python -m pytest -q`，无回归。

- [ ] **Step 5: Commit**

```bash
git add models/outsourcing.py tests/test_outsourcing_issue.py
git commit -m "feat: outsourcing material issue with FIFO and reservations"
```

---

### Task 3: 委外完工入库、耗用、损耗与取消拦截

**Files:**
- Modify: `models/outsourcing.py`
- Test: `tests/test_outsourcing_receive.py`

**Interfaces:**
- `receive_outsourcing_order(out_id, qty, user_id=None, notes='') -> dict`：
  - 单事务；订单不存在/非法 ID → `ValueError('委外订单不存在')`；仅 `已发料`/`部分完工` 可收货，否则 `当前状态 {status} 不可收货`。
  - 解析 `qty`：`bool`/`None`/空白/非数字/NaN/Inf → `ValueError('收货数量格式错误')`；`<= 0` → `ValueError('收货数量必须大于0')`。累计已收 `received_before = SUM(outsourcing_receipt.qty)`；若 `received_before + qty > order.qty + 1e-9` → `ValueError('收货数量超过委外订单数量')`。
  - 取外协仓：按 code `f'WH-SUB-{supplier_id}'` 查（不得自行新建；无则视可用量为 0）。读取该单 `outsourcing_material` join part（按 `id`）。对每个明细，本次标准耗用 `consume = unit_qty * qty`；可用批次为 `stock_lot` 中 `warehouse_id=外协仓 AND part_id=明细part AND source_type='outsourcing_issue' AND source_id=out_id AND qty > 1e-9`，按 `received_at, id` 升序；总可用量 `+ 1e-9 < consume` → `ValueError(f'外协仓物料 {part_number} 不足')`。所有明细先预校验完再写库。
  - 主仓 `stock_in` 生成成品/半成品批次：`part_id=order.product_part_id, warehouse_id=main_wh, qty=qty, move_type='委外入库', lot_no=f'{out_no}-R{seq:02d}'`（`seq` = 当前收货记录数 + 1），`supplier_id=order.supplier_id, source_type='outsourcing', source_id=out_id, ref_type='outsourcing_order', ref_id=out_id, operator_id=user_id, notes=notes.strip() or out_no`，`main_wh = get_or_create_main_warehouse(conn)`。
  - 对每个明细消耗外协仓批次：`stock_move_fifo(conn, part_id=..., warehouse_id=外协仓, qty=consume, move_type='委外耗用', ref_type='outsourcing_order', ref_id=out_id, operator_id=user_id, notes=out_no, lot_ids=[预校验得到的批次id...])`；`consume <= 1e-9` 可跳过；`lot_ids` 必须非空。
  - 插入 `outsourcing_receipt(out_id, qty, lot_id, received_by=user_id, notes=notes.strip())`。
  - `new_received = received_before + qty`；重算该单所有明细 `loss_qty = max(0.0, issued_qty - unit_qty * new_received)`，绝对值 `< 1e-9` 归零；状态：若 `new_received >= order.qty - 1e-9` → `已完工` 且 `completed_at=CURRENT_TIMESTAMP`，否则 `部分完工`；更新 `updated_at`。
  - 调用 `refresh_demand_reservations(conn)`；写审计 `action='receive'`，detail 含 `out_no/receipt_id/qty/lot_id/lot_no/status`。
  - 返回 `{'status': new_status, 'receipt_id': receipt_id, 'lot_id': lot_id, 'received_qty': float(new_received)}`。
- `get_outsourcing_receipts(out_id) -> list[dict]`：读连接，join `stock_lot` 取 `lot_no`、`users` 取 `received_by_name`，返回 `r.*` 加 `lot_no, received_by_name`，按 `r.id DESC`；非法/越界返回 `[]`。
- `cancel_outsourcing_order`：在 Task 1 已有外协仓余料拦截基础上，确认 `部分完工`/`已完工`/`已取消` 都报 `当前状态 {status} 不可取消`，且判断状态在检查余料之前。
- 导出 `receive_outsourcing_order`、`get_outsourcing_receipts`。

- [ ] **Step 1: 写失败测试** `tests/test_outsourcing_receive.py`

```python
import pytest
import models
from models import transaction


def _wh_id(code):
    return next(w['id'] for w in models.get_warehouses() if w['code'] == code)


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def _setup_issued(make_part, make_supplier, tag='RCV', supplier_name='加工厂R'):
    fg = make_part(f'FG-{tag}', item_type='成品')
    r1 = make_part(f'R-{tag}1')
    r2 = make_part(f'R-{tag}2')
    models.add_product_bom_line(fg, f'R-{tag}1', qty=2, loss_rate=0.1)  # 2.2 / 套
    models.add_product_bom_line(fg, f'R-{tag}2', qty=1)                  # 1.0 / 套
    sid = make_supplier(supplier_name)
    _stock(r1, 11, f'{tag}-M1')
    _stock(r2, 5, f'{tag}-M2')
    out_id, out_no = models.create_outsourcing_order(sid, fg, 5, created_by=1)
    models.issue_outsourcing_materials(out_id, None, user_id=1)
    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    return out_id, out_no, fg, r1, r2, sid, mats


def _lot_qty(part_id, warehouse_id):
    conn = models.get_connection()
    row = conn.execute(
        'SELECT COALESCE(SUM(qty), 0) FROM stock_lot WHERE part_id=? AND warehouse_id=?',
        (part_id, warehouse_id),
    ).fetchone()
    conn.close()
    return float(row[0])


def test_receive_partial_and_final_consumes_external_and_tracks_loss(app, make_part, make_supplier):
    out_id, out_no, fg, r1, r2, sid, mats = _setup_issued(make_part, make_supplier)
    uid = models.create_user('rcv', 'pw123456', 'user')
    main_id = _wh_id('WH-MAIN')
    sub_id = _wh_id(f'WH-SUB-{sid}')

    res = models.receive_outsourcing_order(out_id, 2, user_id=uid, notes='首批')
    assert res['status'] == '部分完工' and res['received_qty'] == pytest.approx(2.0)
    assert res['receipt_id'] and res['lot_id']
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '部分完工'
    assert order['received_qty'] == pytest.approx(2.0)
    assert not order['completed_at']
    receipts = models.get_outsourcing_receipts(out_id)
    assert len(receipts) == 1 and receipts[0]['qty'] == pytest.approx(2.0)
    assert receipts[0]['lot_no'] == f'{out_no}-R01'
    assert receipts[0]['received_by_name'] == 'rcv'
    fg_lots = models.get_lots(part_id=fg, warehouse_id=main_id)
    assert len(fg_lots) == 1 and fg_lots[0]['qty'] == pytest.approx(2.0)
    assert fg_lots[0]['source_type'] == 'outsourcing' and fg_lots[0]['source_id'] == out_id
    assert fg_lots[0]['lot_no'] == f'{out_no}-R01'
    assert fg_lots[0]['supplier_id'] == sid
    assert models.get_material(fg)['stock_qty'] == pytest.approx(2.0)
    assert _lot_qty(r1, sub_id) == pytest.approx(6.6)
    assert _lot_qty(r2, sub_id) == pytest.approx(3.0)
    mats_mid = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_mid[r1]['loss_qty'] == pytest.approx(6.6)
    assert mats_mid[r2]['loss_qty'] == pytest.approx(3.0)
    assert mats_mid[r1]['issued_qty'] == pytest.approx(11.0)
    consume = [m for m in models.get_outsourcing_moves(out_id) if m['move_type'] == '委外耗用']
    assert {m['part_id'] for m in consume} == {r1, r2}
    assert all(m['from_warehouse_id'] == sub_id and m['ref_id'] == out_id for m in consume)
    assert any(m['qty'] == pytest.approx(4.4) for m in consume)
    assert any(m['qty'] == pytest.approx(2.0) for m in consume)

    res2 = models.receive_outsourcing_order(out_id, 3, user_id=uid)
    assert res2['status'] == '已完工' and res2['received_qty'] == pytest.approx(5.0)
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '已完工' and order['completed_at']
    assert order['received_qty'] == pytest.approx(5.0)
    fg_lots = models.get_lots(part_id=fg, warehouse_id=main_id)
    assert sum(l['qty'] for l in fg_lots) == pytest.approx(5.0)
    assert {l['lot_no'] for l in fg_lots} == {f'{out_no}-R01', f'{out_no}-R02'}
    assert models.get_material(fg)['stock_qty'] == pytest.approx(5.0)
    assert _lot_qty(r1, sub_id) == pytest.approx(0.0)
    assert _lot_qty(r2, sub_id) == pytest.approx(0.0)
    mats_end = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_end[r1]['loss_qty'] == pytest.approx(0.0, abs=1e-9)
    assert mats_end[r2]['loss_qty'] == pytest.approx(0.0, abs=1e-9)
    receipts = models.get_outsourcing_receipts(out_id)
    assert len(receipts) == 2 and {r['qty'] for r in receipts} == {2.0, 3.0}
    with pytest.raises(ValueError, match='不可收货'):
        models.receive_outsourcing_order(out_id, 1, user_id=uid)
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='outsourcing_order' AND action='receive'"
    ).fetchone()[0] == 2
    conn.close()


def test_receive_validation_and_shortage_rollback(app, make_part, make_supplier):
    # 待发料不可收货
    fg0 = make_part('FG-RCV0', item_type='成品')
    r0 = make_part('R-RCV0')
    models.add_product_bom_line(fg0, 'R-RCV0', qty=1)
    sid0 = make_supplier('加工厂R0')
    o0, _ = models.create_outsourcing_order(sid0, fg0, 2)
    with pytest.raises(ValueError, match='不可收货'):
        models.receive_outsourcing_order(o0, 1)
    assert models.get_outsourcing_receipts(o0) == []

    out_id, out_no, fg, r1, r2, sid, mats = _setup_issued(make_part, make_supplier)
    uid = models.create_user('rcv2', 'pw123456', 'user')
    main_id = _wh_id('WH-MAIN')
    sub_id = _wh_id(f'WH-SUB-{sid}')
    for bad in ('abc', 'nan', 'inf', True, None):
        with pytest.raises(ValueError, match='收货数量格式错误'):
            models.receive_outsourcing_order(out_id, bad, user_id=uid)
    for bad in (0, -1):
        with pytest.raises(ValueError, match='收货数量必须大于0'):
            models.receive_outsourcing_order(out_id, bad, user_id=uid)
    with pytest.raises(ValueError, match='超过委外订单数量'):
        models.receive_outsourcing_order(out_id, 6, user_id=uid)
    assert models.get_outsourcing_receipts(out_id) == []
    assert _lot_qty(r1, sub_id) == pytest.approx(11.0)

    # 第二个物料外协仓被清空：整个收货必须回滚，不消耗第一个物料
    with transaction() as conn:
        models.stock_move_fifo(conn, part_id=r2, warehouse_id=sub_id, qty=5,
                               move_type='库存调整', notes='测试短缺')
    assert _lot_qty(r2, sub_id) == pytest.approx(0.0)
    with pytest.raises(ValueError, match='外协仓物料 R-RCV2 不足'):
        models.receive_outsourcing_order(out_id, 2, user_id=uid)
    assert _lot_qty(r1, sub_id) == pytest.approx(11.0)
    assert models.get_lots(part_id=fg, warehouse_id=main_id) == []
    assert models.get_outsourcing_receipts(out_id) == []
    assert models.get_outsourcing_order(out_id)['status'] == '已发料'
    mats_after = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_after[r1]['loss_qty'] == pytest.approx(11.0)
    assert mats_after[r2]['loss_qty'] == pytest.approx(5.0)


def test_cancel_blocked_by_external_stock_until_cleared(app, make_part, make_supplier):
    out_id, out_no, fg, r1, r2, sid, mats = _setup_issued(make_part, make_supplier)
    sub_id = _wh_id(f'WH-SUB-{sid}')
    with pytest.raises(ValueError, match='外协仓仍有物料'):
        models.cancel_outsourcing_order(out_id, user_id=1)
    with transaction() as conn:
        models.stock_move_fifo(conn, part_id=r1, warehouse_id=sub_id, qty=11,
                               move_type='委外损耗核销', notes='核销')
        models.stock_move_fifo(conn, part_id=r2, warehouse_id=sub_id, qty=5,
                               move_type='委外损耗核销', notes='核销')
    models.cancel_outsourcing_order(out_id, user_id=1)
    assert models.get_outsourcing_order(out_id)['status'] == '已取消'

    # 部分完工状态不可取消
    out2, out_no2, fg2, r21, r22, sid2, _ = _setup_issued(
        make_part, make_supplier, tag='RCV2', supplier_name='加工厂R2')
    models.receive_outsourcing_order(out2, 2, user_id=1)
    assert models.get_outsourcing_order(out2)['status'] == '部分完工'
    with pytest.raises(ValueError, match='不可取消'):
        models.cancel_outsourcing_order(out2, user_id=1)
```

- [ ] **Step 2: 运行确认失败**

Run: `venv/bin/python -m pytest tests/test_outsourcing_receive.py -q`
Expected: FAIL（`receive_outsourcing_order`/`get_outsourcing_receipts` 缺失或行为不符）。

- [ ] **Step 3: 实现**
  - 在 `models/outsourcing.py` 追加 `receive_outsourcing_order`、`get_outsourcing_receipts` 并导出；使用 `get_or_create_main_warehouse`、外部仓查询（`SELECT id FROM warehouse WHERE code=?`，不自动创建）、`stock_move_fifo`（显式非空 `lot_ids`）、`stock_in`、`log_audit`、`refresh_demand_reservations(conn)`。预校验所有物料的外协仓可用量后再做任何写操作；完成后更新 `loss_qty`/状态/`completed_at`/`updated_at`。导出函数。
  - 检查 `cancel_outsourcing_order` 的状态检查顺序与提示文案（Task 1 已实现余料拦截，必要时补充/确认）。

- [ ] **Step 4: 运行确认通过**

Run: `venv/bin/python -m pytest tests/test_outsourcing_receive.py tests/test_outsourcing_issue.py -q`
Expected: 全部 passed；再跑 `venv/bin/python -m pytest -q`，无回归。

- [ ] **Step 5: Commit**

```bash
git add models/outsourcing.py tests/test_outsourcing_receive.py
git commit -m "feat: outsourcing receiving, consumption and loss tracking"
```

---

### Task 4: 委外路由、模板与导航

**Files:**
- Create: `routes/outsourcing.py`, `templates/outsourcing_list.html`, `templates/outsourcing_form.html`, `templates/outsourcing_detail.html`, `tests/test_outsourcing_routes.py`
- Modify: `app.py`（注册 `outsourcing_bp`）、`templates/base.html`（新增「委外加工」导航）

**Interfaces:**
- `outsourcing_bp = Blueprint('outsourcing', __name__)`；全部路由 `@login_required`；`app.create_app` 在 `planning_bp` 之后注册：
  - `GET /outsourcing` → `outsourcing.list_outsourcing`：参数 `status`, `supplier_id`, `search`（`supplier_id` 非法/缺失为 `None`）；调用 `models.get_outsourcing_orders(status=status or None, supplier_id=supplier_id, search=search)`；渲染 `outsourcing_list.html`。
  - `GET|POST /outsourcing/new` → `outsourcing.new_outsourcing`：GET 传 `suppliers=models.get_suppliers()`、`products=models.get_products()`、`sales_orders=models.get_sales_orders()`、`today=date.today().isoformat()`、`default_suppliers=models.get_outsourcing_supplier_defaults()`、`product_part_id`（query int，缺省 None）、`default_supplier_id=models.get_default_outsourcing_supplier(product_part_id)`；POST 取 `supplier_id, product_part_id, qty, sales_order_id, due_date, notes`（字符串原样，`sales_order_id.strip() or None`）调用 `models.create_outsourcing_order(..., created_by=session.get('user_id'))`；成功 `flash(f'委外订单 {out_no} 已创建')` 重定向详情；`ValueError` flash error 重定向新建页（`url_for('outsourcing.new_outsourcing')`）。不吞其它异常。
  - `GET /outsourcing/<int:out_id>` → `outsourcing.outsourcing_detail`：`order = models.get_outsourcing_order(out_id)`，`None` → `abort(404)`；同时读取 `materials, receipts, moves`，按 `WH-SUB-{order['supplier_id']}` 从 `models.get_warehouses()` 找 `sub_warehouse`（可能 None）；渲染详情页。
  - `POST /outsourcing/<int:out_id>/issue` → `outsourcing.issue_outsourcing`：`login_required`；订单不存在/越界 → `abort(404)`（先 `get_outsourcing_order` 判空）；遍历 `materials = models.get_outsourcing_materials(out_id)`，读表单 `issue_qty_{m['id']}`，非空字符串加入 `issues[m['id']]`（空字符串跳过，全空传 `{}` 不传 `None`，避免默认全发）；调用 `models.issue_outsourcing_materials(out_id, issues, user_id=session.get('user_id'))`；成功 flash `发料成功，订单状态: {res['status']}`；`ValueError` flash error；重定向详情。
  - `POST /outsourcing/<int:out_id>/receive` → `outsourcing.receive_outsourcing`：登录；先判空 404；取 `qty`, `notes` 调用 `models.receive_outsourcing_order(out_id, qty, user_id=session.get('user_id'), notes=notes)`；成功 flash `完工入库成功，订单状态: {res['status']}`；`ValueError` flash error；重定向详情。
  - `POST /outsourcing/<int:out_id>/cancel` → `outsourcing.cancel_outsourcing`：登录；先判空 404；调用 `models.cancel_outsourcing_order(out_id, user_id=session.get('user_id'))`；成功 flash `委外订单已取消`；`ValueError` flash error；重定向详情。
- 模板：
  - `outsourcing_list.html`：extends `base.html`；搜索/状态/供应商筛选 GET 表单（不要求 CSRF）；「新建委外订单」按钮 `url_for('outsourcing.new_outsourcing')`；表格列：委外单号（链接详情）、加工厂、产品（内部料号/料号/描述）、委外数量、状态徽标、来源销售订单号（空显示 `-`）、交期、创建时间；空数据提示「暂无委外订单」。
  - `outsourcing_form.html`：所有 POST 表单含 CSRF；字段 `product_part_id`（`select` 必填，每个 option 带 `data-default-supplier="{{ default_suppliers.get(p.id, '') }}"`，若 `product_part_id == p.id` 加 `selected`）、`supplier_id`（select 必填，若 `default_supplier_id == s.id` 加 `selected`）、`qty`（`type="number" step="any" min="0.0001" required`）、`sales_order_id`（select，首项空 `不关联订单`，遍历 `sales_orders` 显示 `order_no` 与客户名）、`due_date`（`type="date"` 可空）、`notes`（textarea）；JS 监听产品选择变化，用选中 option 的 `dataset.defaultSupplier` 自动更新 `supplier_id` 值（不引入外部库）；返回列表链接。
  - `outsourcing_detail.html`：展示订单号、状态徽标、加工厂、产品（内部料号/料号/描述/类型）、数量、已收数量、来源销售订单号、交期、备注、创建/更新时间、发料时间、完工时间；外协仓信息（`sub_warehouse` 存在则显示名称/编码并给 `url_for('inventory.stock_overview', warehouse_id=sub_warehouse.id)` 链接，否则「尚未生成外协仓」）。
    - 物料进度表：内部料号、料号、描述、单位、单套用量 `unit_qty`、需求量 `required_qty`、已发 `issued_qty`、剩余 `remaining_qty`、在外余料/损耗 `loss_qty`。
    - `status == '待发料'` 时显示发料 POST 表单（CSRF；每行 `name="issue_qty_{{ m.id }}"`，`type="number" step="any" min="0"`，默认 `value="{{ m.remaining_qty }}"`；提交按钮「发料」）。
    - `status in ('已发料', '部分完工')` 时显示收货 POST 表单（CSRF；`qty` 数字框 `step="any" min="0.0001"`，`notes` 文本框；显示「本次完工入库」按钮）。
    - `status in ('待发料', '已发料')` 时显示取消 POST 表单（CSRF；`data-confirm`；提示「外协仓仍有物料时请先在库存与批次中核销或退回后再取消」）。
    - 收货记录表：批次号 `lot_no`、数量、收货人 `received_by_name`、时间、备注；空提示「暂无收货记录」。
    - 库存流水表：物料、类型、数量、批次号、从仓库、到仓库、备注、时间；空提示「暂无委外库存流水」。
    - 所有 POST 表单包含 `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`；不使用 `|safe`。
  - `base.html`：在「采购管理」下拉之后、`</ul>` 之前新增导航项：
    ```html
    <li class="nav-item">
        <a class="nav-link" href="{{ url_for('outsourcing.list_outsourcing') }}">
            <i class="bi bi-tools"></i> 委外加工
        </a>
    </li>
    ```

- [ ] **Step 1: 写失败测试** `tests/test_outsourcing_routes.py`

```python
import models
from models import transaction


def _login(make_user, login):
    uid = make_user('worker', 'pw123456', 'user')
    login('worker', 'pw123456')
    return uid


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def _setup(make_part, make_supplier):
    fg = make_part('FG-WEB', item_type='成品')
    r1 = make_part('R-WEB1')
    r2 = make_part('R-WEB2')
    models.add_product_bom_line(fg, 'R-WEB1', qty=2, loss_rate=0.1)  # 2.2
    models.add_product_bom_line(fg, 'R-WEB2', qty=1)                  # 1.0
    _stock(r1, 11, 'W1')
    _stock(r2, 5, 'W2')
    sid = make_supplier('加工厂WEB')
    return fg, r1, r2, sid


def test_outsourcing_routes_require_login(client):
    for path in ('/outsourcing', '/outsourcing/new', '/outsourcing/1'):
        resp = client.get(path)
        assert resp.status_code == 302 and '/login' in resp.headers['Location']
    for path in ('/outsourcing/new', '/outsourcing/1/issue', '/outsourcing/1/receive', '/outsourcing/1/cancel'):
        resp = client.post(path, data={})
        assert resp.status_code == 302 and '/login' in resp.headers['Location']


def test_outsourcing_route_page_flow(client, make_part, make_supplier, make_user, login):
    uid = _login(make_user, login)
    fg, r1, r2, sid = _setup(make_part, make_supplier)

    # 非法新建：中文 flash、不落库、不 500
    bad = client.post('/outsourcing/new', data={
        'supplier_id': str(sid), 'product_part_id': str(fg), 'qty': '0',
        'sales_order_id': '', 'due_date': '', 'notes': '',
    }, follow_redirects=True)
    assert bad.status_code == 200 and '数量必须是大于 0 的数字' in bad.get_data(as_text=True)
    assert models.get_outsourcing_orders() == []
    empty = client.post('/outsourcing/new', data={}, follow_redirects=True)
    assert empty.status_code == 200

    resp = client.post('/outsourcing/new', data={
        'supplier_id': str(sid), 'product_part_id': str(fg), 'qty': '5',
        'sales_order_id': '', 'due_date': '2027-01-10', 'notes': '网页单',
    })
    assert resp.status_code == 302 and '/outsourcing/' in resp.headers['Location']
    out_id = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    order = models.get_outsourcing_order(out_id)
    assert order['created_by'] == uid and order['status'] == '待发料'
    out_no = order['out_no']

    page = client.get(f'/outsourcing/{out_id}').get_data(as_text=True)
    assert out_no in page and '待发料' in page and 'R-WEB1' in page and '委外入库' not in page
    listed = client.get(f'/outsourcing?status=待发料&supplier_id={sid}&search={out_no}')
    assert listed.status_code == 200 and out_no in listed.get_data(as_text=True)

    # 默认按该产品最近委外供应商预选
    form_html = client.get(f'/outsourcing/new?product_part_id={fg}').get_data(as_text=True)
    assert f'data-default-supplier="{sid}"' in form_html
    assert f'value="{sid}" selected' in form_html

    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    resp = client.post(f'/outsourcing/{out_id}/issue', data={
        f'issue_qty_{mats[r1]["id"]}': '4',
        f'issue_qty_{mats[r2]["id"]}': '',
    })
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '待发料'
    assert {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}[r1]['issued_qty'] == 4.0

    # 全空的发料提交必须报错而不是默认全发
    empty_issue = client.post(f'/outsourcing/{out_id}/issue',
                              data={f'issue_qty_{mats[r1]["id"]}': '', f'issue_qty_{mats[r2]["id"]}': ''},
                              follow_redirects=True)
    assert empty_issue.status_code == 200 and '请填写发料数量' in empty_issue.get_data(as_text=True)
    assert {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}[r2]['issued_qty'] == 0.0

    resp = client.post(f'/outsourcing/{out_id}/issue', data={
        f'issue_qty_{mats[r1]["id"]}': '7',
        f'issue_qty_{mats[r2]["id"]}': '5',
    })
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '已发料'

    # 外协仓库存可通过 /stock 查看
    sub_wh = next(w for w in models.get_warehouses() if w['code'] == f'WH-SUB-{sid}')
    stock_page = client.get(f'/stock?warehouse_id={sub_wh["id"]}')
    assert stock_page.status_code == 200
    stock_html = stock_page.get_data(as_text=True)
    assert '外协仓-加工厂WEB' in stock_html and 'R-WEB1' in stock_html

    bad_recv = client.post(f'/outsourcing/{out_id}/receive', data={'qty': '0', 'notes': ''},
                           follow_redirects=True)
    assert bad_recv.status_code == 200 and '收货数量必须大于0' in bad_recv.get_data(as_text=True)
    assert models.get_outsourcing_receipts(out_id) == []
    resp = client.post(f'/outsourcing/{out_id}/receive', data={'qty': '2', 'notes': '首批'})
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '部分完工'
    detail_html = client.get(f'/outsourcing/{out_id}').get_data(as_text=True)
    assert '部分完工' in detail_html and '首批' in detail_html and '委外耗用' in detail_html

    resp = client.post(f'/outsourcing/{out_id}/receive', data={'qty': '3', 'notes': ''})
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '已完工'
    assert models.get_outsourcing_receipts(out_id)[0]['qty'] == 3.0
    done_cancel = client.post(f'/outsourcing/{out_id}/cancel', follow_redirects=True)
    assert done_cancel.status_code == 200 and '不可取消' in done_cancel.get_data(as_text=True)

    # 新单直接页面取消
    resp = client.post('/outsourcing/new', data={
        'supplier_id': str(sid), 'product_part_id': str(fg), 'qty': '1',
        'sales_order_id': '', 'due_date': '', 'notes': '',
    })
    out2 = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    resp = client.post(f'/outsourcing/{out2}/cancel', follow_redirects=True)
    assert resp.status_code == 200 and '已取消' in resp.get_data(as_text=True)
    assert models.get_outsourcing_order(out2)['status'] == '已取消'

    # 不存在与超 64 位 ID 不 500
    assert client.get('/outsourcing/9999').status_code == 404
    assert client.get(f'/outsourcing/{2 ** 63}').status_code == 404
    huge = '9' * 100
    assert client.get(f'/outsourcing/{huge}').status_code == 404
    for action in ('issue', 'receive', 'cancel'):
        resp = client.post(f'/outsourcing/{huge}/{action}', data={})
        assert resp.status_code == 404
```

- [ ] **Step 2: 运行确认失败**

Run: `venv/bin/python -m pytest tests/test_outsourcing_routes.py -q`
Expected: FAIL（蓝图/模板未创建，404/未注册）。

- [ ] **Step 3: 实现**
  - 新建 `routes/outsourcing.py`，按 Interfaces 实现 6 个端点，全部 `@login_required`，只捕获 `ValueError` 转 flash + redirect；在 `app.py` 注册 `outsourcing_bp`。
  - 新建三个模板、更新 `base.html` 导航；所有 POST 表单带 CSRF token，模板自动转义、无 `|safe`，中文文案 Bootstrap 5；`outsourcing_form.html` 中 JS 仅更新供应商下拉值。
  - 路由中 `<int:out_id>` 解析到超大整数时，`models.get_outsourcing_order` 应返回 `None`（模型层已做 64 位守卫），路由按 404 处理，确保不 500。

- [ ] **Step 4: 运行确认通过**

Run: `venv/bin/python -m pytest tests/test_outsourcing_routes.py tests/test_security.py -q`
Expected: 全部 passed（含模板 POST 表单 CSRF 扫描）；再跑 `venv/bin/python -m pytest -q`，无回归。

- [ ] **Step 5: Commit**

```bash
git add routes/outsourcing.py app.py templates/base.html templates/outsourcing_list.html templates/outsourcing_form.html templates/outsourcing_detail.html tests/test_outsourcing_routes.py
git commit -m "feat: outsourcing routes and templates"
```

---

### Task 5: 阶段 4 端到端验收与全量验证

**Files:**
- Create: `tests/test_phase4_acceptance.py`
- 不预期修改生产代码；若验收暴露真实缺陷，修复并在报告中记录。

**Interfaces:**
- Consumes: Task 1–4 的模型、路由、模板与 `tests/conftest.py` fixtures；使用页面与模型组合验证完整流程。

- [ ] **Step 1: 写验收测试** `tests/test_phase4_acceptance.py`

```python
import pytest
import models
from models import transaction


def _main_wh():
    return next(w for w in models.get_warehouses() if w['code'] == 'WH-MAIN')


def _sub_wh(supplier_id):
    return next(w for w in models.get_warehouses() if w['code'] == f'WH-SUB-{supplier_id}')


def _stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def _lot_qty(part_id, warehouse_id):
    conn = models.get_connection()
    row = conn.execute(
        'SELECT COALESCE(SUM(qty), 0) FROM stock_lot WHERE part_id=? AND warehouse_id=?',
        (part_id, warehouse_id),
    ).fetchone()
    conn.close()
    return float(row[0])


def test_phase4_acceptance_outsourcing_end_to_end(app, client, make_part, make_supplier, make_user, login):
    user_id = make_user('worker', 'pw123456', 'user')
    assert login('worker', 'pw123456').status_code == 302

    fg = make_part('FG-ACC', item_type='成品')
    r1 = make_part('R-ACC1')
    r2 = make_part('R-ACC2')
    models.add_product_bom_line(fg, 'R-ACC1', qty=2, loss_rate=0.1)  # 2.2 / 套
    models.add_product_bom_line(fg, 'R-ACC2', qty=1)                  # 1.0 / 套
    sid = make_supplier('验收加工厂')
    _stock(r1, 12, 'A1')
    _stock(r2, 6, 'A2')

    # 可选来源销售订单（草稿）
    cid = models.create_customer('验收客户')
    so_id, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 5}])

    resp = client.post('/outsourcing/new', data={
        'supplier_id': str(sid), 'product_part_id': str(fg), 'qty': '5',
        'sales_order_id': str(so_id), 'due_date': '2027-02-01', 'notes': '验收委外',
    })
    assert resp.status_code == 302
    out_id = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    out_no = models.get_outsourcing_order(out_id)['out_no']
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '待发料' and order['created_by'] == user_id
    assert order['sales_order_no'] == models.get_sales_order(so_id)['order_no']

    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats[r1]['unit_qty'] == pytest.approx(2.2)
    assert mats[r1]['required_qty'] == pytest.approx(11.0)
    assert mats[r2]['unit_qty'] == pytest.approx(1.0)
    assert mats[r2]['required_qty'] == pytest.approx(5.0)

    m1, m2 = mats[r1]['id'], mats[r2]['id']
    resp = client.post(f'/outsourcing/{out_id}/issue', data={
        f'issue_qty_{m1}': '4', f'issue_qty_{m2}': '0',
    })
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '待发料'
    assert _lot_qty(r1, _main_wh()['id']) == pytest.approx(8.0)
    assert _lot_qty(r1, _sub_wh(sid)['id']) == pytest.approx(4.0)

    resp = client.post(f'/outsourcing/{out_id}/issue', data={
        f'issue_qty_{m1}': '7', f'issue_qty_{m2}': '5',
    })
    assert resp.status_code == 302
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '已发料' and order['issued_at']
    assert _lot_qty(r1, _main_wh()['id']) == pytest.approx(1.0)
    assert _lot_qty(r2, _main_wh()['id']) == pytest.approx(1.0)
    assert _lot_qty(r1, _sub_wh(sid)['id']) == pytest.approx(11.0)
    assert _lot_qty(r2, _sub_wh(sid)['id']) == pytest.approx(5.0)
    assert models.get_material(r1)['stock_qty'] == pytest.approx(1.0)
    assert models.get_material(r2)['stock_qty'] == pytest.approx(1.0)

    # 外协仓页面可见
    stock_html = client.get(f'/stock?warehouse_id={_sub_wh(sid)["id"]}').get_data(as_text=True)
    assert '外协仓-验收加工厂' in stock_html and 'R-ACC1' in stock_html

    resp = client.post(f'/outsourcing/{out_id}/receive', data={'qty': '2', 'notes': '首批完工'})
    assert resp.status_code == 302
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '部分完工' and order['received_qty'] == pytest.approx(2.0)
    mats_mid = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_mid[r1]['loss_qty'] == pytest.approx(6.6)
    assert mats_mid[r2]['loss_qty'] == pytest.approx(3.0)
    assert _lot_qty(r1, _sub_wh(sid)['id']) == pytest.approx(6.6)
    assert _lot_qty(r2, _sub_wh(sid)['id']) == pytest.approx(3.0)
    finished = models.get_lots(part_id=fg, warehouse_id=_main_wh()['id'])
    assert len(finished) == 1 and finished[0]['qty'] == pytest.approx(2.0)
    assert finished[0]['source_type'] == 'outsourcing' and finished[0]['source_id'] == out_id

    resp = client.post(f'/outsourcing/{out_id}/receive', data={'qty': '3', 'notes': ''})
    assert resp.status_code == 302
    order = models.get_outsourcing_order(out_id)
    assert order['status'] == '已完工' and order['completed_at']
    assert order['received_qty'] == pytest.approx(5.0)
    done_lots = models.get_lots(part_id=fg, warehouse_id=_main_wh()['id'])
    assert sum(l['qty'] for l in done_lots) == pytest.approx(5.0)
    assert {l['lot_no'] for l in done_lots} == {f'{out_no}-R01', f'{out_no}-R02'}
    assert models.get_material(fg)['stock_qty'] == pytest.approx(5.0)
    assert _lot_qty(r1, _sub_wh(sid)['id']) == pytest.approx(0.0)
    assert _lot_qty(r2, _sub_wh(sid)['id']) == pytest.approx(0.0)
    mats_end = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    assert mats_end[r1]['loss_qty'] == pytest.approx(0.0, abs=1e-9)
    assert mats_end[r2]['loss_qty'] == pytest.approx(0.0, abs=1e-9)

    receipts = models.get_outsourcing_receipts(out_id)
    assert len(receipts) == 2 and {r['qty'] for r in receipts} == {2.0, 3.0}
    assert {r['lot_no'] for r in receipts} == {f'{out_no}-R01', f'{out_no}-R02'}
    moves = models.get_outsourcing_moves(out_id)
    assert {m['move_type'] for m in moves} == {'委外发料', '委外入库', '委外耗用'}
    assert len([m for m in moves if m['move_type'] == '委外发料']) == 6  # 首次 1 物料 + 第二次 2 物料，各主出/外入
    assert len([m for m in moves if m['move_type'] == '委外耗用']) == 4  # 2 物料 × 2 次收货

    page = client.get(f'/outsourcing/{out_id}').get_data(as_text=True)
    assert out_no in page and '已完工' in page and '首批完工' in page
    list_html = client.get('/outsourcing?search=' + out_no).get_data(as_text=True)
    assert out_no in list_html and '已完工' in list_html

    conn = models.get_connection()
    actions = {r[0] for r in conn.execute(
        "SELECT action FROM audit_log WHERE entity_type='outsourcing_order' AND entity_id=?",
        (out_id,))}
    conn.close()
    assert {'create', 'issue', 'receive'} <= actions
```

- [ ] **Step 2: 运行验收测试**

Run: `venv/bin/python -m pytest tests/test_phase4_acceptance.py -v`
Expected: PASS（若失败，定位真实问题按 TDD 修复，不得削弱断言）。

- [ ] **Step 3: 全量验证**

Run: `venv/bin/python -m pytest -q`
Expected: 全部 passed（至少既有 155 + 新增测试）。
Run: `venv/bin/python -c "import app, models; print('ok')"`
Expected: 输出 `ok`。

- [ ] **Step 4: Commit**

```bash
git add tests/test_phase4_acceptance.py
git commit -m "test: phase 4 outsourcing acceptance"
```

---

## 计划自检

- **Spec coverage**：§3.6 schema（Task 1）、建单展开含损耗与默认最近供应商（Task 1/4）、部分/全部发料、外协仓、预留隔离（Task 2）、多次完工入库/标准耗用/`loss_qty`/主仓成品批次/完工状态/可追溯流水（Task 3）、取消余料前置条件与状态限制（Task 1/3）、路由 `/outsourcing`、`/outsourcing/new`、详情、发料/收货/取消、中文模板/CSRF/导航（Task 4）、端到端验收与全量测试（Task 5）。§3.8 角色保持（仅 login_required）、§3.9 审计（建单/发料/收货/取消）、§7 阶段 4 验收覆盖。
- **Step scan**：每个 Task 均有 RED 测试、实现接口/步骤、GREEN 命令、独立 commit；失败测试断言具体行为与中文错误文案；不包含未定义占位（除任务依赖前后接口已在 Files/Interfaces 声明）。
- **Type consistency**：`create_outsourcing_order`/`issue_outsourcing_materials`/`receive_outsourcing_order`/`cancel_outsourcing_order` 的参数顺序与调用方一致；`expand_product_bom_on_conn` 由 `products.__all__` 导出，`models.outsourcing` 直接导入；`get_outsourcing_order` 返回键与模板/路由使用一致；`issue_outsourcing_materials` 返回 `issued` 字典键为 material 行 id；`receive_outsourcing_order` 返回键与路由 flash 使用一致。
- **Review Focus**：五类风险分别映射到 Task 2、3、4 的测试（原子回滚、预留刷新、批次耗用与损耗、取消拦截、非法输入/路由健壮性）与 `tests/test_security.py` 的模板 CSRF 扫描。
- **Proportion**：计划聚焦接口、精确文案、关键算法约束与失败/通过测试，不转录全部实现代码；实现细节（SQL 绑定、辅助解析）留给执行者按既有模式完成。
