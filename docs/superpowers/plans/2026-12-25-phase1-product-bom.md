# Phase 1: 产品与多层 BOM 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给 `part` 增加成品/半成品/包材/原材料类型，建立 `product_bom` / `product_bom_line` 多层 BOM，支持自定义维护、从项目 BOM 预览并显式快照同步（AICM 2207 成品 → 2205 半成品 → 元器件），以及带损耗与环检测的展开函数和 admin 页面。

**Architecture:** 产品就是 `part` 表里 `item_type IN ('成品','半成品')` 的行；BOM 表头/行单独成表，不把订单/需求逻辑塞进现有 `bom_line`（工程/项目 BOM 保持原样）。模型放在新的 `models/products.py`；schema 迁移追加阶段 1 幂等函数；页面是一个新的 `routes/products.py` 蓝图（全部仅 admin）。

**Tech Stack:** Flask 3.1 + SQLite（WAL / `BEGIN IMMEDIATE` 事务）+ Jinja2/Bootstrap 5 + pytest。

**Spec:** `docs/superpowers/specs/2026-12-25-order-production-integration-design.md`（§3.1、§3.2、§5、§7 阶段 1）

## Global Constraints

- 同一 Flask 应用、同一 SQLite 文件；库存变化只能经 `stock_move` 事务更新 `stock_lot.qty` 与主仓缓存 `part.stock_qty`；禁止其他入口写 `stock_qty`。
- v1 不做质检/IQC（无 `qc_status`）；不引入单位换算；数量/金额用 `REAL`，拒绝 NaN/Inf/bool。
- 角色保持 `admin` / `approver` / `user`，不新增角色；本阶段产品页所有路由仅 `admin`（`@admin_required`），未登录跳登录、非 admin 403。
- 所有 POST 表单必须含 CSRF token：`<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`（`tests/test_security.py` 会扫描全部模板）。
- 新表用 `CREATE TABLE IF NOT EXISTS`；新列先 `PRAGMA table_info`（用已有 `ensure_columns`）再 `ALTER TABLE`；`schema_version` 追加版本 2；初始化可重复执行无副作用。
- 语义：`part.item_type` ∈ `成品` / `半成品` / `原材料` / `包材`；大类映射 `成品`→`成品`、`半成品`→`半成品`、`辅材类`→`包材`、其余→`原材料`。
- 成品/半成品内部料号必须由命名规则取号，不允许手填；已有 AICM 零件 2207（`1000180026`）与 2205（`2000220001`）不动。
- 产品 BOM v1 直接维护（admin + `audit_log`）；不与 ECR/ECO 或项目 BOM 上传自动联动；同步是显式手动快照；重同步覆盖对应项目来源产品 BOM 行，绝不删除/覆盖 `custom` 产品 BOM。
- 从项目 BOM 同步按 `bom_line.level` 缩进前导点推导父子；只有 `item_type` 为 `成品`/`半成品` 的当前节点才能成为父节点；同一父下重复子件合并为一行、`qty` 累加、`source_bom_line_id` 取第一条。
- 全部代码、flash、错误提示、页面文案用中文；页面沿用 Bootstrap 5 + `templates/base.html` 风格。
- 测试命令：`venv/bin/python -m pytest ...`（worktree 根目录运行）；每个任务独立 commit 一次。

## Review Focus

1. **项目同步中同一父下重复子件**：预览与写入都必须合并为一行并累加数量（AICM PCBA 下 247 行只有 231 个唯一 part，16 组重复），重复同步幂等，不能撞 `uq_pbom_line`。
2. **缩进跳跃与根物料不一致**：无父 `..2` PCBA 必须作为缩进跳跃在预览显式列出并挂到最近可作父的组件；`level='0'` 根物料不是目标产品时报错且不写任何行。
3. **环、自引用与超深层级**：添加会成环/自引用/已存在子件的行被拒绝且事务回滚无表头副作用；展开在坏数据环或超过 20 层时抛出中文 `ValueError`。
4. **自定义 BOM 保护与来源切换**：无 BOM 首次手工加行 → `source_type='custom'`；手工修改项目来源 BOM 后变为 `custom`、`project_id` 置 `NULL`；随后项目重同步跳过该产品（预览 `skip_custom`、apply 绝不改其行），目标产品本身为 custom 时拒绝同步。
5. **非法数值与坏输入**：qty≤0、NaN/Inf、`loss_rate` 不在 `[0,1]`、空/不存在/重名料号（重名提示用内部料号）、非法分类/空名称都必须中文报错且不产生半成品数据。

---

### Task 1: `part.item_type` 与阶段 1 schema

**Files:**
- Modify: `naming_rules.py`（增加 `ITEM_TYPES` 与映射函数）
- Modify: `models/schema.py`（`init_phase1_schema`）
- Modify: `models/core.py`（`init_db` 调用、`create_material` 支持/推导 `item_type`）
- Modify: `models/__init__.py`（导出 `init_phase1_schema`）
- Test: `tests/test_phase1_item_type.py`

**Interfaces:**
- `naming_rules.ITEM_TYPES: tuple[str, ...] = ('成品', '半成品', '原材料', '包材')`
- `naming_rules.item_type_for_big_name(big_name: str | None) -> str`（成品→成品、半成品→半成品、辅材类→包材、其它→原材料）
- `naming_rules.item_type_for_category(category: str | None, rules=None) -> str`（`rules` 为 `NamingRule` 列表；缺省 `load_naming_rules()`；按 `rule.category == category` 或 `rule.mid_name == category` 找大类；无匹配/空→原材料）
- `models.init_phase1_schema(conn: sqlite3.Connection) -> None`（幂等；`ensure_columns('part', {'item_type': "TEXT NOT NULL DEFAULT '原材料'"})`；建 `product_bom` / `product_bom_line`（含 spec 的 FK 与 `uq_pbom_line` 唯一索引）；AICM 迁移：project `name='AICM'` 的 active `level='0'` 行子件→成品、`level='..2'` 行子件→半成品；`INSERT OR IGNORE schema_version (version) VALUES (2)`。不 commit/close。）
- `models.init_db()`：在 `init_phase0_schema(conn)` 之后、`conn.commit()` 之前调用 `init_phase1_schema(conn)`。
- `models.create_material(project_id, fields)`：`allowed` 增加 `'item_type'`；若显式给了 `item_type` 则必须在 `naming_rules.ITEM_TYPES` 内（否则 `ValueError('无效的物料类型：...')`），否则按 `naming_rules.item_type_for_category(data.get('category'))` 推导；INSERT part 加入 `item_type` 列；空 `internal_pn` 仍存 NULL。

- [ ] **Step 1: 写失败测试** `tests/test_phase1_item_type.py`

```python
from types import SimpleNamespace
import pytest
import models
import naming_rules


def _rules():
    return [
        SimpleNamespace(category='域控', mid_name='域控', big_name='成品'),
        SimpleNamespace(category='PCBA（不带软件）', mid_name='PCBA（不带软件）', big_name='半成品'),
        SimpleNamespace(category='标签', mid_name='标签', big_name='辅材类'),
        SimpleNamespace(category='电容', mid_name='电容', big_name='电子元器件'),
    ]


def test_item_type_mapping():
    r = _rules()
    assert naming_rules.item_type_for_category('域控', r) == '成品'
    assert naming_rules.item_type_for_category('PCBA（不带软件）', r) == '半成品'
    assert naming_rules.item_type_for_category('标签', r) == '包材'
    assert naming_rules.item_type_for_category('电容', r) == '原材料'
    assert naming_rules.item_type_for_category('不存在', r) == '原材料'
    assert naming_rules.item_type_for_category(None, r) == '原材料'


def test_create_material_derives_and_validates_item_type(app, monkeypatch):
    monkeypatch.setattr(naming_rules, 'item_type_for_category',
                        lambda category: '成品' if category == '域控' else '原材料')
    pid = models.create_material(None, {'part_number': 'P1', 'category': '域控'})
    assert models.get_material(pid)['item_type'] == '成品'
    pid2 = models.create_material(None, {'part_number': 'P2', 'category': '电阻'})
    assert models.get_material(pid2)['item_type'] == '原材料'
    pid3 = models.create_material(None, {'part_number': 'P3', 'item_type': '包材'})
    assert models.get_material(pid3)['item_type'] == '包材'
    with pytest.raises(ValueError, match='无效的物料类型'):
        models.create_material(None, {'part_number': 'P4', 'item_type': '乱七八糟'})


def test_phase1_schema_tables_and_version(app):
    conn = models.get_connection()
    cols = {row[1] for row in conn.execute('PRAGMA table_info(part)')}
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert 'item_type' in cols
    assert {'product_bom', 'product_bom_line'} <= tables
    assert conn.execute('SELECT version FROM schema_version').fetchall()
    versions = {row[0] for row in conn.execute('SELECT version FROM schema_version')}
    assert 1 in versions and 2 in versions
    conn.close()


def test_aicm_item_type_migration_idempotent(app):
    root = models.create_material(None, {'part_number': 'AICM-NT4K1T'})
    pcba = models.create_material(None, {'part_number': 'PCBA w/o SW'})
    other = models.create_material(None, {'part_number': 'OTHER'})
    project_id = models.create_project('AICM', '')
    with models.transaction() as conn:
        conn.execute("INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) VALUES (?, ?, '0', 1, 1)", (root, project_id))
        conn.execute("INSERT INTO bom_line (part_id, project_id, level, quantity, is_active) VALUES (?, ?, '..2', 1, 1)", (pcba, project_id))
        models.init_phase1_schema(conn)
        models.init_phase1_schema(conn)
    assert models.get_material(root)['item_type'] == '成品'
    assert models.get_material(pcba)['item_type'] == '半成品'
    assert models.get_material(other)['item_type'] == '原材料'
```

- [ ] **Step 2: 运行确认失败**

Run: `venv/bin/python -m pytest tests/test_phase1_item_type.py -q` — Expected: FAIL（缺少映射函数/列/表）。

- [ ] **Step 3: 按 Interfaces 实现** `naming_rules.py`、`models/schema.py`、`models/core.py`、`models/__init__.py`，注意模组不依赖真实 Excel。

- [ ] **Step 4: 运行确认通过**

Run: `venv/bin/python -m pytest tests/test_phase1_item_type.py tests/test_db_schema.py -q` — Expected: 全 passed；再跑 `venv/bin/python -m pytest -q` 原有 55 个测试不回归。

- [ ] **Step 5: Commit**

```bash
git add naming_rules.py models/schema.py models/core.py models/__init__.py tests/test_phase1_item_type.py
git commit -m "feat: add part item_type and product BOM schema"
```

---

### Task 2: 产品与自定义 BOM 行模型

**Files:**
- Create: `models/products.py`
- Modify: `models/__init__.py`（导出 products 函数）
- Test: `tests/test_product_bom_models.py`

**Interfaces:**
- 常量 `PRODUCT_ITEM_TYPES = ('成品', '半成品')`
- `get_products(search: str = '', item_type: str | None = None) -> list[dict]`：只返回 `part.item_type IN ('成品','半成品')`；可按 item_type 精确过滤；search 模糊匹配 `internal_pn`/`part_number`/`description`；每行至少含 part 字段以及 `bom_source_type`（`None`/`'project'`/`'custom'`）、`bom_line_count`；按 `id DESC`。
- `get_product(product_part_id: int) -> dict | None`：`part` 行，仅当 `item_type` 为产品类型；不存在返回 `None`。
- `create_product(category: str, part_number: str, description: str = '', unit: str = 'PCS', notes: str = '', created_by: int | None = None) -> int`：校验 `part_number.strip()` 非空（`ValueError('名称不能为空')`）；查 `category` 表 `mid_name=category`，缺失 `ValueError('分类不存在')`；`item_type_for_big_name(big_name)` 必须是成品/半成品（否则 `ValueError('只能创建成品或半成品')`）；调 `generate_internal_pn(category)` 得内部料号（空 `ValueError('分类未配置取号规则')`）；调用 `create_material(None, {... item_type, internal_pn, approval_status: 'approved', category, part_number, description: description.strip() or part_number.strip(), unit, notes, created_by})`；空描述回退 part_number；`IntegrityError` → `ValueError('内部料号冲突，请重试')`；`record_audit(created_by, 'part', pid, 'create', {'item_type': item_type})`；返回 part.id。不允许接收手填内部料号。
- `get_product_bom(product_part_id: int) -> dict | None`
- `get_product_bom_lines(product_part_id: int) -> list[dict]`：join `part` 后字段 `id, product_part_id, child_part_id, qty, loss_rate, notes, sort_order, source_bom_line_id, part_number, internal_pn, description, unit, item_type`；`ORDER BY l.sort_order, l.id`。
- `resolve_part_identifier(identifier: str | None) -> dict | None`：公开函数（自开连接）；先精确 `internal_pn`，无记录再 `part_number`；多个匹配 `ValueError`（part_number 重名提示 `料号 {id} 匹配到多个物料主档，请使用内部料号`）；空/无匹配 `None`。
- `add_product_bom_line(product_part_id: int, child_identifier: str, qty: float | str = 1.0, loss_rate: float | str = 0.0, notes: str = '', user_id: int | None = None) -> int`：
  - 产品存在且 `item_type` ∈ 产品类型；`qty` 解析为有限 float 且 `> 0`（错误 `用量必须是大于 0 的数字`）；`loss_rate` 解析为有限 float 且 `0 <= x <= 1`（错误 `损耗率必须是 0 到 1 之间的数字`）；拒绝 bool/None/NaN/Inf。
  - 解析子件（用同一事务连接内部 helper）；空/不存在 `ValueError('子件料号不存在')`；子件==产品 `ValueError('BOM 不能包含产品自身')`；已存在同子件 `ValueError('该子件已存在')`；从子件沿 `product_bom_line` 向下 DFS 如能到产品 `ValueError('BOM 存在循环引用，不能添加该子件')`。
  - 表头不存在时 `INSERT product_bom(product_part_id, source_type='custom', project_id NULL, updated_by, updated_at)`；存在时改为 `source_type='custom', project_id=NULL, updated_by, updated_at=CURRENT_TIMESTAMP`；已有 `product_bom` 行保留。
  - 新行 `sort_order = COALESCE(MAX(sort_order),0)+1`；写 `log_audit(conn, user_id, 'product_bom', product_part_id, 'add_line', {...})`（参数名按 `models/audit.py` 实际签名）；返回新行 id。整个操作在单次 `transaction()` 内。
- `delete_product_bom_line(line_id: int, product_part_id: int | None = None, user_id: int | None = None) -> None`：不存在或与传入 `product_part_id` 不匹配 → `ValueError`；删除行；若该产品 BOM 行删空则删除 `product_bom` 表头；写 `log_audit(..., 'product_bom', product_part_id, 'delete_line', {'line_id': line_id, 'child_part_id': ...})`；事务内。

- [ ] **Step 1: 写失败测试** `tests/test_product_bom_models.py`（覆盖：`get_products/get_product` 过滤；seed `category`（`big_code,big_name,mid_code,mid_name,sub_code,sub_name,prefix,example,has_attr,last_seq`）后 `create_product` 自动取 10 位内部料号、`item_type`/`approval_status='approved'`；空名/不存在分类/原材料分类被拒；`add` 新行并生成 custom 表头、重复/自引用/环/非法 qty（0、-1、nan、inf）/非法 loss（-0.1、1.1）拒绝且无写入；已有项目来源 BOM 手工加行后表头变 custom 且 `project_id IS NULL`；删除最后一行清空表头；`resolve_part_identifier` 内部料号优先、part_number 重名报错含“内部料号”）。核心断言示例：

```python
def test_create_product_uses_naming_sequence(app):
    with models.transaction() as conn:
        conn.execute("""INSERT INTO category (big_code,big_name,mid_code,mid_name,sub_code,sub_name,prefix,example,has_attr,last_seq)
                        VALUES ('10','成品','00','域控','18','域控','100018','',0,0)""")
    pid = models.create_product('域控', 'AICM 成品', description='', created_by=1)
    p = models.get_product(pid)
    assert p['item_type'] == '成品' and p['internal_pn'].startswith('100018')
    assert len(p['internal_pn']) == 10 and p['approval_status'] == 'approved'


def test_add_line_cycle_self_and_bad_numbers(app):
    a = models.create_material(None, {'part_number': 'PROD-A', 'item_type': '成品', 'approval_status': 'approved'})
    pid_pcba = models.create_material(None, {'part_number': 'PCBA-B', 'item_type': '半成品', 'approval_status': 'approved'})
    models.create_material(None, {'part_number': 'R-LEAF', 'approval_status': 'approved'})
    models.add_product_bom_line(a, 'PCBA-B', qty=2)
    with pytest.raises(ValueError, match='循环'):
        models.add_product_bom_line(pid_pcba, 'PROD-A', qty=1)
    with pytest.raises(ValueError, match='自身'):
        models.add_product_bom_line(a, 'PROD-A')
    with pytest.raises(ValueError, match='大于 0'):
        models.add_product_bom_line(a, 'R-LEAF', qty='nan')
```

- [ ] **Step 2: 运行确认失败** `venv/bin/python -m pytest tests/test_product_bom_models.py -q`

- [ ] **Step 3: 实现** `models/products.py`（不依赖 routes；避免顶层循环 import：需要 core 函数时 `from .core import ...` 安全），在 `models/__init__.py` 追加 `from .products import *`（`products.py` 定义 `__all__`）。

- [ ] **Step 4: 运行确认通过** `venv/bin/python -m pytest tests/test_product_bom_models.py tests/test_phase1_item_type.py -q`；全量 `pytest -q` 不回归。

- [ ] **Step 5: Commit**

```bash
git add models/products.py models/__init__.py tests/test_product_bom_models.py
git commit -m "feat: product BOM models and custom line editing"
```

---

### Task 3: BOM 展开与项目同步（预览/应用）

**Files:**
- Modify: `models/products.py`
- Modify: `models/__init__.py`（已 `from .products import *`，确保新函数导出）
- Test: `tests/test_product_bom_expand_sync.py`

**Interfaces:**
- `expand_product_bom(product_part_id: int, qty: float = 1.0) -> list[dict]`：
  - 校验产品存在且为产品类型、qty 为有限数且 >0；无 BOM 行 → `[]`。
  - 递归：若 child 自己有 `product_bom_line` 行则组件递归，否则叶子；公式 `child_need = need * line.qty * (1 + line.loss_rate)`；路径中再次遇到同一 part → `ValueError('BOM 存在循环引用')`；递归层数（root 为第 0 层，子件为第 1 层起）超过 20 → `ValueError('BOM 层级超过 20 层')`。
  - 叶子按 `part_id` 聚合，返回列表（按 part_id）每项：`part_id, internal_pn, part_number, description, unit, item_type, qty`（总用量）。
- `preview_project_bom_sync(project_id: int, product_part_id: int) -> dict`（自开连接；内部 `_preview_project_bom_sync(conn, ...)` 供 apply 复用）：
  - 校验 project 存在（`ValueError('项目不存在')`）与产品存在（`ValueError('产品不存在或不是成品/半成品')`）。
  - 目标产品已有 `product_bom.source_type='custom'` → 返回 `target_custom=True`、`groups=[]`、`indent_jumps=[]`、`skip_custom=[]`、`target_blocked_reason='该产品 BOM 为自定义来源，不能从项目同步'`。
  - 读 active `bom_line`（`is_active=1 ORDER BY id`）join part；`level` 深度 = 前导 `.` 数量；`level='0'` 行跳过：若其 `part_id != product_part_id` 则 `ValueError('项目 BOM 根物料与产品不一致')`；无 `level='0'` 时以目标产品作为 0 层根。
  - 栈初始 `[(0, product_part_id)]`；非根行按 `depth` 弹栈直到栈顶深度 `< depth`；父节点取栈顶；`depth > 父深度 + 1` 记录 `indent_jumps` 项（`bom_line_id, part_number, parent_part_number, level, message`，message 含「缩进跳跃」）；行加入父产品 group 的 `lines`，同父同 child 合并（`qty` 相加，`merged_count` 累加，`source_bom_line_id` 保留第一条），`sort_order` 按首次出现递增；若该行 part 的 `item_type` 为成品/半成品则把 `(depth, part_id)` 压栈。
  - 对每个将写入的 group 产品，若其已有 `product_bom.source_type='custom'` → 从 `groups` 移除并加入 `skip_custom`（含 `product_part_id, part_number, description`）；custom 产品原有 BOM 行不被改。
  - 返回：
```python
{
  'project_id': project_id, 'project_name': project['name'], 'product_part_id': product_part_id,
  'target_custom': False, 'target_blocked_reason': '',
  'groups': [{'product_part_id', 'internal_pn', 'part_number', 'description', 'item_type',
              'lines': [{'child_part_id', 'internal_pn', 'part_number', 'description', 'unit',
                         'item_type', 'qty', 'merged_count', 'source_bom_line_id', 'sort_order'}]}],
  'indent_jumps': [{'bom_line_id', 'part_number', 'parent_part_number', 'level', 'message'}],
  'skip_custom': [{'product_part_id', 'part_number', 'description'}],
}
```
- `apply_project_bom_sync(project_id: int, product_part_id: int, user_id: int | None = None) -> dict`：
  - 单次 `transaction()` 内重新 `_preview`；`target_custom` → `ValueError(target_blocked_reason)`；`groups` 为空 → `ValueError('没有可同步的 BOM 行')`。
  - 对 `groups` 每个产品 upsert `product_bom`：不存在 insert `source_type='project', project_id, updated_by=user_id, updated_at=CURRENT_TIMESTAMP`；存在（非 custom，因为 custom 已过滤）update `source_type='project', project_id, updated_by, updated_at`；随后 `DELETE FROM product_bom_line WHERE product_part_id=?` 并 INSERT 每组行（`qty`、`loss_rate=0`、`notes=''`、`sort_order`、`source_bom_line_id`）。
  - 写一条 `log_audit(conn, user_id, 'product_bom', product_part_id, 'sync_project', {'project_id':..., 'product_part_ids': [...], 'group_count':..., 'line_count':...})`。
  - 返回 preview 字段加上 `group_count`、`line_count`、`product_part_ids`。不修改 `skip_custom` 产品表头/行。

- [ ] **Step 1: 写失败测试** `tests/test_product_bom_expand_sync.py`（自造 AICM 形状：root 成品 `level='0'`；2 个 `.1` 原料直接件；无 `.1` 父行的 `..2` PCBA 半成品；`...3` 原料含 2 行重复子件）。断言 preview 两 groups、重复子件合并数量、`indent_jumps` 中为 PCBA、PCBA group 有 2 个 line（重复合并 3+5=8）；apply 写两棵 `product_bom`、`source_type='project'`、行数/数量正确的；重复 apply 幂等；custom PCBA 时 preview `skip_custom` 且 apply 保留其自定义行；目标 custom 时 preview `target_custom` / apply 抛错；根 level 0 指向别的 part 时抛「根物料」错误；`expand_product_bom` 返回聚合叶子与损耗计算（如 root→A qty2、A→X qty3 loss 0.1、root→X qty1 → X 总 7.6）、无 BOM 返回 `[]`、手工 raw SQL 造环报「循环」、22 个产品链报「超过 20 层」。

- [ ] **Step 2: 运行确认失败** `venv/bin/python -m pytest tests/test_product_bom_expand_sync.py -q`

- [ ] **Step 3: 实现** `models/products.py` 中的展开与同步函数。

- [ ] **Step 4: 运行确认通过** `venv/bin/python -m pytest tests/test_product_bom_expand_sync.py tests/test_product_bom_models.py -q`；全量 `pytest -q` 不回归。

- [ ] **Step 5: Commit**

```bash
git add models/products.py tests/test_product_bom_expand_sync.py
git commit -m "feat: product BOM expansion and project sync"
```

---

### Task 4: 产品与 BOM 路由、模板与导航

**Files:**
- Create: `routes/products.py`, `templates/product_list.html`, `templates/product_new.html`, `templates/product_detail.html`, `templates/product_sync.html`
- Modify: `app.py`（注册 `products_bp`）, `templates/base.html`（admin 导航「产品与 BOM」）, `tests/test_product_routes.py`（新建）

**Interfaces:**
- `products_bp = Blueprint('products', __name__)`；`app.create_app` 注册；所有路由 `@admin_required`。
- `GET /products` → `product_list.html`（参数 `search`、`item_type`；调用 `get_products`）。
- `GET/POST /products/new` → `product_new.html`：GET 传 `categories`（`get_categories()` 中 `big_name` 映射为成品/半成品的分类）；POST 取 `category, part_number, description, unit, notes` 调 `create_product(..., created_by=session['user_id'])`；ValueError → `flash(str(e), 'error')` 重定向 new；成功 → flash `产品已创建` 重定向 detail。
- `GET /products/<int:product_id>` → `product_detail.html` 传 `product, bom, lines, projects, expanded`；无产品 404；`?expand=1` 时调用 `expand_product_bom(product_id)`，ValueError flash 后 `expanded=None`，正常为叶子列表（空 BOM 也显示 `expanded=[]`）。
- `POST /products/<int:product_id>`：`action='add_line'` 取 `child_identifier, qty, loss_rate, notes` 调 `add_product_bom_line(..., user_id=session['user_id'])`；`action='delete_line'` 取 `line_id`（int）调 `delete_product_bom_line(line_id, product_part_id=product_id, user_id=session['user_id'])`；ValueError 统一 flash error；成功 flash `BOM 行已添加` / `BOM 行已删除`；重定向 detail。
- `GET /products/<int:product_id>/sync`：参数 `project_id`（int）；未给则尝试取当前 `bom.project_id`，仍无 → flash error `请选择要同步的项目` 重定向 detail；调 `preview_project_bom_sync(project_id, product_id)`；ValueError → flash error 重定向 detail；渲染 `product_sync.html`（`product, preview, project_id`）。
- `POST /products/<int:product_id>/sync`：取 form `project_id`（int，缺失 flash error 重定向 detail）；调 `apply_project_bom_sync(project_id, product_id, user_id=session['user_id'])`；成功 flash `已同步 {group_count} 个产品 / {line_count} 行` 重定向 detail；ValueError flash error 重定向 detail。
- 模板要点：
  - `product_list.html`：搜索表单（GET）、类型筛选、新建产品链接、产品表（内部料号/名称/描述/类型/分类/BOM 来源显示 来自项目/自定义/未维护/BOM 行数/查看详情）。
  - `product_new.html`：POST 表单含 `csrf_token`、分类 select（可 optgroup 按 big_name）、名称（part_number）必填、描述、单位、备注。
  - `product_detail.html`：产品信息、来源标记、BOM 行表、新增行 POST 表单（`action=add_line`，`child_identifier` 支持料号/内部料号，`qty`/`loss_rate` 数字 `step="any"`）、每行删除 POST 表单（`action=delete_line` + hidden `line_id`）、从项目同步 GET 表单（select 项目 `project_id`，按钮「预览同步」）、展开链接 `?expand=1` 与展开结果表（内部料号/料号/描述/单位/类型/总用量）。所有 POST 表单含 `csrf_token`。
  - `product_sync.html`：展示项目名、按分组展示将写入的父产品及其子件行（内部料号/料号/描述/单位/用量，`merged_count>1` 标注已合并）、`indent_jumps` warning 列表（含「缩进跳跃」）、`skip_custom` 提示跳过自定义 BOM 产品；非 target_custom 时提供确认 POST 表单（hidden `csrf_token` + hidden `project_id`）以及返回详情链接；target_custom 时显示错误提示且不提供确认表单。
  - `base.html`：`current_user and current_user.role == 'admin'` 时显示「产品与 BOM」链接 `url_for('products.list_products')`。
- `tests/test_product_routes.py`：未登录 GET `/products` 重定向登录；普通用户 GET/POST 均 403；admin 访问列表页 200；seed category 后创建产品（POST `/products/new`）成功且 DB 中 `item_type` 正确、内部料号自动生成、`approval_status='approved'`；空名称/非法分类 flash 报错无新产品；详情页 404/200；add_line 成功后出现于页面/DB，重复/环/非法数量被拒并显示错误；delete_line；sync GET 预览显示缩进跳跃与自定义跳过产品；POST sync 写入两棵 product_bom 且幂等；`?expand=1` 页面显示叶子与总用量；target custom 同步报错不写。

- [ ] **Step 1: 写失败测试** `tests/test_product_routes.py`（使用 `make_user(..., role='admin')` + `login`；category seed helper；至少一个 POST CSRF 检查由 test_security 自动覆盖全模板；用 `follow_redirects=True` 检查中文 flash）。

- [ ] **Step 2: 运行确认失败** `venv/bin/python -m pytest tests/test_product_routes.py -q`

- [ ] **Step 3: 实现** `routes/products.py`、四个模板、`app.py` 注册、`base.html` 导航。

- [ ] **Step 4: 运行确认通过** `venv/bin/python -m pytest tests/test_product_routes.py tests/test_security.py -q`；全量 `pytest -q` 不回归。

- [ ] **Step 5: Commit**

```bash
git add routes/products.py app.py templates/base.html templates/product_list.html templates/product_new.html templates/product_detail.html templates/product_sync.html tests/test_product_routes.py
git commit -m "feat: product BOM routes and templates"
```

---

### Task 5: AICM 形状端到端验收与全量验证

**Files:**
- Create: `tests/test_phase1_acceptance.py`
- 如需仅修复验收暴露的问题，可修改对应实现/测试；不新增无关功能。

**Interfaces:**
- 使用 Task 1-4 的全部模型与路由；不引入新的生产接口。

- [ ] **Step 1: 写验收测试** `tests/test_phase1_acceptance.py`

```
构造（直接 model 或 raw SQL）：
- category 行：域控（成品，prefix 100018）、PCBA（不带软件）（半成品，prefix 200018）
- project AICM
- root 成品 AICM-NT4K1T，直接件 leaf_a/leaf_b（原材料 = 电容/电阻）
- PCBA 半成品 PCBA w/o SW
- bom_line：root level '0' qty 1；leaf_a '.1' qty 2；leaf_b '.1' qty 4；
  PCBA '..2' qty 1；leaf_x '...3' qty 3；leaf_x '...3' qty 5（重复合并为 8）；leaf_y '...3' qty 10
断言：
1) admin 登录；GET /products/<root>/sync?project_id=<AICM> 200，页面含 PCBA 料号与“缩进跳跃”
2) POST /products/<root>/sync project_id 后 DB：product_bom 表头 root 与 PCBA 均 source_type='project'；
   root 行=leaf_a(2)+leaf_b(4)+PCBA(1)；PCBA 行=leaf_x(8)+leaf_y(10)，loss_rate=0
3) expand_product_bom(root) 聚合叶子：leaf_a 2, leaf_b 4, leaf_x 8, leaf_y 10（共 4 叶）
4) 再 POST 同步一次幂等：行数/数量不变
5) 管理员 POST /products/<PCBA> add_line 加新料 leaf_z 后，PCBA.source_type 变 'custom'；
   GET root sync 预览含“跳过自定义”与 PCBA；再次 POST root sync 后 PCBA 的 leaf_z 保留且行数不变
6) GET /products/<root>?expand=1 200，页面显示叶子内部料号；展开结果与预期总量一致
7) 清理/合法输入正常
```

- [ ] **Step 2: 运行验收测试确认（TDD 红/绿按实际实现状态；若已绿则记录通过输出）** `venv/bin/python -m pytest tests/test_phase1_acceptance.py -q`

- [ ] **Step 3: 全量验证**

Run:
`venv/bin/python -m pytest -q`
Run:
`venv/bin/python -c "import app, models; print('ok')"`
Expected: 全量全 passed；输出 `ok`。若失败，定位并修复（不得削弱验收断言），记录到报告。

- [ ] **Step 4: Commit**

```bash
git add tests/test_phase1_acceptance.py
git commit -m "test: phase 1 AICM-shaped acceptance"
```
