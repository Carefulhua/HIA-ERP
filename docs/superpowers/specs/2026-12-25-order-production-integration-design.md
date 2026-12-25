# 订单 + 多层 BOM + 委外生产 集成设计

日期：2026-12-25
状态：已按用户答复更新，待最终批准
适用代码库：`/home/jayden/my-project/material-manager`（Flask 3.1 + SQLite）

## 1. 背景与目标

现有物料管理系统已覆盖：物料主档（`part` + 命名规则取号/审批）、项目 BOM（`project` / `bom_line` / `bom_version`）、ECR/ECO 工程变更、采购订单、库存流水、供应商/AVL、用户与角色。

订单系统目前不存在，从零新建。本设计把「销售订单 → 多层 BOM 展开 → 齐套/缺料 → 采购 → 到货入库 → 委外加工发料/收货 → 成品入库 → 发货 → 对账」建在**同一个 Flask 应用、同一个 SQLite 数据库**里，作为新模块接入现有系统。

### 已确认的业务事实（用户确认）

1. 销售的是**成品**，成品由多个物料组成；BOM 是**多层**的：成品 → 板卡/半成品（PCBA）→ 元器件/结构件。
2. 现有 `project`/`bom_line` 直接被引用，不另建一套：现有 AICM 项目 BOM（project id=4）中，**AICM Base Model（AICM-NT4K1T，part 2207）是成品**，**PCBA w/o SW（part 2205）是半成品**；`bom_line` 通过 `level`（`0` / `.1` / `..2` / `...3`）记录层级，共 269 行（根 1、一级 20、PCBA 1、元器件 247）。
3. 生产模式：**委外加工**；每张委外单把该成品展开后的**全部叶子物料一次性发给同一加工厂**，不做分阶委外（不先把板卡单独委外收回再做成品）。
4. 范围**延伸到生产与交付**：订单、物料齐套/采购、委外加工、完工入库、发货出库、对账。
5. 批次追溯粒度：**单据级**（成品批次 → 委外单 → 该单发料批次 → 来源 PO）即可，不建投料批次↔成品批次明细关系表。
6. 损耗率默认 **0**（BOM 行上可配置）；采购单位与 BOM 用量单位保持一致，**不做单位换算**。
7. 成品/半成品编码**沿用现有命名规则**取号。
8. **v1 不做质检流程**：收货/委外完工直接生成可用批次，无待检、无放行。
9. **委外加工费 v1 不管理**。
10. 角色**保持现有** `admin` / `approver` / `user`（admin + 普通用户），不新增 sales/planner/buyer/warehouse/production。
11. 对账口径：**按订单行**，需导出 Excel。

### 非目标（v1 不做）

- 财务总账、发票/税务、成本核算（只记录采购单价、订单行单价/金额用于对账）
- 车间工序/报工、SMT 上料防错
- 多工厂/多组织、多币种
- 条码/PDA（数据模型保留批号，界面后续再做）
- 独立 REST API（同应用内直接调用；将来拆系统时再按 `api/v1` 暴露）
- 对外客户门户
- 分阶委外/中间半成品委外
- 质检/IQC 流程与不合格品处置
- 委外加工费与加工厂对账
- 单位换算；投料批次级精确追溯

## 2. 总体结构与模块划分

- 复用：`users` 登录/角色、`part` 主档、`project`/`bom_line`/ECR/ECO、`supplier`/`avl`、`purchase_order`（改造）、`inventory_log`（淘汰）。
- 新增蓝图：
  - `routes/products.py`：产品（成品/半成品）与多层 BOM 维护、树形查看
  - `routes/customers.py`：客户
  - `routes/sales_orders.py`：销售订单/明细、确认、取消、变更
  - `routes/planning.py`：齐套/缺料/需求展开结果、生成采购/委外
  - `routes/outsourcing.py`：委外加工单、发料、完工入库
  - `routes/shipments.py`：发货单出库、对账
  - 改造 `routes/inventory.py`、`routes/purchase_orders.py`、`routes/materials.py`、`routes/dashboard.py`
- 数据访问：沿用 `models.py` 的单文件风格会在本设计后明显膨胀，本设计允许按领域拆为 `models/` 包（`models/core.py`、`products.py`、`orders.py`、`inventory.py`、`outsourcing.py` 等），迁移期间保持 `import models` 兼容（`models/__init__.py` 重导出）。**此为 builder 的裁量项。**

## 3. 数据模型

所有新表通过 `CREATE TABLE IF NOT EXISTS` 建表；新列用 `PRAGMA table_info` 检查后 `ALTER TABLE`（沿用现有做法）。金额/数量一律 `REAL`，数量按整数或小数均可（BOM 用量可能有小数）。

### 3.1 主档：统一物料与产品（改造 `part`）

- `part` 新增列 `item_type TEXT DEFAULT '原材料'`，取值：`成品` / `半成品` / `原材料` / `包材`。
  - 新建物料/产品时从命名规则的大类名称映射：大类 = `成品` → `成品`；大类 = `半成品` → `半成品`；`辅材类` → `包材`（其余 → `原材料`）。
  - 存量迁移：AICM 的 part 2207（AICM-NT4K1T）置 `成品`，part 2205（PCBA w/o SW）置 `半成品`；其余 2235 条默认 `原材料`。
- **产品即 `part` 中 `item_type IN ('成品','半成品')` 的行**；订单行、BOM 行、库存、采购都统一用 `part.id` 关联，不再建第二套产品主档。
- 成品/半成品编码**复用现有命名规则取号**（`naming_rules.py`，10 位 = 大类2+中类2+中小类2+流水4；成品前缀：100018 域控、100118 域控带软件、106018 激光雷达、108018 以太网转换盒、109018 其他贸易件；半成品前缀：200018 PCBA（不带软件）、200118 PCBA（带软件））。产品新建入口复用现有取号逻辑，不允许绕过规则手填内部料号。现有 2207（1000180026）、2205（2000220001）保留原编码不动。
- 已有 `part.stock_qty` 保留为**主仓库存缓存**（= 主仓所有批次数量之和），由库存移动统一维护；其他模块继续可读，不再手工改。

### 3.2 多层 BOM（新表）

现有 `bom_line` 保持不动，作为项目 BOM（工程/PLM 视图，继续由上传/ECR/ECO 维护）。新增显式的产品 BOM（快照，供订单展开）：

```sql
CREATE TABLE product_bom (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_part_id INTEGER NOT NULL UNIQUE,   -- part.id，item_type IN ('成品','半成品')
    source_type TEXT NOT NULL,                 -- 'project' | 'custom'
    project_id INTEGER,                        -- source_type='project' 时记录来源项目（仅溯源）
    notes TEXT DEFAULT '',
    updated_by INTEGER,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (product_part_id) REFERENCES part(id),
    FOREIGN KEY (project_id) REFERENCES project(id)
);

CREATE TABLE product_bom_line (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_part_id INTEGER NOT NULL,          -- 父项 part.id
    child_part_id INTEGER NOT NULL,            -- 子项 part.id（原材料、半成品或成品）
    qty REAL NOT NULL DEFAULT 1,               -- 单位用量
    loss_rate REAL NOT NULL DEFAULT 0,         -- 损耗率 0~1，默认 0
    notes TEXT DEFAULT '',
    sort_order INTEGER DEFAULT 0,
    source_bom_line_id INTEGER,                -- 来自 bom_line.id（同步导入时记录）
    FOREIGN KEY (product_part_id) REFERENCES part(id),
    FOREIGN KEY (child_part_id) REFERENCES part(id)
);
CREATE UNIQUE INDEX uq_pbom_line ON product_bom_line(product_part_id, child_part_id);
```

BOM 展开规则：
- 节点 `part` 在 `product_bom` 中有行 → 是组件节点，递归展开其 `product_bom_line`；否则是叶子物料，停止展开。
- 递归用量：`child_qty = need × line.qty × (1 + line.loss_rate)`；检测环与深度（最大 20 层）。
- 版本与变更：v1 直接维护（admin 权限 + 修改记录进 `audit_log`）；确认订单时展开结果固化到 `demand`（见 3.3），订单不受后续 BOM 改动影响。自定义 BOM 不接 ECR/ECO 流程（后续演进）。

**从现有项目 BOM 同步（v1 为显式快照，手动触发）：**
- 产品页对 `source_type='project'` 的 BOM 提供「从项目 BOM 同步」：读取 `bom_line`（`is_active=1`，按 `id` 排序），按 `level` 推导父子关系并生成 `product_bom_line`，同步前显示预览（每个父项挂到的子项列表），管理员确认后写入；`source_bom_line_id` 记录来源。
- 现有 AICM（project 4）的实际映射：
  - 根行 `level='0'`（part 2207 AICM-NT4K1T）是产品自身，同步时跳过、不自引用。
  - `level='.1'` 的 20 行挂到成品 2207；`level='..2'` 的 PCBA w/o SW（part 2205）没有 `.1` 父行，作为缩进跳跃在预览中标记，人工确认后挂到成品 2207（用量 1）。
  - `level='...3'` 的 247 行挂到最近的 `..2` 节点（PCBA 2205）。
  - 结果为两棵 `product_bom`：成品 2207 →（20 个直接件 + PCBA 2205）；半成品 2205 →（247 个元器件/结构件）。
- v1 不自动跟 ECO/上传联动：项目 BOM 变更后由管理员手动重新同步（覆盖对应产品的 `product_bom_line`）。同步不删除已有 `custom` 产品 BOM。

### 3.3 客户、销售订单与需求（新表）

```sql
CREATE TABLE customer (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    contact_person TEXT DEFAULT '',
    phone TEXT DEFAULT '',
    email TEXT DEFAULT '',
    address TEXT DEFAULT '',
    payment_terms TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    is_active INTEGER DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE sales_order (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no TEXT NOT NULL UNIQUE,             -- SO-YYYYMMDD-NNN
    customer_id INTEGER NOT NULL,
    customer_po_no TEXT DEFAULT '',            -- 客户订单号
    order_date TEXT DEFAULT '',
    due_date TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT '草稿',       -- 草稿/已确认/生产中/部分发货/已完成/已取消
    notes TEXT DEFAULT '',
    created_by INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (customer_id) REFERENCES customer(id)
);

CREATE TABLE sales_order_line (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    product_part_id INTEGER NOT NULL,          -- part.id，成品或半成品
    qty REAL NOT NULL,
    unit_price REAL DEFAULT 0,
    amount REAL DEFAULT 0,                     -- qty * unit_price
    due_date TEXT DEFAULT '',
    shipped_qty REAL DEFAULT 0,
    status TEXT NOT NULL DEFAULT '待齐套',     -- 待齐套/部分齐套/已齐套/生产中/部分发货/已发货
    notes TEXT DEFAULT '',
    FOREIGN KEY (order_id) REFERENCES sales_order(id) ON DELETE CASCADE,
    FOREIGN KEY (product_part_id) REFERENCES part(id)
);

CREATE TABLE demand (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    order_line_id INTEGER NOT NULL,
    part_id INTEGER NOT NULL,                  -- 任意层级物料（成品/半成品/叶子）
    qty REAL NOT NULL,                         -- 毛需求 = 该层需求数量（叶子已含 loss_rate）
    fulfilled_qty REAL NOT NULL DEFAULT 0,     -- 已发料/已发货核销数量
    required_date TEXT DEFAULT '',
    level INTEGER DEFAULT 0,                   -- 展开层级，便于展示
    path TEXT DEFAULT '',                      -- 展开路径（如 "FG-1 > AICM > R1"）
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (order_id) REFERENCES sales_order(id) ON DELETE CASCADE,
    FOREIGN KEY (order_line_id) REFERENCES sales_order_line(id) ON DELETE CASCADE,
    FOREIGN KEY (part_id) REFERENCES part(id)
);

CREATE TABLE reservation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    demand_id INTEGER NOT NULL,
    lot_id INTEGER,                           -- 指向 stock_lot.id
    qty REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',    -- active/released/consumed
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (demand_id) REFERENCES demand(id) ON DELETE CASCADE
);
```

- `demand` 在**订单确认**时生成。展开算法（净额展开，逐层先吃库存）：
  1. 从订单行的产品开始，`need = 订单数量`。
  2. 当前物料 `available = 主仓库存 − 其他订单独占的 active 预留`。
     - 先用 `available` 覆盖 `need`：被覆盖部分建立 `demand(part_id=当前物料, level=当前层)` + `reservation(lot 级)`，剩余 `need − covered` 继续第 3 步；
     - 若该物料没有 BOM（叶子）且无可用库存：建 `demand(part_id=该物料, level=当前层)`，无预留，即缺口。
  3. 若当前物料有 `product_bom`，对每个子项递归：`child_need = 剩余 need × 子项用量 × (1 + loss_rate)`，`level + 1`，`path` 追加子项；检测环与深度（最大 20 层）。
  4. 叶子需求缺口实时计算：`缺口 = max(0, demand.qty − demand.fulfilled_qty − 对应有效预留未核销量)`；在途 PO 覆盖只作为「预计到货」提示/建议（`未收货数量` 且 `expected_at ≤ required_date`），不写进 `reservation`，避免到货前就虚占。
  - 订单确认后 BOM 再修改不影响已生成的 `demand`。
- 预留核销（`reservation.status`）：
  - 委外发料消耗主仓库存时，优先核销该订单/需求的 active 预留（置 `consumed`），同时 `demand.fulfilled_qty += 发料数量`；该需求后续不再显示缺口。
  - 发货出库消耗成品库存时，同样核销成品层 `demand` 的预留并累加 `fulfilled_qty`。
  - 订单取消或改量重算时，该订单所有 active 预留置 `released`（库存重新可用）。
  - 需求 `fulfilled_qty >= qty` 视为已满足；`reservation` 只引用主仓 `stock_lot`。
- 订单取消/改量/改期：**草稿**可自由改；**已确认**订单在尚未生成任何委外单/发货单前允许修改（自动释放旧预留、删除旧 demand、按新内容重新确认展开）；已进入生产/发货的订单不可改，只能取消并新建。取消前若有已发料/已收货需按委外单取消规则处理。
- 订单/行状态：`sales_order.status` 由事件推进（确认 → 已确认；首张委外单创建或发料 → 生产中；首张发货单发出 → 部分发货；全部订单行 `shipped_qty >= qty` → 已完成）。订单行齐套状态（待齐套/部分齐套/已齐套）**每次读取时实时计算**，不落库，库存变化可以回退；进入 `生产中/部分发货/已发货` 后不再显示齐套状态。不允许超发（`shipped_qty` 不得超过 `qty`）。

### 3.4 库存重构（新表 + 淘汰 `inventory_log`）

现有 `inventory_log` 是流水、`part.stock_qty` 是总量，无仓库/批次。改造为（v1 无质检状态，入库即可用）：

```sql
CREATE TABLE warehouse (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'main',         -- 'main' 主仓 | 'subcontract' 外协仓
    supplier_id INTEGER,                       -- type='subcontract' 时绑定加工厂
    is_active INTEGER DEFAULT 1,
    FOREIGN KEY (supplier_id) REFERENCES supplier(id)
);

CREATE TABLE stock_lot (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    part_id INTEGER NOT NULL,
    warehouse_id INTEGER NOT NULL,
    lot_no TEXT DEFAULT '',                    -- 批次号（收货可自动生成）
    qty REAL NOT NULL DEFAULT 0,
    supplier_id INTEGER,
    source_type TEXT DEFAULT '',               -- purchase/outsourcing/initial/adjust
    source_id INTEGER,                         -- 对应 PO/委外单 id
    received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    notes TEXT DEFAULT '',
    FOREIGN KEY (part_id) REFERENCES part(id),
    FOREIGN KEY (warehouse_id) REFERENCES warehouse(id)
);
CREATE INDEX idx_lot_part ON stock_lot(part_id);
CREATE INDEX idx_lot_wh ON stock_lot(warehouse_id);

CREATE TABLE stock_move (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    part_id INTEGER NOT NULL,
    lot_id INTEGER,
    from_warehouse_id INTEGER,
    to_warehouse_id INTEGER,
    qty REAL NOT NULL,                         -- 正数，方向由 from/to 决定
    move_type TEXT NOT NULL,                   -- 采购入库/采购退货/委外发料/委外耗用/委外入库/库存调整/销售出库/期初
    ref_type TEXT DEFAULT '',                  -- purchase_order/outsourcing/shipment/adjust
    ref_id INTEGER,
    operator_id INTEGER,
    notes TEXT DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (part_id) REFERENCES part(id)
);
CREATE INDEX idx_move_part ON stock_move(part_id);
```

- 业务规则：
  - v1 无质检流程：所有 `stock_lot` 均视为可用，不做待检/放行/冻结。
  - 所有库存变化只能通过 `stock_move` 同一事务内更新 `stock_lot.qty` 与 `part.stock_qty`（`part.stock_qty` = 主仓所有批次 qty 之和），禁止其他入口直接改 `stock_qty`。
  - 出库/发料按批次扣减（默认先进先出，界面可选批次）；数量不足拒绝。
  - 初始化：建一个主仓 `WH-MAIN`；已有 `part.stock_qty > 0` 的行生成 `stock_lot(lot_no='期初', source_type='initial')` 并写一条 `期初` stock_move（当前数据全部为 0，无实际行）。旧 `inventory_log` 保留只读不再写入。
  - 外协仓：每个加工厂建一个 `warehouse(type='subcontract', supplier_id=...)`，发料 = 主仓 → 外协仓转移。
- 旧 `inventory_log` 相关路由（`/inventory`、库存调整）改为读 `stock_move`/`stock_lot`；`/materials/<id>/inventory` 保留页面展示移动流水。

### 3.5 采购改造（复用 `purchase_order` / `purchase_order_item`）

- `purchase_order` 新增列：`approved_by INTEGER`、`approved_at TIMESTAMP`、`source_type TEXT DEFAULT ''`（`shortage`/`manual`）、`source_ref TEXT DEFAULT ''`（如订单号/需求号）、`created_by INTEGER`。
- 状态机固定：`待审批 → 已下单 → 部分到货 → 已完成`；任意未完成状态可 `已取消`。admin/approver 才能审批（待审批→已下单）与取消；已下单/部分到货才能收货。
- 收货：按行输入本次到货数量，**每次收货生成一个 `stock_lot(source_type='purchase', source_id=po_id, qty=本次数量)` 并写 `stock_move(采购入库)`**；批次直接可用。`purchase_order_item.received_qty` 累加，全部行收满置 `已完成`。不允许超收。
- 订单编号：`get_next_order_number` 改为在 `BEGIN IMMEDIATE` 事务内用独立计数表（`sequence(name, value)`）取号，避免并发撞号；`sales_order` 与 `outsourcing_order` 同法。
- 保留现有 Excel 导入创建 PO 的能力，默认进入 `待审批`。
- **PO 行必须关联 `part`**：新表单/导入只接受能按 `part_number` 或 `internal_pn` 匹配到主档的行，匹配不到的行逐行报错拒绝（与现有校验风格一致）；存量 `material_id IS NULL` 的 PO 行（当前表为 0 条）在收货前需先补匹配，否则不允许收货。
- 缺口生成 PO 草稿的供应商选择：按 `avl` 优选（`is_preferred=1`）→ 任意合格 AVL → 该物料最近一次 PO 的供应商 → 都没有则归入「未指定供应商」分组；保存 PO 时操作员必须为每组指定供应商。

### 3.6 委外加工（新表）

每张委外单是「成品/半成品 × 数量 × 加工厂」，全部叶子物料**一次性发同一加工厂**（不做分阶委外）。不管理加工费。

```sql
CREATE TABLE outsourcing_order (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    out_no TEXT NOT NULL UNIQUE,               -- OS-YYYYMMDD-NNN
    supplier_id INTEGER NOT NULL,              -- 加工厂
    product_part_id INTEGER NOT NULL,          -- 要加工的成品/半成品
    qty REAL NOT NULL,
    sales_order_id INTEGER,                    -- 可选，来源订单
    status TEXT NOT NULL DEFAULT '待发料',     -- 待发料/已发料/部分完工/已完工/已取消
    due_date TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    created_by INTEGER,
    issued_at TIMESTAMP,
    completed_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (supplier_id) REFERENCES supplier(id),
    FOREIGN KEY (product_part_id) REFERENCES part(id),
    FOREIGN KEY (sales_order_id) REFERENCES sales_order(id)
);

CREATE TABLE outsourcing_material (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    out_id INTEGER NOT NULL,
    part_id INTEGER NOT NULL,                  -- 叶子物料
    unit_qty REAL NOT NULL DEFAULT 0,          -- 单套标准用量（已含损耗率：BOM 累计用量 × (1+loss_rate)）
    required_qty REAL NOT NULL DEFAULT 0,      -- unit_qty × 委外数量
    issued_qty REAL NOT NULL DEFAULT 0,
    loss_qty REAL NOT NULL DEFAULT 0,          -- 已发 − 标准累计耗用（在外余料/损耗）
    FOREIGN KEY (out_id) REFERENCES outsourcing_order(id) ON DELETE CASCADE,
    FOREIGN KEY (part_id) REFERENCES part(id)
);

CREATE TABLE outsourcing_receipt (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    out_id INTEGER NOT NULL,
    qty REAL NOT NULL,                         -- 本次完工入库数量
    lot_id INTEGER,                            -- 生成的成品/半成品批次
    received_by INTEGER,
    received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    notes TEXT DEFAULT '',
    FOREIGN KEY (out_id) REFERENCES outsourcing_order(id) ON DELETE CASCADE
);
```

流程：
1. **建单**：选加工厂、要加工的成品/半成品、数量、来源订单（可选）；系统不存「默认加工厂」，每次手动选择（默认按最近一次该产品委外供应商）。保存时把产品 BOM 递归展开到**叶子**，按叶子累计 `unit_qty`（含 loss_rate）写入 `outsourcing_material`；`required_qty = unit_qty × qty`。展开环/深度校验同订单展开。
2. **发料**：主仓批次 → 加工厂外协仓，写 `stock_move(委外发料)`；可部分发料，`issued_qty` 累加；全部发齐后状态 `已发料`（部分发料保持 `待发料`，界面展示发料进度）。外协仓物料不可被订单预留。
3. **完工入库**：可多次收回。写入成品/半成品 `stock_lot(source_type='outsourcing', source_id=out_id)` + `stock_move(委外入库)`（主仓，直接可用）；按 `unit_qty × 本批收货数量` 从外协仓扣减对应物料并写 `stock_move(委外耗用, from=外协仓)`；`loss_qty = issued_qty − 已累计标准耗用`（剩余留在外协仓，作为在外余料/损耗展示；订单完工后可在外协仓做手工「损耗核销」调整）。最后一次收满后状态 `已完工`。
4. **取消**：仅 `待发料` 可直接取消；已发料需先由管理员把外协仓物料调整回主仓（或核销）后再取消。
5. **追溯**：不建成品批次↔投料批次明细表；通过 `outsourcing_receipt.lot_id → outsourcing_order → outsourcing_material/stock_move(委外发料)` 查该单发料批次，再追到来源 PO 批次（单据级）。

### 3.7 发货与对账（新表）

```sql
CREATE TABLE shipment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_no TEXT NOT NULL UNIQUE,          -- SH-YYYYMMDD-NNN
    sales_order_id INTEGER NOT NULL,
    customer_id INTEGER NOT NULL,
    ship_date TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT '待发货',     -- 待发货/已发货
    notes TEXT DEFAULT '',
    created_by INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (sales_order_id) REFERENCES sales_order(id),
    FOREIGN KEY (customer_id) REFERENCES customer(id)
);

CREATE TABLE shipment_line (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL,
    order_line_id INTEGER NOT NULL,
    qty REAL NOT NULL,
    lot_id INTEGER NOT NULL,                   -- 本次发出的成品批次
    FOREIGN KEY (shipment_id) REFERENCES shipment(id) ON DELETE CASCADE,
    FOREIGN KEY (order_line_id) REFERENCES sales_order_line(id)
);

CREATE TABLE statement (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    statement_no TEXT NOT NULL UNIQUE,         -- ST-YYYYMM-NNN
    customer_id INTEGER NOT NULL,
    period TEXT NOT NULL,                      -- YYYY-MM
    qty REAL DEFAULT 0,
    amount REAL DEFAULT 0,
    status TEXT NOT NULL DEFAULT '待确认',     -- 待确认/已确认
    notes TEXT DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    confirmed_at TIMESTAMP,
    FOREIGN KEY (customer_id) REFERENCES customer(id)
);

CREATE TABLE statement_line (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    statement_id INTEGER NOT NULL,
    order_line_id INTEGER NOT NULL,            -- 来源订单行
    order_no TEXT NOT NULL,                    -- 快照
    product_part_id INTEGER NOT NULL,
    qty REAL NOT NULL,                         -- 本期发货数量
    unit_price REAL NOT NULL DEFAULT 0,
    amount REAL NOT NULL DEFAULT 0,            -- qty × unit_price
    FOREIGN KEY (statement_id) REFERENCES statement(id) ON DELETE CASCADE,
    FOREIGN KEY (order_line_id) REFERENCES sales_order_line(id)
);
```

- 发货：选订单与未发数量，指定成品批次（默认先到期/先进先出），从主仓扣减并写 `stock_move(销售出库)`，`shipment_line` 按批次记录，`sales_order_line.shipped_qty` 累加；不允许超发。订单全部行发完置 `已完成`，否则 `部分发货`（或 `生产中` 期间）。
- 对账：**按订单行**。选客户 + 月份（`YYYY-MM`），汇总该期间已发货出库的 `sales_order_line`：`qty = 本期发货数量`、`unit_price` 取订单行单价、`amount = qty × unit_price`（未税口径，不处理税率）；生成 `statement` + `statement_line` 快照（金额/数量固定，后续改单不影响已生成对账单）。确认后锁定不可改。提供 `/statements/<id>/export` 导出 `.xlsx`（openpyxl，列：订单号、订单行、产品、数量、单价、金额、小计）。仅客户对账单；不做加工厂对账单/加工费。

### 3.8 角色与权限

- 角色保持现有 `admin` / `approver` / `user`（admin + 普通用户），**不新增角色**。
- 写权限划分：
  - 普通登录用户（`user`/`admin`/`approver`）：客户、销售订单、确认/取消、齐套/计划、采购单创建与收货、库存调整/移动、委外单创建/发料/完工入库、发货单、对账单生成与导出等日常操作（与现有采购/库存一致）。
  - `admin`：产品/多层 BOM 维护与同步、物料主档修改、用户管理、对账确认、外协仓核销/调整等敏感操作。
  - `admin` 或 `approver`：PO 审批（待审批→已下单）与取消（沿用现有 `can_approve`）。
- 不新增 `roles_required` 角色体系；用现有 `login_required` / `admin_required` / `can_approve`。

### 3.9 审计日志（新表）

```sql
CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    entity_type TEXT NOT NULL,                 -- sales_order/part/product_bom/purchase_order/stock/...
    entity_id INTEGER,
    action TEXT NOT NULL,                      -- create/update/delete/approve/receive/ship/issue...
    detail_json TEXT DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```
关键写操作（订单确认/取消、BOM 修改/同步、PO 审批/收货、库存调整、委外发料/收货、发货、对账确认、物料修改/审批）统一记一条。

## 4. 业务流程

### 4.1 订单主流程

1. 业务员建客户、建销售订单（多行：成品、数量、单价、交期）→ 保存为 `草稿`。
2. **确认订单**：生成 `demand`（BOM 多层展开到叶子物料）→ 计算齐套：
   - 每行所需叶子物料汇总；
   - `可用量 = 主仓库存 − 其他订单 active 预留`；在途 PO 未收货数量（预计到货日 ≤ 需求日，`expected_at` 为空视为不可用）只作提示；
   - 缺口 = max(0, 需求 − 已满足 − 自有预留)；主仓可用库存自动生成 `reservation`；缺口实时计算不强存。
   - 订单行状态：全部叶子无缺口 → `已齐套`；部分有缺口 → `部分齐套`；全部缺口 → `待齐套`。
3. **计划页 `/planning`**：按订单展示齐套状态、缺口清单（物料、需求、可用、在途、缺口、建议采购量），提供操作：
   - 「生成采购订单草稿」：按优选供应商/AVL/最近供应商分组，汇总缺口，生成 `purchase_order(status='待审批', source_type='shortage')`；
   - 「生成委外加工单」：为订单行建委外单（携带来源订单）。
4. 采购员审批 PO → 已下单 → 收货（生成可用批次）→ 库存可用；计划页齐套状态自动刷新（实时计算）。
5. 生产（委外）：发料（主仓→外协仓）→ 加工厂完工入库（成品入主仓，可直接用）→ 订单状态进入 `生产中`。
6. 发货：建发货单 → 扣减成品库存 → 订单/行状态 `部分发货/已发货`；订单全部行发完 `已完成`。
7. 对账：按月按客户生成订单行对账单（Excel 导出）→ 管理员确认锁定。

### 4.2 状态机汇总

| 对象 | 状态流转 |
|---|---|
| 销售订单 `sales_order` | 草稿 → 已确认 → 生产中 → 部分发货 → 已完成；草稿/已确认可取消 |
| 订单行 `sales_order_line` | 待齐套 / 部分齐套 / 已齐套（由缺料实时计算）→ 生产中 → 部分发货 → 已发货 |
| 采购单 `purchase_order` | 待审批 → 已下单 → 部分到货 → 已完成；未完成可已取消 |
| 委外单 `outsourcing_order` | 待发料（部分发料）→ 已发料 → 部分完工 → 已完工；待发料可取消 |
| 发货单 `shipment` | 待发货 → 已发货 |
| 对账单 `statement` | 待确认 → 已确认 |

### 4.3 并发与事务

- 所有跨表写操作使用同一连接、显式 `BEGIN IMMEDIATE`（或 `with conn:` 内完成多语句后统一 commit），失败回滚；不在多步之间分别 commit。
- 库存扣减/预留校验在事务内完成（SQLite 写锁串行化）；开启 `PRAGMA busy_timeout=5000`。
- 编号生成走 `sequence` 表 + 事务。
- 单机/小团队 SQLite 足够；若将来并发写明显或拆系统，再迁 PostgreSQL（保持 SQL 兼容写法，避免 SQLite 专属语法散落）。

## 5. 路由与页面（新增/改造）

| 路由 | 方法 | 权限 | 说明 |
|---|---|---|---|
| `/customers`, `/customers/new`, `/customers/<id>/edit` | GET/POST | 登录 | 客户列表与维护 |
| `/orders` | GET | 登录 | 订单列表（状态/客户/日期筛选） |
| `/orders/new`, `/orders/<id>/edit` | GET/POST | 登录 | 订单表单（多行、成品下拉、单价/交期） |
| `/orders/<id>` | GET | 登录 | 订单详情：状态、行、需求展开、齐套/缺口、关联委外/发货 |
| `/orders/<id>/confirm` | POST | 登录 | 确认订单：生成 demand、预留 |
| `/orders/<id>/cancel` | POST | 登录 | 取消：释放预留、删 demand（限未生产/未发货） |
| `/products`、`/products/<id>` | GET/POST | admin | 产品列表、产品 BOM 树维护（增删行、从项目同步、查看展开） |
| `/planning` | GET | 登录 | 齐套面板 + 缺口清单 |
| `/planning/po-draft` | POST | 登录 | 缺口生成 PO 草稿 |
| `/planning/outsourcing-draft` | POST | 登录 | 生成委外单草稿 |
| `/purchase-orders/<id>/approve` `/cancel` | POST | admin/approver | PO 审批/取消（新增） |
| `/purchase-orders/<id>/receive` | POST（改造） | 登录 | 按批次收货，生成可用批次 |
| `/stock` | GET | 登录 | 库存列表：按仓库/批次；调整入口 |
| `/stock/adjust` | POST | 登录 | 盘点/手工调整（写 stock_move） |
| `/outsourcing`、`/outsourcing/<id>` | GET/POST | 登录 | 委外单列表/详情（物料清单、发料进度、收货记录） |
| `/outsourcing/<id>/issue` | POST | 登录 | 按批次发料（主仓→外协仓） |
| `/outsourcing/<id>/receive` | POST | 登录 | 完工入库（成品入主仓 + 扣外协物料 + 损耗） |
| `/shipments`、`/shipments/new`、`/shipments/<id>` | GET/POST | 登录 | 发货单与出库 |
| `/statements`、`/statements/generate` | GET/POST | 登录 | 对账单列表/按订单行生成 |
| `/statements/<id>/confirm` | POST | admin | 对账确认锁定 |
| `/statements/<id>/export` | GET | 登录 | 导出 Excel |
| `/materials/<id>/inventory` | GET（改造） | 登录 | 展示 stock_move 流水与批次 |
| `/dashboard` | GET（改造） | 登录 | 增加：待审批 PO、待齐套订单、缺料 TOP、待发委外 |

模板：`customer_list.html`、`order_list.html`、`order_form.html`、`order_detail.html`、`product_list.html`、`product_detail.html`（BOM 树）、`planning.html`、`stock.html`、`outsourcing_list.html`、`outsourcing_detail.html`、`shipment_list.html`、`shipment_form.html`、`shipment_detail.html`、`statement_list.html`、`statement_detail.html`；改造 `base.html` 导航（销售/计划/库存/委外/发货/对账分组）。

## 6. 现有 P0 问题纳入本设计（先修）

| 项 | 处理 |
|---|---|
| 库存无批次/仓库 | 3.4 重构（v1 无质检） |
| 库存字段挂在 `part` 跨项目串数据 | `stock_qty` 改为主仓缓存，由库存移动统一维护；业务取可用量走库存表 |
| PO 无审批/无权限校验 | 3.5 状态机 + 审批接口 + 权限守卫 |
| PO 编号竞态 | 3.5 sequence 表事务取号 |
| 无 CSRF | 引入 Flask-WTF CSRFProtect（表单加 `csrf_token`，AJAX 带 header） |
| `SECRET_KEY` 每次启动随机 | 改为从环境变量 `SECRET_KEY` 读取，未设置时生成并持久化到 `data/.secret_key`（文件权限 600），不再随重启变化 |
| 默认 `admin/admin123`、compose 明文密码 | 首次启动管理员随机密码打印到日志或强制改密；删除 compose 中无用 `MATERIAL_PASSWORD` |
| 生产用 `app.run` | 用 gunicorn（`requirements.txt` 增加 gunicorn，Dockerfile CMD 改 gunicorn 单 worker + 线程，SQLite 写串行） |
| 无审计 | 3.9 `audit_log` |
| 无测试/无 git | 引入 pytest 测试（覆盖 BOM 展开、库存移动、订单确认、委外收发、发货扣减、对账导出），初始化 git 仓库（如用户需要） |
| 无数据库迁移管理 | 保持现有幂等 DDL + 版本表 `schema_version`（轻量），不在本次上 Alembic |

## 7. 分阶段实施与验收

| 阶段 | 内容 | 验收标准 |
|---|---|---|
| 0 地基 | 3.4 库存表 + 主仓/期初迁移；3.5 PO 审批+批次收货；CSRF/SECRET_KEY/gunicorn/审计；pytest 基架 | 库存只能通过 stock_move 变动；收货生成直接可用批次；PO 待审批不能收货；重启后登录态保持；测试全绿 |
| 1 产品与 BOM | `part.item_type`、`product_bom`/`product_bom_line`、产品页 BOM 树、从项目同步（AICM：2207 成品、2205 半成品）、展开函数 | 成品 AICM-NT4K1T → PCBA w/o SW → 元器件 三层能展开出叶子物料与总用量；环引用被拒绝；订单确认后不受 BOM 修改影响 |
| 2 订单与需求 | 客户、销售订单/行、确认生成 demand、齐套/缺口实时计算、预留、计划页 | 建单确认后自动展开；改量/取消正确重算/释放；库存/在途变化反映到缺口 |
| 3 采购联动 | 缺口清单按供应商生成 PO 草稿、引用订单/需求；收货入库刷新齐套 | 一键生成 PO 草稿且金额/数量正确；收货后缺口减少 |
| 4 委外加工 | 委外单、全部叶子一次发料、外协仓、完工入库（分批）、标准耗用扣减与损耗 | 发料后主仓减/外协仓增；收货后成品入主仓、外协物料按标准用量扣减、损耗正确；外协仓库存可见 |
| 5 发货与对账 | 发货单出库、订单状态、按订单行生成客户对账单、确认锁定、Excel 导出 | 不允许超发；部分发货状态正确；对账单金额=订单行本期发货数量×单价；导出文件可打开 |
| 6 追溯与报表 | 单据级追溯：批次 → 委外单 → 发料批次/来源 PO；呆滞、缺料、齐套报表 | 任一批次可追到来源单据及流向；报表数字与流水一致 |

每阶段独立可上线，阶段 0 不改变现有业务行为（除安全修复）。

## 8. 开放问题

无阻塞性开放问题：用户已逐项答复（见 §1、§3、§9）。实施中若发现现有数据异常（如 AICM `level` 缩进跳跃的 PCBA 挂载）在同步预览页给出，由管理员确认。

## 9. 已确定的实现裁量项（供核对的 calls）

- 用户决定：委外一次性发全部叶子物料（不分阶）；单据级追溯；AICM Base Model 成品 + PCBA 半成品，现有项目 BOM 直接引用；损耗率默认 0、可配；不换算单位；成品/半成品沿用命名规则取号；v1 不做质检（收货/完工即入可用批次）；对账按订单行并导出 Excel；委外加工费不管；角色保持 admin/approver/user 不新增。
- 库存净额：订单确认逐层先扣可用库存，剩余再展开 BOM；成品/半成品有库存时先预留成品（§3.3）。
- 预留生命周期：发料/发货核销（`consumed`）、取消/改单释放；在途 PO 不占预留只作提示（§3.3）。
- 订单变更：已确认且未生产/未发货可改（重算）；否则只能取消新建；不允许超发（§3.3）。
- PO 行强制关联 `part`；Excel 导入匹配不到逐行报错；PO 草稿供应商按 AVL 优选 → AVL → 最近 PO → 未指定分组（§3.5）。
- 委外不存默认加工厂，手动选择（§3.6）。
- 产品 BOM 采用显式行存储（快照），「从项目同步」手动触发；AICM 同步规则：跳过根行、`.1` 挂成品、无父的 `..2` PCBA 挂成品、`...3` 挂最近 `..2`（预览确认后写入）（§3.2）。
- 委外完工按 `unit_qty × 收货数量` 从外协仓扣减标准耗用；未耗用部分留外协仓并记 `loss_qty`，完工后可手工核销（§3.6）。
- 对账单按客户+月份汇总已发订单行并冻结明细快照；未税口径；对账确认仅 admin（§3.7、§3.8）。
