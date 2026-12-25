# Phase 2: 订单与需求（客户 / 销售订单 / 净额展开 / 齐套）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在现有 Flask + SQLite 应用中实现客户、销售订单/订单行、订单确认时的 BOM 净额展开与批次预留、实时齐套/缺口查询、计划页，以及确认前可改单/取消释放。

**Architecture:** 沿用同一应用与 `models/` 包：新增 `customer` / `sales_order` / `sales_order_line` / `demand` / `reservation` 表（schema v3）；`models/customers.py` 管客户；`models/orders.py` 管订单 CRUD、状态流转和视图组合；`models/demand.py` 管净额展开、批次预留、齐套与缺口计算，不依赖 routes。路由 `routes/customers.py`、`routes/orders.py`、`routes/planning.py` 仅做表单解析、权限与渲染；所有路由沿用 `login_required`（无新角色），模板继承 `base.html` 并使用中文 Bootstrap 5 文案。

**Tech Stack:** Flask 3.1, SQLite (WAL), Jinja2, Bootstrap 5, pytest, openpyxl (仅已有库存/采购依赖).

**Spec:** `docs/superpowers/specs/2026-12-25-order-production-integration-design.md`（§3.3、§3.5 在途提示、§3.8、§3.9、§4、§5、§7 阶段 2、§9）

## Global Constraints

- 同一 Flask 应用 + SQLite；所有跨表写操作必须在单个 `models.transaction()`（`BEGIN IMMEDIATE`）内完成，异常整体回滚。
- `part.stock_qty` 仅由库存原语维护；本期不新增直接写 `stock_qty` 的入口；预留只引用主仓（`warehouse.type='main'`）的 `stock_lot`。
- DDL 幂等（`CREATE TABLE/INDEX IF NOT EXISTS`）；新增 schema 版本 3；旧库启动 `init_db()` 自动升级且可重复执行。
- v1 无质检、无单位换算、无委外加工费；角色保持 `admin` / `approver` / `user`，本期路由按 spec §5 使用登录即可（`login_required`），不新增 `roles_required`。
- 金额/数量为有限浮点数；拒绝 `bool`、`None`、空白、NaN、Inf；数量必须 `> 0`，单价必须 `>= 0`（允许 0）。
- 订单号使用现有 `models.sequence.next_document_number(conn, 'sales_order', 'SO')`，格式 `SO-YYYYMMDD-NNN`，取号在同一事务内。
- 齐套状态每次读取实时计算，不落库；`sales_order_line.status` 在确认后保持默认 `待齐套`（后续阶段进入生产中/发货才由对应流程更新）。
- 在途 PO 只作为提示（`expected_at` 非空且 `expected_at <= demand.required_date`，`required_date` 为空不提示），绝不写 `reservation`、不减少缺口。
- 所有新增 POST 表单必须含 `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`；模板输出默认转义，禁止 `|safe`。错误提示用中文 `flash(..., 'error')` 或 `ValueError` 中文文案。
- 每个 Task 独立 commit；测试命令 `venv/bin/python -m pytest ...`（全量 `-q`）；不修改无关模块，不引入新依赖。

## Review Focus

1. **数量/单价格式与原子性**：NaN/Inf/负数/0/布尔/非数字文本/缺行 → 抛中文 `ValueError` 或 flash；订单/订单行/需求/预留不得出现半成品（事务回滚保留旧订单状态与旧预留）。测试：Task 2 `test_order_validation_is_atomic`，Task 4 回滚测试。
2. **预留独占与幂等**：多订单共享同一主仓批次、反复确认/改单/取消/库存补入时，绝不超占批次可用量（`批次数量 − active 预留`）；旧需求/预留被清理，库存刷新只填真实缺口且重复调用不重复预留；非主仓库存不参与。测试：Task 3 净额测试、Task 4 `refresh_demand_reservations` 幂等与取消释放测试。
3. **BOM 边界与确认冻结**：确认时按 `product_bom_line` 递归，每层乘 `(1+loss_rate)`；循环、超过 20 层、无效 BOM 必须在确认事务内拒绝且订单仍为草稿；确认后修改产品 BOM 不影响既有 `demand`。测试：Task 3 循环/超深/冻结测试、Task 6 验收。
4. **生命周期重复/非法调用**：重复确认、重复取消、对生产中/已完成订单改单/取消、不存在的 ID、超 64 位整数 ID → 中文错误且无状态变更、无 500；`update_sales_order` 在已确认订单上重算失败必须回滚旧预留与旧行。测试：Task 4 生命周期测试 + Task 5 路由测试。
5. **页面与表单契约**：所有新 POST 表单含 CSRF；缺少客户/产品、空行、超长/恶意文本、无缺口订单进入计划页均能正常渲染（转义、无 500）；详情页显示订单状态、行、需求与齐套徽标。测试：Task 5 路由测试 + `tests/test_security.py` 模板扫描，Task 6 验收。

---

### Task 1: Phase 2 schema 与客户模型

**Files:**
- Modify: `models/schema.py`（文末新增 `init_phase2_schema`）
- Modify: `models/core.py`（顶部导入 `init_phase2_schema`；`init_db()` 在 `init_phase1_schema(conn)` 后调用）
- Modify: `models/__init__.py`（导出 `init_phase2_schema`；后续任务再导入新模型）
- Create: `models/customers.py`
- Test: `tests/test_customers.py`

**Interfaces:**
- Consumes: 现有 `models.db.get_connection`、`models.schema`、`models.core.init_db`。
- Produces:
  - `models.schema.init_phase2_schema(conn) -> None`
  - `models.customers.get_customers(search: str = '', active_only: bool = False) -> list[dict]`
  - `models.customers.get_customer(customer_id: int) -> dict | None`
  - `models.customers.create_customer(name, contact_person='', phone='', email='', address='', payment_terms='', notes='') -> int`
  - `models.customers.update_customer(customer_id, name, contact_person='', phone='', email='', address='', payment_terms='', notes='') -> None`
  - 表结构严格按 spec §3.3：`customer`、`sales_order`、`sales_order_line`、`demand`、`reservation`（含 spec 中 FK 与 `ON DELETE CASCADE`）；额外建索引：
    - `idx_so_customer ON sales_order(customer_id)`、`idx_sol_order ON sales_order_line(order_id)`、`idx_demand_order ON demand(order_id)`、`idx_demand_line ON demand(order_line_id)`、`idx_demand_part ON demand(part_id)`、`idx_resv_demand ON reservation(demand_id)`、`idx_resv_lot ON reservation(lot_id)`。
  - `schema_version` 插入 or ignore `3`。

- [ ] **Step 1: 写失败测试** `tests/test_customers.py`

```python
import pytest
import models


def test_phase2_schema_tables_version_and_idempotent_upgrade(app):
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ('customer', 'sales_order', 'sales_order_line', 'demand', 'reservation'):
        assert table in tables
    assert 3 in {r[0] for r in conn.execute('SELECT version FROM schema_version')}
    # 模拟从 Phase 1 库升级：删除 Phase 2 表与 version 3，再跑 init_db
    for table in ('reservation', 'demand', 'sales_order_line', 'sales_order', 'customer'):
        conn.execute(f'DROP TABLE {table}')
    conn.execute('DELETE FROM schema_version WHERE version = 3')
    conn.commit()
    conn.close()
    models.init_db()
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ('customer', 'sales_order', 'sales_order_line', 'demand', 'reservation'):
        assert table in tables
    assert 3 in {r[0] for r in conn.execute('SELECT version FROM schema_version')}
    conn.close()
    models.init_db()  # 幂等重复启动


def test_customer_crud_search_and_validation(app):
    cid = models.create_customer('客户甲', contact_person='张三', phone='123')
    assert models.get_customer(cid)['name'] == '客户甲'
    assert models.get_customer(cid)['contact_person'] == '张三'
    with pytest.raises(ValueError, match='客户名称不能为空'):
        models.create_customer('   ')
    with pytest.raises(ValueError, match='客户名称已存在'):
        models.create_customer('客户甲')
    models.create_customer('客户乙')
    assert [c['name'] for c in models.get_customers(search='甲')] == ['客户甲']
    models.update_customer(cid, '客户甲改', contact_person='李四', phone='456',
                           email='a@b.com', address='上海', payment_terms='月结30天', notes='重点')
    updated = models.get_customer(cid)
    assert updated['name'] == '客户甲改' and updated['phone'] == '456'
    assert updated['payment_terms'] == '月结30天'
    with pytest.raises(ValueError, match='客户不存在'):
        models.update_customer(9999, 'X')
    with pytest.raises(ValueError, match='客户名称已存在'):
        models.update_customer(cid, '客户乙')
```

- [ ] **Step 2: 跑测试确认失败**

Run: `venv/bin/python -m pytest tests/test_customers.py -v`
Expected: FAIL（`init_phase2_schema`/`create_customer` 不存在或表缺失）

- [ ] **Step 3: 实现**
  - `models/schema.py` 新增 `init_phase2_schema(conn)`：按 spec §3.3 建 5 张表（列名、默认值、FK 完全一致，`reservation.demand_id` FK `ON DELETE CASCADE`、`sales_order_line.order_id` FK `ON DELETE CASCADE`、`demand.order_id/order_line_id` FK `ON DELETE CASCADE`）、索引、`INSERT OR IGNORE INTO schema_version (version) VALUES (3)`。
  - `models/core.py` 顶部从 `.schema` 导入它；`init_db()` 中 `init_phase1_schema(conn)` 后调用 `init_phase2_schema(conn)`，仍在同一 `conn.commit()` 之前。
  - `models/__init__.py`：导出 `init_phase2_schema`，并 `from .customers import *`（`customers.py` 定义 `__all__`）。ID 参数不在 SQLite 有符号 64 位范围时，查询返回 `None`/空列表，更新抛 `ValueError('客户不存在')`。
  - `create_customer`/`update_customer`：`name.strip()` 为空抛 `ValueError('客户名称不能为空')`；重名（含改名为他人已有名称）抛 `ValueError('客户名称已存在')`；`get_customers(search)` 按 `name/contact_person/phone/email` 模糊匹配（LIKE `%search%`），`id DESC`；`active_only=True` 时加 `is_active = 1`。

- [ ] **Step 4: 跑测试确认通过**

Run: `venv/bin/python -m pytest tests/test_customers.py -v`
Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add models/schema.py models/core.py models/__init__.py models/customers.py tests/test_customers.py
git commit -m "feat: add phase 2 sales schema and customer models"
```

---

### Task 2: 销售订单 CRUD（草稿创建 / 查询）

**Files:**
- Create: `models/orders.py`
- Modify: `models/__init__.py`（`from .orders import *`）
- Test: `tests/test_orders_models.py`

**Interfaces:**
- Consumes: Task 1 的 5 张表、`models.transaction`、`models.sequence.next_document_number`、`models.audit.log_audit`、`models.products.PRODUCT_ITEM_TYPES`。
- Produces:
  - 模块常量 `SALES_ORDER_STATUSES = ['草稿','已确认','生产中','部分发货','已完成','已取消']`、`LINE_KITTING_STATUSES = ['待齐套','部分齐套','已齐套']`。
  - `models.orders.create_sales_order(customer_id, lines, customer_po_no='', order_date='', due_date='', notes='', created_by=None) -> tuple[int, str]`
  - `models.orders.get_sales_orders(status: str | None = None, customer_id: int | None = None, search: str = '') -> list[dict]`
  - `models.orders.get_sales_order(order_id: int) -> dict | None`
  - `models.orders.get_sales_order_lines(order_id: int) -> list[dict]`
  - `lines` 元素：`{'product_part_id': <int|str>, 'qty': <number|str>, 'unit_price': <number|str|空>, 'due_date': str, 'notes': str}`；`unit_price` 缺省/空串按 `0.0`。
  - 校验文案：客户不存在 → `'客户不存在'`；空行列表 → `'订单至少需要一行产品'`；产品不存在/非成品半成品 → `f'第 {n} 行：产品不存在或不是成品/半成品'`；数量非法/非有限/<=0 → `f'第 {n} 行：数量必须大于0'`；单价格式非法/非有限 → `f'第 {n} 行：单价格式错误'`；负数单价 → `f'第 {n} 行：单价不能为负数'`。
  - 新建订单状态 `草稿`；`order_date` 空白时取 `date.today().isoformat()`；行 `shipped_qty=0.0`、`status='待齐套'`、`amount = qty * unit_price`。
  - `get_sales_orders` 每行额外含 `customer_name`、`line_count`、`order_amount`，`id DESC`；`search` 模糊匹配 `order_no/customer_po_no/customer.name`；`status`/`customer_id` 精确过滤。
  - `get_sales_order` 额外含 `customer_name`；`get_sales_order_lines` join `part` 返回 `id, order_id, product_part_id, qty, unit_price, amount, due_date, shipped_qty, status, notes, internal_pn, part_number, description, unit, item_type`，`ORDER BY id`。
  - `log_audit(conn, created_by, 'sales_order', order_id, 'create', {'order_no': ..., 'line_count': ..., 'total_amount': ...})`。

- [ ] **Step 1: 写失败测试** `tests/test_orders_models.py`

```python
from datetime import date
import pytest
import models


def _product(make_part, pn='P-FG'):
    return make_part(pn, item_type='成品', unit='PCS')


def test_create_and_query_draft_order(app, make_part):
    pid = _product(make_part)
    cid = models.create_customer('客户A')
    oid, no = models.create_sales_order(cid, [
        {'product_part_id': pid, 'qty': 2, 'unit_price': 10.5},
        {'product_part_id': pid, 'qty': 1, 'unit_price': 3},
    ], customer_po_no='CP-001', due_date='2026-12-31', created_by=7)
    assert no.startswith('SO-') and no.endswith('-001')
    order = models.get_sales_order(oid)
    assert order['status'] == '草稿' and order['customer_name'] == '客户A'
    assert order['order_no'] == no and order['customer_po_no'] == 'CP-001'
    assert order['order_date'] == date.today().isoformat()
    lines = models.get_sales_order_lines(oid)
    assert [l['product_part_id'] for l in lines] == [pid, pid]
    assert [l['qty'] for l in lines] == [2.0, 1.0]
    assert [l['amount'] for l in lines] == [21.0, 3.0]
    assert {l['status'] for l in lines} == {'待齐套'}
    assert lines[0]['part_number'] == 'P-FG' and lines[0]['item_type'] == '成品'
    listed = models.get_sales_orders(search='CP-001')
    assert len(listed) == 1 and listed[0]['id'] == oid
    assert listed[0]['line_count'] == 2 and listed[0]['order_amount'] == 24.0
    assert models.get_sales_orders(status='已确认') == []
    assert models.get_sales_orders(customer_id=cid + 1) == []
    assert 'SO-' in no
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='sales_order' AND action='create'").fetchone()[0] == 1
    conn.close()


def test_order_validation_is_atomic(app, make_part):
    pid = _product(make_part)
    raw = make_part('RAW-1')
    cid = models.create_customer('客户A')
    with pytest.raises(ValueError, match='订单至少需要一行产品'):
        models.create_sales_order(cid, [])
    with pytest.raises(ValueError, match='客户不存在'):
        models.create_sales_order(9999, [{'product_part_id': pid, 'qty': 1}])
    for bad_qty in (0, -1, float('nan'), float('inf'), float('-inf'), 'abc', True, None):
        with pytest.raises(ValueError, match='第 1 行：数量必须大于0'):
            models.create_sales_order(cid, [{'product_part_id': pid, 'qty': bad_qty}])
    with pytest.raises(ValueError, match='第 1 行：产品不存在或不是成品/半成品'):
        models.create_sales_order(cid, [{'product_part_id': raw, 'qty': 1}])
    with pytest.raises(ValueError, match='第 1 行：产品不存在或不是成品/半成品'):
        models.create_sales_order(cid, [{'product_part_id': 9999, 'qty': 1}])
    for bad_price in ('abc', 'nan', 'inf', True):
        with pytest.raises(ValueError, match='第 1 行：单价格式错误'):
            models.create_sales_order(cid, [{'product_part_id': pid, 'qty': 1, 'unit_price': bad_price}])
    with pytest.raises(ValueError, match='第 1 行：单价不能为负数'):
        models.create_sales_order(cid, [{'product_part_id': pid, 'qty': 1, 'unit_price': -0.1}])
    assert models.get_sales_orders() == []
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM sales_order_line').fetchone()[0] == 0
    conn.close()
```

- [ ] **Step 2: 跑测试确认失败**

Run: `venv/bin/python -m pytest tests/test_orders_models.py -v`
Expected: FAIL（缺少模型/函数）

- [ ] **Step 3: 实现 `models/orders.py`**
  - 顶部 `from .db import get_connection, transaction`、`from .sequence import next_document_number`、`from .audit import log_audit`、`from .products import PRODUCT_ITEM_TYPES`，定义 `__all__`。
  - 公共编号/数值 helper：ID 必须在 `-(2**63)..2**63-1`；`_parse_finite_number(value, error)` 拒绝 `bool`/`None`/空白/非数字/NaN/Inf；`_parse_order_lines(conn, lines) -> list[dict]` 做上述逐行校验与金额计算（`product_part_id` 可转 int；用 `SELECT id, item_type FROM part WHERE id=?` 判断产品，只接受 `item_type in PRODUCT_ITEM_TYPES`；`due_date`/`notes` 取 strip 后字符串）。
  - `create_sales_order`：单事务，先校验客户（含 id 合法）、空行列表、解析全部行（任意失败不写入），再 `next_document_number(conn, 'sales_order', 'SO')`，插入 `sales_order` 与所有 `sales_order_line`，写审计，返回 `(order_id, order_no)`。
  - 查询函数：单连接、关闭；`get_sales_orders` 用相关子查询算 `line_count`/`order_amount`，join customer 取 `customer_name`；`get_sales_order` 返回 `customer_name` 且超出 ID 范围返回 `None`；`get_sales_order_lines` join part，不存在的订单返回 `[]`。
  - `models/__init__.py`：`from .orders import *`（放在 `.customers` / `.demand` 之后避免循环；本任务无 demand 导入）。

- [ ] **Step 4: 跑测试确认通过**

Run: `venv/bin/python -m pytest tests/test_orders_models.py -v`
Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add models/orders.py models/__init__.py tests/test_orders_models.py
git commit -m "feat: sales order draft CRUD models"
```

---

### Task 3: 需求净额展开、确认订单、实时齐套与缺口

**Files:**
- Create: `models/demand.py`
- Modify: `models/orders.py`（追加 `confirm_sales_order`、`get_sales_order_view`）
- Modify: `models/__init__.py`（导入 demand 导出；确保 `.demand` 在 `.orders` 之前加载）
- Test: `tests/test_order_confirm_kitting.py`

**Interfaces:**
- Consumes: `models.products.PRODUCT_ITEM_TYPES`、`models.db.transaction`、Task 1 表、Task 2 的订单查询/行校验函数。
- Produces（`models/demand.py`，`__all__` 导出公开项；连接参数型 helper 在文档中注明需调用方连接）：
  - `create_order_demands(conn, order_id: int) -> dict` — 需在调用方 `BEGIN IMMEDIATE` 事务内；读取订单/全部行/产品 BOM，执行净额展开并写 `demand`/`reservation`；返回 `{'demand_count': int, 'reservation_count': int}`。
  - `get_order_demands(order_id: int) -> list[dict]` — 每行含 `id, order_id, order_line_id, part_id, qty, fulfilled_qty, reserved_qty, open_qty, required_date, level, path, created_at, internal_pn, part_number, description, unit, item_type`；`reserved_qty = SUM(reservation.qty WHERE status='active')`，`open_qty = max(0, qty - fulfilled_qty - reserved_qty)`；按 `order_line_id, level, id` 排序。
  - `summarize_kitting(demand_rows: list[dict]) -> dict` — 返回 `{'kitting_status','required_qty','covered_qty','gap_qty'}`。
  - `get_shortages(order_id: int | None = None) -> list[dict]` — 仅已确认订单且 `open_qty > 1e-9` 的 demand；字段：`demand_id, order_id, order_no, customer_id, customer_name, order_line_id, product_part_id, product_internal_pn, product_part_number, product_description, part_id, internal_pn, part_number, description, unit, item_type, level, path, required_date, required_qty, fulfilled_qty, reserved_qty, gap_qty, in_transit_qty, suggested_qty`；`suggested_qty = gap_qty`。
  - `models/orders.confirm_sales_order(order_id: int, user_id: int | None = None) -> dict` — 仅 `草稿` 可确认；事务内调用 `create_order_demands`、置 `已确认`、`updated_at`，写审计 `action='confirm'`、`detail={'demand_count','reservation_count'}`；返回 `{'status': '已确认', 'demand_count': int, 'reservation_count': int}`。
  - `models/orders.get_sales_order_view(order_id: int) -> dict | None` — 返回 `{'order': order_dict, 'lines': [line+ {'kitting_status','required_qty','covered_qty','gap_qty'}], 'demands': [...], 'kitting': summarize_kitting(all_demands), 'order_amount': float}`；订单不存在返回 `None`。
- 净额算法（必须逐字实现 spec §3.3）：
  1. 从订单行产品开始 `need = line.qty`、`level = 0`、`path = 产品 part_number（空则 internal_pn）`，维护 `path_part_ids`。
  2. `available = 主仓所有批次 qty 之和 − 该物料所有 active 预留`（逐批次扣除 active 预留后取可用量）；`covered = min(need, available)`。
  3. `covered > 1e-9` 时新建一条 demand（`qty=covered, fulfilled_qty=0, level, path, required_date`），再为该 demand 按批次 `(received_at, id)` 写入 `reservation(status='active', qty)` 直到覆盖 `covered`。
  4. `remaining = need - covered`；`remaining > 1e-9` 时：
     - 该物料有 `product_bom_line`：对每个子件按 `(sort_order, id)` 递归，`child_need = remaining * line.qty * (1 + line.loss_rate)`；`child_part_id in path_part_ids` → `ValueError('BOM 存在循环引用')`；`level + 1 > 20` → `ValueError('BOM 层级超过 20 层')`；路径追加子件 `part_number`（空则 internal_pn）。
     - 无 BOM（叶子）：新建一条 demand（`qty=remaining`，不建预留），即缺口。
  5. `required_date = line.due_date or order.due_date or ''`；`path` 用 `' > '` 连接。
  6. 预留只从主仓（join `warehouse.type='main'`）且有可用量的 `stock_lot` 取；同一批次 `预留量 = min(批次余量, 尚需)`；不直接从 `part.stock_qty` 扣减或修改。
- `summarize_kitting` 规则：无 demand → `待齐套`；`gap = sum(open_qty)`，`covered = sum(qty - open_qty)`；`gap <= 1e-9` → `已齐套`；`covered <= 1e-9` → `待齐套`；否则 `部分齐套`。
- `get_shortages` 的在途提示查询：`purchase_order_item i JOIN purchase_order po`，`i.material_id = demand.part_id`，`po.status IN ('已下单','部分到货')`，`po.expected_at` 非空且 `demand.required_date` 非空且 `po.expected_at <= demand.required_date`，累加 `max(0, i.quantity - i.received_qty)`；不写预留、不减 `gap_qty`。

- [ ] **Step 1: 写失败测试** `tests/test_order_confirm_kitting.py`

```python
import pytest
import models
from models import transaction


def _stock(part_id, qty, lot_no='L1'):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def _fg_with_leaf(make_part):
    fg = make_part('FG-1', item_type='成品')
    sub = make_part('SUB-1', item_type='半成品')
    r1 = make_part('R-1')
    r2 = make_part('R-2')
    models.add_product_bom_line(fg, 'SUB-1', qty=1)
    models.add_product_bom_line(fg, 'R-2', qty=0.5)
    models.add_product_bom_line(sub, 'R-1', qty=2, loss_rate=0.1)  # per FG 2.2
    return fg, sub, r1, r2


def test_confirm_expands_net_demand_and_reservations(app, make_part):
    fg, sub, r1, r2 = _fg_with_leaf(make_part)
    _stock(r1, 3)
    cid = models.create_customer('客户A')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 100},
    ], due_date='2026-12-31')
    result = models.confirm_sales_order(oid, user_id=1)
    assert result['status'] == '已确认' and result['demand_count'] == 3
    assert models.get_sales_order(oid)['status'] == '已确认'
    demands = models.get_order_demands(oid)
    r1_rows = [d for d in demands if d['part_id'] == r1]
    assert sum(d['qty'] for d in r1_rows) == pytest.approx(11.0)  # 5 * 2 * 1.1
    assert sum(d['reserved_qty'] for d in r1_rows) == pytest.approx(3.0)
    assert sum(d['open_qty'] for d in r1_rows) == pytest.approx(8.0)
    r2_rows = [d for d in demands if d['part_id'] == r2]
    assert sum(d['qty'] for d in r2_rows) == pytest.approx(2.5)
    assert sum(d['reserved_qty'] for d in r2_rows) == 0.0
    assert not [d for d in demands if d['part_id'] == sub]
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM reservation WHERE status='active'").fetchone()[0] == 1
    assert conn.execute("SELECT qty FROM reservation WHERE status='active'").fetchone()[0] == pytest.approx(3.0)
    conn.close()
    view = models.get_sales_order_view(oid)
    line = view['lines'][0]
    assert line['kitting_status'] == '部分齐套'
    assert line['gap_qty'] == pytest.approx(10.5)
    shortages = models.get_shortages(oid)
    assert {s['part_id'] for s in shortages} == {r1, r2}
    r1_s = next(s for s in shortages if s['part_id'] == r1)
    assert r1_s['gap_qty'] == pytest.approx(8.0)
    assert r1_s['suggested_qty'] == pytest.approx(8.0)


def test_confirm_consumes_finished_stock_before_expanding_children(app, make_part):
    fg, sub, r1, r2 = _fg_with_leaf(make_part)
    _stock(fg, 4)
    cid = models.create_customer('客户A')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 5}], due_date='2026-12-31')
    models.confirm_sales_order(oid, user_id=1)
    demands = models.get_order_demands(oid)
    fg_rows = [d for d in demands if d['part_id'] == fg]
    assert len(fg_rows) == 1 and fg_rows[0]['qty'] == pytest.approx(4.0)
    assert fg_rows[0]['reserved_qty'] == pytest.approx(4.0)
    # 剩余 1 套展开：R1=2.2, R2=0.5
    assert sum(d['qty'] for d in demands if d['part_id'] == r1) == pytest.approx(2.2)
    assert sum(d['qty'] for d in demands if d['part_id'] == r2) == pytest.approx(0.5)


def test_confirm_rejects_cycle_and_depth_atomically(app, make_part):
    fg = make_part('FG-C', item_type='成品')
    sub = make_part('SUB-C', item_type='半成品')
    models.add_product_bom_line(fg, 'SUB-C', qty=1)
    conn = models.get_connection()
    conn.execute('INSERT INTO product_bom_line (product_part_id, child_part_id, qty) VALUES (?, ?, 1)',
                 (sub, fg))
    conn.commit()
    conn.close()
    cid = models.create_customer('客户A')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 1}])
    with pytest.raises(ValueError, match='循环引用'):
        models.confirm_sales_order(oid, user_id=1)
    assert models.get_sales_order(oid)['status'] == '草稿'
    assert models.get_order_demands(oid) == []

    # 21 层边链：part0 -> part1 -> ... -> part21，深度 21 应拒绝
    parts = [make_part(f'D{i}', item_type='成品' if i == 0 else '原材料') for i in range(22)]
    conn = models.get_connection()
    for i in range(21):
        conn.execute('INSERT INTO product_bom_line (product_part_id, child_part_id, qty) VALUES (?, ?, 1)',
                     (parts[i], parts[i + 1]))
    conn.commit()
    conn.close()
    oid2, _ = models.create_sales_order(cid, [{'product_part_id': parts[0], 'qty': 1}])
    with pytest.raises(ValueError, match='超过 20 层'):
        models.confirm_sales_order(oid2, user_id=1)
    assert models.get_sales_order(oid2)['status'] == '草稿'
    assert models.get_order_demands(oid2) == []


def test_confirm_is_frozen_after_bom_change_and_only_draft_confirms(app, make_part):
    fg = make_part('FG-F', item_type='成品')
    r1 = make_part('R-F1')
    r2 = make_part('R-F2')
    models.add_product_bom_line(fg, 'R-F1', qty=2)
    cid = models.create_customer('客户A')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 3}])
    models.confirm_sales_order(oid, user_id=1)
    with pytest.raises(ValueError, match='不可确认'):
        models.confirm_sales_order(oid, user_id=1)
    models.add_product_bom_line(fg, 'R-F2', qty=5)  # 确认后改 BOM
    demands = models.get_order_demands(oid)
    assert {d['part_id'] for d in demands} == {r1}
    assert sum(d['qty'] for d in demands) == pytest.approx(6.0)


def test_in_transit_po_is_hint_only(app, make_part, make_supplier):
    fg = make_part('FG-T', item_type='成品')
    r1 = make_part('R-T1')
    models.add_product_bom_line(fg, 'R-T1', qty=1)
    cid = models.create_customer('客户A')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 5}], due_date='2026-12-31')
    models.confirm_sales_order(oid, user_id=1)
    sid = make_supplier('供应商A')
    po_id, _ = models.create_po(sid, None, [
        {'part_number': 'R-T1', 'quantity': 4, 'unit_price': 1},
    ], expected_at='2026-12-15')
    models.approve_po(po_id, 1)
    shortages = models.get_shortages(oid)
    assert len(shortages) == 1
    assert shortages[0]['gap_qty'] == pytest.approx(5.0)
    assert shortages[0]['in_transit_qty'] == pytest.approx(4.0)
    assert shortages[0]['suggested_qty'] == pytest.approx(5.0)
    assert models.get_order_demands(oid)[0]['reserved_qty'] == 0.0
```

- [ ] **Step 2: 跑测试确认失败**

Run: `venv/bin/python -m pytest tests/test_order_confirm_kitting.py -v`
Expected: FAIL（`confirm_sales_order`/`get_order_demands` 等缺失）

- [ ] **Step 3: 实现 `models/demand.py` 与 `models/orders.py` 补充**
  - `models/demand.py`：按 Interfaces 实现 helper：ID 范围检查；`_main_lot_availability(conn, part_id)` 返回 `(lot_id, qty)` 列表（`warehouse.type='main'` 且 `qty > 0`，按 `received_at, id`；每批次余量 = `lot.qty - COALESCE(SUM(active reservation.qty), 0)`，仅保留 `> 1e-9`）；`_insert_demand(conn, ...)`；`_reserve_for_demand(conn, demand_id, part_id, qty)`；递归 `_net_part(conn, order_id, order_line_id, part_id, need, level, path, path_ids, required_date, counters)`；`create_order_demands(conn, order_id)` 可先确认订单存在且行非空，但状态门禁由 `orders.confirm_sales_order` 执行（重确认时也复用）；仅做写入。
  - `get_order_demands`、`get_shortages`、`summarize_kitting` 按 Interfaces；`required_date` 比较使用字符串（ISO `YYYY-MM-DD`），`expected_at` 为空不提示；查询都处理超出 64 位 ID（返回空/None，不抛 OverflowError）。
  - `models/orders.py` 追加 `confirm_sales_order`：`with transaction() as conn:` 查询订单，不存在 `ValueError('订单不存在')`，状态不是 `草稿` → `ValueError(f'当前状态 {status} 不可确认')`；查询订单行，若无行 `ValueError('订单至少需要一行产品')`（正常不会发生）；调用 `create_order_demands(conn, order_id)`；`UPDATE sales_order SET status='已确认', updated_at=...`；`log_audit`；返回结果。异常由 `with` 回滚。
  - `get_sales_order_view`：单连接查询订单/行（join part），调用 `get_order_demands` 取需求；按 `order_line_id` 分组用 `summarize_kitting` 给每行注入字段；订单整体 `kitting = summarize_kitting(demands)`；`order_amount = sum(line['amount'])`；超出/不存在返回 `None`。
  - `models/__init__.py`：`from .demand import *` 放在 `from .orders import *` 之前（`orders.py` 顶部可从 `.demand` 导入 helper）；检查既有测试不回归（`models/__init__.py` 顶层导入不产生循环）。

- [ ] **Step 4: 跑测试确认通过**

Run: `venv/bin/python -m pytest tests/test_order_confirm_kitting.py -v`
Expected: 5 passed

- [ ] **Step 5: Commit**

```bash
git add models/demand.py models/orders.py models/__init__.py tests/test_order_confirm_kitting.py
git commit -m "feat: sales order confirm, net demand expansion and kitting"
```

---

### Task 4: 订单改单/取消、重新展开、预留刷新与库存变动联动

**Files:**
- Modify: `models/orders.py`（追加 `update_sales_order`、`cancel_sales_order`）
- Modify: `models/demand.py`（追加 `refresh_demand_reservations(conn) -> float`）
- Modify: `models/__init__.py`（若需要导出新函数，`orders.__all__`/`demand.__all__` 已含）
- Modify: `routes/inventory.py`（`adjust_stock` 事务内、库存变动后调用 `models.refresh_demand_reservations(conn)`）
- Test: `tests/test_order_lifecycle.py`

**Interfaces:**
- Consumes: Task 3 `create_order_demands`、`get_order_demands`、`summarize_kitting`，Task 2 行校验 helper。
- Produces:
  - `models.orders.update_sales_order(order_id, customer_id, lines, customer_po_no='', order_date='', due_date='', notes='', user_id=None) -> dict` — 允许 `草稿` 与 `已确认`；其他状态 `ValueError(f'当前状态 {status} 不可修改，请取消后新建')`；订单不存在 `'订单不存在'`。草稿：校验全部输入后更新表头、删除旧行、插入新行、写 `audit action='update'`，返回 `{'status':'草稿','demand_count':0,'reservation_count':0}`。已确认：校验全部输入后，`UPDATE reservation SET status='released'`（该订单已有 active 预留）→ `DELETE FROM demand WHERE order_id=?` → 更新表头/替换行 → 调用 `create_order_demands(conn, order_id)` 重新展开 → 写 `audit action='update_reconfirm'`（detail 含新旧 demand/预留数量与 `kitting_status`），返回 `{'status':'已确认','demand_count':int,'reservation_count':int}`。任何校验/展开异常整体回滚，旧行/旧需求/旧预留不变。
  - `models.orders.cancel_sales_order(order_id, user_id=None) -> None` — 仅 `草稿`/`已确认`，否则 `ValueError(f'当前状态 {status} 不可取消')`；不存在 `'订单不存在'`。已确认：统计并 `UPDATE reservation SET status='released' WHERE status='active' AND demand_id IN (SELECT id FROM demand WHERE order_id=?)`，再 `DELETE FROM demand WHERE order_id=?`；更新 `sales_order.status='已取消'`、`updated_at`；写 `audit action='cancel'`（detail `from_status`、`released_reservations`）。草稿直接取消。
  - `models.demand.refresh_demand_reservations(conn) -> float` — 需在调用方事务内；扫描所有 `sales_order.status IN ('已确认','生产中')` 且为叶子（`NOT EXISTS product_bom_line WHERE product_part_id = d.part_id`）且 `qty - fulfilled_qty - active_reserved > 1e-9` 的 demand，按 `required_date`（空值排后）、`order_id`、`d.id` 排序；用该物料主仓可用批次新建 active reservation（不新增 demand、不改 fulfilled），累计返回本次新增预留总量；无可用库存或再次调用返回 `0.0`。保持 `part.stock_qty` 不被修改。
  - `routes/inventory.py` `adjust_stock`：在 `with models.transaction() as conn:` 内完成库存移动后、`log_audit` 之前调用 `models.refresh_demand_reservations(conn)`（无论 `in`/`out` 均调用；只读查询+必要时写预留；任何异常走原有 `except ValueError` 回滚并 flash）。
- 订单可编辑/可取消状态在本期仅看 `sales_order.status`：`生产中`/`部分发货`/`已完成` 均拒绝；`已取消` 也拒绝重复取消。

- [ ] **Step 1: 写失败测试** `tests/test_order_lifecycle.py`

```python
import pytest
import models
from models import transaction


def _setup(make_part, qty=3):
    fg = make_part('FG-L', item_type='成品')
    leaf = make_part('R-L')
    models.add_product_bom_line(fg, 'R-L', qty=2)
    cid = models.create_customer('客户L')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': qty, 'unit_price': 10},
    ], due_date='2026-12-31')
    return fg, leaf, cid, oid


def _stock(part_id, qty, lot_no='L1'):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def _active_reserved(part_id):
    conn = models.get_connection()
    row = conn.execute('''
        SELECT COALESCE(SUM(r.qty), 0) FROM reservation r
        JOIN demand d ON d.id = r.demand_id JOIN stock_lot sl ON sl.id = r.lot_id
        WHERE d.part_id = ? AND r.status = 'active'
    ''', (part_id,)).fetchone()
    conn.close()
    return float(row[0])


def test_update_draft_and_confirmed_reconfirm(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=3)
    _stock(leaf, 4)  # need 6 -> gap 2
    models.confirm_sales_order(oid, user_id=1)
    old_ids = [d['id'] for d in models.get_order_demands(oid)]
    r = models.update_sales_order(oid, cid, [
        {'product_part_id': fg, 'qty': 1, 'unit_price': 12},
    ], user_id=1)
    assert r['status'] == '已确认' and r['demand_count'] == 1
    order = models.get_sales_order(oid)
    assert order['status'] == '已确认'
    assert models.get_sales_order_lines(oid)[0]['qty'] == 1.0
    assert models.get_sales_order_lines(oid)[0]['amount'] == 12.0
    demands = models.get_order_demands(oid)
    assert len(demands) == 1 and demands[0]['qty'] == pytest.approx(2.0)
    assert demands[0]['reserved_qty'] == pytest.approx(2.0)
    assert demands[0]['open_qty'] == pytest.approx(0.0)
    assert demands[0]['id'] not in old_ids
    assert _active_reserved(leaf) == pytest.approx(2.0)
    assert models.get_sales_order_view(oid)['lines'][0]['kitting_status'] == '已齐套'
    assert models.get_sales_order_view(oid)['kitting']['kitting_status'] == '已齐套'

    draft_id, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 2, 'unit_price': 1},
    ])
    r2 = models.update_sales_order(draft_id, cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 2},
    ], customer_po_no='D2', user_id=1)
    assert r2['status'] == '草稿' and r2['demand_count'] == 0
    assert models.get_sales_order(draft_id)['customer_po_no'] == 'D2'
    assert models.get_sales_order_lines(draft_id)[0]['amount'] == 10.0


def test_update_confirmed_rolls_back_on_invalid_input(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=3)
    _stock(leaf, 4)
    models.confirm_sales_order(oid, user_id=1)
    before_demands = models.get_order_demands(oid)
    with pytest.raises(ValueError, match='第 2 行：数量必须大于0'):
        models.update_sales_order(oid, cid, [
            {'product_part_id': fg, 'qty': 1},
            {'product_part_id': leaf, 'qty': 0},
        ], user_id=1)
    assert models.get_sales_order(oid)['status'] == '已确认'
    assert models.get_sales_order_lines(oid)[0]['qty'] == 3.0
    assert [d['id'] for d in models.get_order_demands(oid)] == [d['id'] for d in before_demands]
    assert _active_reserved(leaf) == pytest.approx(4.0)


def test_cancel_releases_and_blocks_after_production(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=3)
    _stock(leaf, 4)
    models.confirm_sales_order(oid, user_id=1)
    assert _active_reserved(leaf) == pytest.approx(4.0)
    models.cancel_sales_order(oid, user_id=1)
    assert models.get_sales_order(oid)['status'] == '已取消'
    assert models.get_order_demands(oid) == []
    assert _active_reserved(leaf) == 0.0
    # 释放后的库存可被新订单预留
    oid2, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 2}])
    models.confirm_sales_order(oid2, user_id=1)
    assert _active_reserved(leaf) == pytest.approx(4.0)
    with pytest.raises(ValueError, match='不可取消'):
        models.cancel_sales_order(oid, user_id=1)
    conn = models.get_connection()
    conn.execute("UPDATE sales_order SET status='生产中' WHERE id=?", (oid2,))
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match='不可修改'):
        models.update_sales_order(oid2, cid, [{'product_part_id': fg, 'qty': 1}])
    with pytest.raises(ValueError, match='不可取消'):
        models.cancel_sales_order(oid2, user_id=1)
    draft_id, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 1}])
    models.cancel_sales_order(draft_id, user_id=1)
    assert models.get_sales_order(draft_id)['status'] == '已取消'


def test_refresh_demand_reservations_fills_gap_idempotently(app, make_part):
    fg, leaf, cid, oid = _setup(make_part, qty=3)  # need 6, stock 0
    models.confirm_sales_order(oid, user_id=1)
    assert models.get_order_demands(oid)[0]['open_qty'] == pytest.approx(6.0)
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=4,
                        move_type='期初', lot_no='L1')
        added = models.refresh_demand_reservations(conn)
    assert added == pytest.approx(4.0)
    assert _active_reserved(leaf) == pytest.approx(4.0)
    d = models.get_order_demands(oid)[0]
    assert d['open_qty'] == pytest.approx(2.0)
    assert models.get_sales_order_view(oid)['lines'][0]['kitting_status'] == '部分齐套'
    with transaction() as conn:
        assert models.refresh_demand_reservations(conn) == pytest.approx(0.0)
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=2,
                        move_type='期初', lot_no='L2')
        assert models.refresh_demand_reservations(conn) == pytest.approx(2.0)
    assert models.get_order_demands(oid)[0]['open_qty'] == pytest.approx(0.0)
    assert models.get_sales_order_view(oid)['lines'][0]['kitting_status'] == '已齐套'


def test_stock_adjust_route_refreshes_reservations(app, client, make_part, make_user, login):
    fg, leaf, cid, oid = _setup(make_part, qty=3)
    models.confirm_sales_order(oid, user_id=1)
    make_user('tester', 'pass123', 'user')
    login('tester', 'pass123')
    wh = next(w for w in models.get_warehouses() if w['code'] == 'WH-MAIN')
    resp = client.post('/stock/adjust', data={
        'part_id': str(leaf), 'warehouse_id': str(wh['id']),
        'direction': 'in', 'qty': '4', 'notes': '到货',
    })
    assert resp.status_code == 302
    assert _active_reserved(leaf) == pytest.approx(4.0)
    assert models.get_order_demands(oid)[0]['open_qty'] == pytest.approx(2.0)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `venv/bin/python -m pytest tests/test_order_lifecycle.py -v`
Expected: FAIL（缺少 `update_sales_order` / `cancel_sales_order` / `refresh_demand_reservations`）

- [ ] **Step 3: 实现**
  - `models/orders.py`：抽出 `_validate_order_header_and_lines(conn, customer_id, lines)` 供 create/update 复用；实现 `update_sales_order` 与 `cancel_sales_order`，按 Interfaces 的顺序和错误文案；`order_date` 空白默认当天（两种状态一致）；`updated_at = datetime.now().isoformat()`；写审计使用 `log_audit` 于同一事务内；在 `__all__` 导出。已确认改单时旧预留的 `UPDATE ... released` 要在删需求前执行并统计数量，审计 detail 写入 `released_reservations`、`demand_count`、`reservation_count`、`kitting_status`（用 `get_order_demands` 后 `summarize_kitting` 在事务提交前不可另开连接读未提交；可以在连接内用同一查询或简化省略 kitting 字段，测试不依赖；若实现需 kitting，可用同 conn 的 helper 查询）。避免新开连接读取未提交数据。
  - `models/demand.py`：新增 `refresh_demand_reservations(conn)`，复用净额预留 helper `_reserve_for_demand`/`_insert_reservation`（用部分预留时返回新建预留量），按 Interfaces 查询/排序/更新，导出。
  - `routes/inventory.py`：在 `adjust_stock` 的 `with models.transaction() as conn:` 内，两个分支完成后调用 `models.refresh_demand_reservations(conn)`；不要引入 no-op 异常。
  - `models/__init__.py`：确认新函数已通过 `from .orders import *` / `from .demand import *` 暴露。

- [ ] **Step 4: 跑测试确认通过**

Run: `venv/bin/python -m pytest tests/test_order_lifecycle.py tests/test_inventory_routes.py -v`
Expected: 6 + 既有库存路由测试全部 passed

- [ ] **Step 5: Commit**

```bash
git add models/orders.py models/demand.py models/__init__.py routes/inventory.py tests/test_order_lifecycle.py
git commit -m "feat: order edit/cancel lifecycle and reservation refresh"
```

---

### Task 5: 客户 / 销售订单 / 计划页面路由与模板

**Files:**
- Create: `routes/customers.py`、`routes/orders.py`、`routes/planning.py`
- Modify: `app.py`（注册 3 个蓝图）
- Modify: `templates/base.html`（新增「销售与计划」导航下拉）
- Create templates: `templates/customer_list.html`、`customer_form.html`、`order_list.html`、`order_form.html`、`order_detail.html`、`planning.html`
- Test: `tests/test_phase2_routes.py`

**Interfaces:**
- Consumes: Task 1-4 的模型函数（`create_customer/update_customer/get_customers/get_customer`；`create_sales_order/update_sales_order/get_sales_orders/get_sales_order/get_sales_order_lines/get_sales_order_view/confirm_sales_order/cancel_sales_order`；`get_products/get_shortages/get_warehouses`）。
- Produces 路由（全部 `@login_required`）：
  - 客户蓝图 `customers_bp`（`Blueprint('customers', __name__)`）：
    - `GET /customers` → `customers.list_customers`：`search = request.args.get('search','').strip()`，渲染 `customer_list.html` 传入 `customers, search`。
    - `GET|POST /customers/new` → `customers.create_customer`：表单字段 `name, contact_person, phone, email, address, payment_terms, notes`；成功 `flash('客户已创建','success')` 302 `/customers`；`ValueError` flash + 302 `/customers/new`。
    - `GET|POST /customers/<int:customer_id>/edit` → `customers.edit_customer`：不存在 abort(404)；成功 `flash('客户已更新','success')` 302 `/customers`；`ValueError` flash + 302 当前 edit。
  - 订单蓝图 `orders_bp`（`Blueprint('orders', __name__)`）：
    - `GET /orders` → `orders.list_orders`：`status`, `customer_id`（空/非法→None）, `search`；`orders=models.get_sales_orders(...)`，传入 `orders, customers, status, customer_id, search, statuses=models.SALES_ORDER_STATUSES`；模板 `order_list.html`。
    - `GET|POST /orders/new` → `orders.new_order`：GET 传 `order=None, lines=[], customers=models.get_customers(active_only=True), products=models.get_products(), today=date.today().isoformat()`；POST 解析表单（见下）调用 `create_sales_order(..., created_by=session.get('user_id'))`；成功 flash `f'销售订单 {order_no} 已创建'` 302 `orders.order_detail`；`ValueError` flash + 302 `/orders/new`。
    - `GET /orders/<int:order_id>` → `orders.order_detail`：`view=models.get_sales_order_view(order_id)`，None → abort(404)；传 `view, order=view['order'], lines=view['lines'], demands=view['demands'], shortages=models.get_shortages(order_id=order_id)`；模板 `order_detail.html`。
    - `GET|POST /orders/<int:order_id>/edit` → `orders.edit_order`：不存在 abort(404)；GET 时若 `order['status'] not in ('草稿','已确认')` → flash `当前状态不可编辑，请取消后新建` 302 detail；GET 传 `order, lines=models.get_sales_order_lines(order_id), customers=models.get_customers(active_only=False), products=models.get_products(), today=...`；POST 解析表单调用 `update_sales_order(..., user_id=session.get('user_id'))`；成功 flash `订单已更新`（已确认时可 `订单已更新，需求已重新展开`）302 detail；`ValueError` flash + 302 当前 edit。
    - `POST /orders/<int:order_id>/confirm` → `orders.confirm_order`：订单不存在 abort(404)；调用 `confirm_sales_order(order_id, user_id=session.get('user_id'))`；成功 flash `订单已确认，需求与预留已生成`；`ValueError` flash；302 detail。
    - `POST /orders/<int:order_id>/cancel` → `orders.cancel_order`：同上；成功 flash `订单已取消`；`ValueError` flash；302 detail。
    - 表单解析 helper：头部字段 `customer_id, customer_po_no, order_date, due_date, notes`；行字段为并行数组 `product_part_id[], qty[], unit_price[], line_due_date[], line_notes[]`（`request.form.getlist`）；跳过所有对应值均为空白的整行；每个非空行构造 `{'product_part_id': raw, 'qty': raw, 'unit_price': raw or '0', 'due_date': raw, 'notes': raw}`；传给模型校验，路由不吞异常（除 `ValueError` 外不捕获）。
  - 计划蓝图 `planning_bp`（`Blueprint('planning', __name__)`）：
    - `GET /planning` → `planning.planning`：`orders=models.get_sales_orders(status='已确认')`；`views=[models.get_sales_order_view(o['id']) for o in orders]`；`shortages=models.get_shortages()`；渲染 `planning.html` 传 `views, shortages`。
  - `app.py` 在 `products_bp` 之后注册这 3 个蓝图（导入 `from routes.customers import customers_bp` 等）。
  - `templates/base.html` 在导航 `<ul class="navbar-nav me-auto">` 内（仪表盘之后）新增下拉：
    ```html
    <li class="nav-item dropdown">
      <a class="nav-link dropdown-toggle" href="#" data-bs-toggle="dropdown">
        <i class="bi bi-receipt"></i> 销售与计划
      </a>
      <ul class="dropdown-menu">
        <li><a class="dropdown-item" href="{{ url_for('customers.list_customers') }}">客户管理</a></li>
        <li><a class="dropdown-item" href="{{ url_for('orders.list_orders') }}">销售订单</a></li>
        <li><a class="dropdown-item" href="{{ url_for('planning.planning') }}">齐套与缺口</a></li>
      </ul>
    </li>
    ```
- 模板要求：
  - `customer_list.html`：搜索表单、客户表（名称/联系人/电话/邮箱/地址/账期/操作编辑）、新增按钮；POST 无。
  - `customer_form.html`：新增/编辑共用（`customer` 为 None 时 action=create，否则 update）；POST 表单含 csrf_token；所有字段 textarea/input；有返回列表链接。
  - `order_list.html`：筛选表单（GET，status 下拉用 `statuses`、customer 下拉、search 输入）；表格列：订单号链接详情、客户、客户订单号、下单日期、交期、状态 badge、行数/金额（`o.line_count`/`o.order_amount`）、创建时间；新增订单按钮。状态颜色可用 secondary/info/warning/success/dark。
  - `order_form.html`：新增/编辑共用；POST 表单含 csrf_token，action 根据 `order` 选择 `orders.new_order` 或 `orders.edit_order(order_id=order.id)`；头部字段和客户下拉（`customers`）；明细表格行数使用 `lines or [{}]`；每行 inputs 名称严格为 `product_part_id[]`（select，`products` 中 `p.id` 值，显示 `internal_pn/part_number/item_type/description`）、`qty[]`、`unit_price[]`、`line_due_date[]`、`line_notes[]`；提供 JS「添加行」「删除行」按钮（`type="button"`，克隆首行并清空值或使用 template；不引入额外库）；提交按钮；编辑已确认订单时提示会重新展开需求。
  - `order_detail.html`：显示订单号、客户、状态、日期、金额、备注；操作按钮：草稿显示 `确认订单`（POST confirm + csrf_token，data-confirm）、`编辑`、`取消订单`（POST cancel + csrf_token）；已确认显示 `编辑`、`取消订单`；其他状态不显示改/取消。行表格：产品（链接到产品页若 admin？不用）、数量、单价、金额、交期、已发数量、状态（若已确认显示 `line.kitting_status` 徽标，否则显示 `line.status` 或 `-`）。需求展开表格（`demands`）：层级、路径、物料、需求量、已满足、已预留、缺口（`d.qty`, `d.fulfilled_qty`, `d.reserved_qty`, `d.open_qty`）；缺口列表（`shortages`）：物料、缺口、在途、建议采购量。所有值用 `{{ }}` 自动转义。
  - `planning.html`：标题「齐套与缺口」；已确认订单卡片/表格：订单号链接、客户、交期、整体齐套徽标（`view.kitting.kitting_status`）、每行产品及 `line.kitting_status`、`line.gap_qty`、需求明细；缺口清单表格（`shortages`）：订单号、客户、产品、缺料料号/内部料号、需求日期、缺口数量（`gap_qty`）、在途数量（`in_transit_qty`，仅提示）、建议采购量（`suggested_qty`）、路径；空数据时显示「暂无已确认订单」/「暂无缺口」。本期不放 PO/委外草稿按钮（阶段 3/4 接入）。
  - 所有新建模板 POST 表单必须含 `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`；不得使用 `|safe`。

- [ ] **Step 1: 写失败测试** `tests/test_phase2_routes.py`

```python
import models


def _setup(app, make_part):
    fg = make_part('FG-R', item_type='成品')
    leaf = make_part('R-R')
    models.add_product_bom_line(fg, 'R-R', qty=2)
    return fg, leaf


def _login_admin(make_user, login):
    make_user('boss', 'pw123456', 'admin')
    login('boss', 'pw123456')


def test_phase2_routes_require_login(client):
    for path in ('/customers', '/customers/new', '/orders', '/orders/new', '/planning'):
        resp = client.get(path)
        assert resp.status_code == 302 and '/login' in resp.headers['Location']
    assert client.post('/orders/1/confirm').status_code == 302


def test_customer_routes_crud_and_validation(app, client, make_user, login):
    _login_admin(make_user, login)
    resp = client.post('/customers/new', data={
        'name': '上海客户', 'contact_person': '王五', 'phone': '021-1',
        'email': 'c@example.com', 'address': '上海', 'payment_terms': '月结', 'notes': 'n',
    })
    assert resp.status_code == 302 and resp.headers['Location'].endswith('/customers')
    cid = models.get_customers(search='上海客户')[0]['id']
    page = client.get('/customers?search=上海').get_data(as_text=True)
    assert '上海客户' in page and '王五' in page
    resp = client.post(f'/customers/{cid}/edit', data={
        'name': '上海客户改', 'contact_person': '赵六', 'phone': '', 'email': '',
        'address': '', 'payment_terms': '', 'notes': '',
    })
    assert resp.status_code == 302
    assert models.get_customer(cid)['name'] == '上海客户改'
    bad = client.post('/customers/new', data={'name': '   '}, follow_redirects=True)
    assert bad.status_code == 200 and '客户名称不能为空' in bad.get_data(as_text=True)


def test_order_routes_full_flow(app, client, make_part, make_user, login):
    _login_admin(make_user, login)
    fg, leaf = _setup(app, make_part)
    cid = models.create_customer('客户R')
    assert client.get('/orders/new').status_code == 200
    resp = client.post('/orders/new', data={
        'customer_id': str(cid), 'customer_po_no': 'CP-9',
        'order_date': '2026-12-01', 'due_date': '2026-12-31', 'notes': '首批',
        'product_part_id[]': [str(fg)], 'qty[]': ['3'], 'unit_price[]': ['10'],
        'line_due_date[]': ['2026-12-20'], 'line_notes[]': ['行备注'],
    })
    assert resp.status_code == 302 and '/orders/' in resp.headers['Location']
    oid = models.get_sales_orders(search='CP-9')[0]['id']
    detail = client.get(f'/orders/{oid}').get_data(as_text=True)
    assert 'CP-9' in detail and 'FG-R' in detail and '草稿' in detail and '编辑' in detail
    # 非法表单：无行/数量错误不创建、不 500
    bad = client.post('/orders/new', data={
        'customer_id': str(cid), 'product_part_id[]': [str(fg)], 'qty[]': ['0'],
        'unit_price[]': ['1'], 'line_due_date[]': [''], 'line_notes[]': [''],
    }, follow_redirects=True)
    assert bad.status_code == 200 and '数量必须大于0' in bad.get_data(as_text=True)
    assert len(models.get_sales_orders()) == 1
    # 有库存 -> 确认 -> 部分齐套
    with models.transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=2,
                        move_type='期初', lot_no='L1')
    resp = client.post(f'/orders/{oid}/confirm', follow_redirects=True)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '已确认' in html and '部分齐套' in html
    assert models.get_sales_order(oid)['status'] == '已确认'
    # 计划页展示订单/缺口/在途提示
    page = client.get('/planning').get_data(as_text=True)
    assert 'SO-' in page and 'R-R' in page and '部分齐套' in page and '缺口' in page
    # 确认后编辑改量：重新展开
    resp = client.post(f'/orders/{oid}/edit', data={
        'customer_id': str(cid), 'customer_po_no': 'CP-9',
        'order_date': '2026-12-01', 'due_date': '2026-12-31', 'notes': '',
        'product_part_id[]': [str(fg)], 'qty[]': ['1'], 'unit_price[]': ['12'],
        'line_due_date[]': [''], 'line_notes[]': [''],
    }, follow_redirects=True)
    assert resp.status_code == 200 and '已齐套' in resp.get_data(as_text=True)
    assert models.get_sales_order_lines(oid)[0]['qty'] == 1.0
    # 取消释放
    resp = client.post(f'/orders/{oid}/cancel', follow_redirects=True)
    assert resp.status_code == 200 and '已取消' in resp.get_data(as_text=True)
    assert models.get_sales_order(oid)['status'] == '已取消'
    assert models.get_order_demands(oid) == []


def test_order_edit_and_missing_ids_do_not_500(app, client, make_part, make_user, login):
    _login_admin(make_user, login)
    fg = make_part('FG-E', item_type='成品')
    cid = models.create_customer('客户E')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 1}])
    conn = models.get_connection()
    conn.execute("UPDATE sales_order SET status='生产中' WHERE id=?", (oid,))
    conn.commit()
    conn.close()
    resp = client.get(f'/orders/{oid}/edit', follow_redirects=True)
    assert resp.status_code == 200 and '不可编辑' in resp.get_data(as_text=True)
    assert client.get('/orders/9999').status_code == 404
    assert client.get('/orders/9999/edit').status_code == 404
    assert client.post('/orders/9999/confirm').status_code == 404
    assert client.post('/orders/9999/cancel').status_code == 404
    assert client.post('/customers/new', data={'name': 'x'}).status_code == 302
    assert client.get('/planning').status_code == 200
```

- [ ] **Step 2: 跑测试确认失败**

Run: `venv/bin/python -m pytest tests/test_phase2_routes.py -v`
Expected: FAIL（路由未注册/404/无模板）

- [ ] **Step 3: 实现路由、模板与注册**
  - 按 Interfaces 编写 3 个蓝图文件；全部路由加 `@login_required`；POST 仅捕获 `ValueError` 转 flash，其他异常交给测试暴露。
  - 编写 6 个模板（中文、Bootstrap 5、转义、CSRF）；`order_form.html` JS 添加/删除行时保留 `name` 数组字段；`order_detail.html` 各 POST 操作各自 `<form method="POST" ...>` 内放 `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`。
  - `app.py` 注册 `customers_bp`、`orders_bp`、`planning_bp`；`base.html` 添加导航下拉。
  - 所有新路由的 HTTP 表单字段名与测试严格一致；GET `/orders` 传 `statuses`、`customers`；模板中 `order.order_no` 等属性用 dict 键访问（Jinja 支持 `order.order_no`）。
- [ ] **Step 4: 跑测试确认通过**

Run: `venv/bin/python -m pytest tests/test_phase2_routes.py tests/test_security.py -v`
Expected: 4 + 5 passed（`test_security` 扫描全部模板 CSRF）

- [ ] **Step 5: Commit**

```bash
git add routes/customers.py routes/orders.py routes/planning.py app.py templates/base.html templates/customer_list.html templates/customer_form.html templates/order_list.html templates/order_form.html templates/order_detail.html templates/planning.html tests/test_phase2_routes.py
git commit -m "feat: customer, sales order and planning routes and templates"
```

---

### Task 6: 阶段 2 端到端验收与全量验证

**Files:**
- Create: `tests/test_phase2_acceptance.py`
- 不预期修改生产代码；若验收暴露真实缺陷，修复并在报告中记录。

**Interfaces:**
- Consumes: 全部 Phase 2 路由/模型与 Phase 1 产品 BOM；使用 `app`, `client`, `make_part`, `make_supplier`, `make_user`, `login` fixtures。
- Produces: 端到端回归测试；全套 pytest 绿色；`import app, models` 成功。

- [ ] **Step 1: 写验收测试** `tests/test_phase2_acceptance.py`

```python
import pytest
import models
from models import transaction


def _main_stock(part_id, qty, lot_no):
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=qty,
                        move_type='期初', lot_no=lot_no)


def test_phase2_acceptance_order_demand_shortage_and_recalc(app, client, make_part, make_supplier, make_user, login):
    make_user('tester', 'pass123', 'user')
    assert login('tester', 'pass123').status_code == 302
    fg = make_part('FG-ACC', item_type='成品')
    sub = make_part('SUB-ACC', item_type='半成品')
    leaf = make_part('R-ACC')
    models.add_product_bom_line(fg, 'SUB-ACC', qty=1)
    models.add_product_bom_line(sub, 'R-ACC', qty=2, loss_rate=0.1)  # 2.2/套
    _main_stock(leaf, 3, 'L0')
    # 客户经页面创建
    assert client.post('/customers/new', data={
        'name': '验收客户', 'contact_person': '', 'phone': '', 'email': '',
        'address': '', 'payment_terms': '', 'notes': '',
    }).status_code == 302
    cid = models.get_customers(search='验收客户')[0]['id']
    # 订单经页面创建：5 套 -> 需 R-ACC 11，库存仅 3
    resp = client.post('/orders/new', data={
        'customer_id': str(cid), 'customer_po_no': 'ACC-1',
        'order_date': '2026-12-01', 'due_date': '2026-12-31', 'notes': '',
        'product_part_id[]': [str(fg)], 'qty[]': ['5'], 'unit_price[]': ['100'],
        'line_due_date[]': ['2026-12-20'], 'line_notes[]': [''],
    })
    assert resp.status_code == 302
    oid = models.get_sales_orders(search='ACC-1')[0]['id']
    resp = client.post(f'/orders/{oid}/confirm', follow_redirects=True)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '已确认' in html and '部分齐套' in html and 'R-ACC' in html
    demands = models.get_order_demands(oid)
    assert sum(d['qty'] for d in demands) == pytest.approx(11.0)
    assert sum(d['reserved_qty'] for d in demands) == pytest.approx(3.0)
    assert sum(d['open_qty'] for d in demands) == pytest.approx(8.0)
    # 在途 PO 只作提示
    sid = make_supplier('验收供应商')
    po_id, _ = models.create_po(sid, None, [
        {'part_number': 'R-ACC', 'quantity': 10, 'unit_price': 1},
    ], expected_at='2026-12-15')
    models.approve_po(po_id, 1)
    planning = client.get('/planning').get_data(as_text=True)
    assert 'FG-ACC' in planning and '部分齐套' in planning and '10' in planning
    shortage = models.get_shortages(oid)[0]
    assert shortage['gap_qty'] == pytest.approx(8.0)
    assert shortage['in_transit_qty'] == pytest.approx(10.0)
    # 库存增加 8 经 /stock/adjust 自动补预留 -> 齐套
    wh = next(w for w in models.get_warehouses() if w['code'] == 'WH-MAIN')
    resp = client.post('/stock/adjust', data={
        'part_id': str(leaf), 'warehouse_id': str(wh['id']),
        'direction': 'in', 'qty': '8', 'notes': '采购到货',
    })
    assert resp.status_code == 302
    assert models.get_shortages(oid) == []
    detail = client.get(f'/orders/{oid}').get_data(as_text=True)
    assert '已齐套' in detail
    # 已确认改量：5 -> 2，重新展开（4.4，全部预留）
    resp = client.post(f'/orders/{oid}/edit', data={
        'customer_id': str(cid), 'customer_po_no': 'ACC-1',
        'order_date': '2026-12-01', 'due_date': '2026-12-31', 'notes': '',
        'product_part_id[]': [str(fg)], 'qty[]': ['2'], 'unit_price[]': ['100'],
        'line_due_date[]': ['2026-12-20'], 'line_notes[]': [''],
    }, follow_redirects=True)
    assert resp.status_code == 200 and '已齐套' in resp.get_data(as_text=True)
    demands2 = models.get_order_demands(oid)
    assert sum(d['qty'] for d in demands2) == pytest.approx(4.4)
    assert sum(d['reserved_qty'] for d in demands2) == pytest.approx(4.4)
    assert sum(d['open_qty'] for d in demands2) == pytest.approx(0.0)
    # 确认后 BOM 修改不影响既有需求
    models.add_product_bom_line(fg, 'R-NEW', qty=9)
    assert {d['part_number'] for d in models.get_order_demands(oid)} == {'R-ACC'}
    # 取消：释放预留、删除需求，计划页不再出现该订单
    resp = client.post(f'/orders/{oid}/cancel', follow_redirects=True)
    assert resp.status_code == 200 and '已取消' in resp.get_data(as_text=True)
    assert models.get_order_demands(oid) == []
    conn = models.get_connection()
    active = conn.execute('''
        SELECT COUNT(*) FROM reservation r JOIN demand d ON d.id = r.demand_id
        WHERE d.order_id = ? AND r.status = 'active'
    ''', (oid,)).fetchone()[0]
    conn.close()
    assert active == 0
    planning = client.get('/planning').get_data(as_text=True)
    assert 'ACC-1' not in planning
```

- [ ] **Step 2: 跑验收测试（作为进入全量验证的前置）**

Run: `venv/bin/python -m pytest tests/test_phase2_acceptance.py -v`
Expected: PASS

- [ ] **Step 3: 跑全套测试 + import 验证**

Run: `venv/bin/python -m pytest -q`
Expected: 全绿（不少于既有 113 + 新增测试）

Run: `venv/bin/python -c "import app, models; print('ok')"`
Expected: `ok`

- [ ] **Step 4: Commit**

```bash
git add tests/test_phase2_acceptance.py
git commit -m "test: phase 2 order demand acceptance"
```

---

## 计划自检（写计划时完成）

- Spec coverage：客户 CRUD（T1/T5）、销售订单/行 CRUD（T2/T5）、确认净额展开与预留（T3）、产物 demand 冻结/环/深度/在途提示（T3）、改单重算/取消释放/预留刷新（T4/T5）、齐套实时计算与计划页（T3/T5）、CSRF/模板（T5）、端到端验收（T6）。阶段 3+ 的 PO 草稿联动、委外、发货、对账不在本计划范围。
- Type consistency：`create_order_demands(conn, order_id)` 仅由 orders 在事务内调用；`refresh_demand_reservations(conn)` 由 routes/inventory 在事务内调用；`get_order_demands`/`get_shortages` 自行开连接、内部函数使用 `conn`；`summarize_kitting` 纯函数。
- Review Focus 每项均映射到具体测试（Task 2/3/4/5/6）。
- No plan conflict found：Task 2 不实现 `update_sales_order`，Task 4 首次加入并测试；Task 3 的 `orders.py` 导入 `.demand`，`models/__init__.py` 先加载 `.demand` 再 `.orders`；Task 4 的库存路由 hook 使用模型函数，无循环导入。
- 比例：计划以接口/行为/测试为主，未转录完整函数体。
