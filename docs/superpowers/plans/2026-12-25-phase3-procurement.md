# Phase 3: 采购联动（缺口分组生成 PO 草稿）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把已确认订单的实时缺口按「优选 AVL → 任意合格 AVL → 最近一次未取消 PO 的供应商 → 未指定供应商」分组汇总，在计划页生成可编辑单价、可为每组指定供应商的采购订单草稿预览，并在一个事务内保存为 `purchase_order(source_type='shortage')` 待审批单；随后沿用现有审批/收货流程让缺口随到货自动减少。

**Architecture:** 延续同一 Flask 应用 + SQLite + `models/` 包。新增 `models/planning.py`（只负责缺口汇总、供应商建议、按组原子生成 PO 草稿，不依赖 routes），复用 `models/demand.py` 的缺口查询和 `models/purchasing.py` 的 `_create_po`（同连接事务内）。`routes/planning.py` 增加 `POST /planning/po-draft`（一次 POST 做预览或保存，表单 `action=save` 区分），新增 `templates/po_draft.html`，`templates/planning.html` 增加「生成采购订单草稿」按钮。**不新增表/列，schema 保持 v3。**

**Tech Stack:** Flask 3.1, SQLite (WAL / `BEGIN IMMEDIATE` transaction), Jinja2/Bootstrap 5, pytest.

**Spec:** `docs/superpowers/specs/2026-12-25-order-production-integration-design.md`（§3.5 采购改造、§4.1 订单主流程第 3–4 步、§5 路由、§7 阶段 3、§9）

## Global Constraints

- 同一 Flask 应用 + SQLite；所有跨表写入单一 `models.transaction()`（`BEGIN IMMEDIATE`），失败整体回滚（多个 PO 组也不能部分创建）。
- 库存变化只能经 `stock_move` 同一事务内更新 `stock_lot.qty` 与主仓缓存 `part.stock_qty`；本阶段不新增直接写 `stock_qty` 的代码。
- v1 无质检（无 `qc_status`）、不引入单位换算；金额/数量用 `REAL`，拒绝 bool/None/空白（单价空白按 0 仅用于表单默认）、NaN/Inf/非数字；数量必须 > 0，单价必须 >= 0。
- 角色保持 `admin` / `approver` / `user`；`/planning` 与 `/planning/po-draft` 仅 `@login_required`（普通用户可用）。PO 审批/取消权限不变（admin/approver）。
- 缺口仍只来自 `get_shortages()`（`sales_order.status='已确认'` 且 `open_qty > 1e-9`）；在途 PO 只作提示，**绝不**从缺口数量中扣除，也不写预留。
- PO 状态机不变：草稿生成为 `待审批`，`source_type='shortage'`，`source_ref` 记录贡献订单号；PO 行必须关联 `material_id`；审批/收货流程沿用阶段 0/2 实现（`receive_po` 已在事务内刷新预留）。
- DDL 无新增；schema_version 保持 3（不插入版本 4）。
- 所有新增/修改的 POST 表单必须含 `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`；模板只用 Jinja 自动转义，禁止 `|safe`。
- 全部代码、flash、错误提示、页面文案中文；Bootstrap 5 风格沿用 `base.html`。
- 测试命令统一 `venv/bin/python -m pytest ...`；每个任务独立 commit。

## Review Focus

1. **供应商优先级的每一级与资格过滤**：同一物料有多个 AVL（含 `考察中`/`停用`、优选与非优选）时，必须选 `status='合格'` 且 `is_preferred=1` 的；无合格优选则选任一 `status='合格'` AVL；无合格 AVL 时才选最近一次**未取消** PO 的供应商；最近 PO 已取消不能作为建议；都没有进入「未指定供应商」分组。测试：Task 1 `test_shortage_draft_supplier_precedence_and_grouping`。
2. **缺口聚合与回溯**：同一物料跨多个已确认订单的缺口合并成一条 PO 行、数量为缺口之和；每组的 `source_ref` 含全部贡献订单号；在途 PO 不减少采购草稿数量；无缺口返回空草稿且不生成空 PO。测试：Task 1 `test_shortage_draft_aggregates_orders_and_ignores_in_transit`、Task 2 空缺口路由测试。
3. **每组必须指定供应商 + 多 PO 原子性**：未指定分组或任一 supplier 为空/非法/越界 ID 时必须中文 `ValueError`，零 PO、零 PO 行、零审计；两个分组中第二个供应商不存在时第一个也不能落库；每组生成一张待审批 PO，单价可覆盖，金额=Σ(数量×单价)。测试：Task 1 `test_create_shortage_po_drafts_is_atomic_and_totals_correct`、`test_create_shortage_po_drafts_rejects_missing_supplier_and_bad_prices`。
4. **收货回写缺口**：生成的 PO 草稿经现有审批/部分收货/全量收货后，规划缺口实时减少至消失、齐套状态变已齐套；不新增重复刷新或直接写库存。测试：Task 3 AICM 无关的端到端 HTTP 验收。
5. **表单鲁棒性与转义**：未登录重定向登录；无缺口预览提示后重定向；缺少/畸形 `group_key[]`/`group_supplier[]`、非法/负/NaN 单价、巨大 part/supplier ID 不 500 且不落库；所有新 POST 表单有 CSRF、模板自动转义。测试：Task 2 路由测试 + `tests/test_security.py` 模板扫描。

---

### Task 1: 缺口分组与 PO 草稿模型

**Files:**
- Modify: `models/demand.py`（抽取连接内缺口查询 `_get_shortages(conn, order_id=None)`；公开 `get_shortages` 行为不变）
- Create: `models/planning.py`
- Modify: `models/__init__.py`（追加 `from .planning import *`）
- Test: `tests/test_phase3_procurement_models.py`

**Interfaces:**
- `models.demand._get_shortages(conn, order_id: int | None = None) -> list[dict]`：内部 helper，用传入连接执行现有缺口 SQL/计算（含 `_in_transit_qty`），不连接、不关闭；`get_shortages(order_id=None)` 改为开连接调用它并关闭。返回字段与现有完全一致。
- `models.planning.UNSPECIFIED_GROUP_KEY = 'unspecified'`
- `models.planning.get_shortage_po_draft() -> dict`：自开连接只读，返回：
```python
{
  'groups': [
    {
      'group_key': 'supplier:<supplier_id>' | 'unspecified',
      'supplier_id': int | None,              # 建议供应商 id；未指定为 None
      'supplier_name': str,                    # 未指定时为 '未指定供应商'
      'is_unspecified': bool,
      'order_nos': list[str],                  # 去重排序的贡献订单号
      'source_ref': str,                       # ', '.join(order_nos)
      'items': [
        {
          'part_id': int, 'internal_pn': str, 'part_number': str,
          'description': str, 'unit': str,
          'quantity': float,                   # 该组内该物料缺口合计
          'unit_price': float,                 # 主档 part.unit_price 有限的 >=0 值，否则 0.0
          'amount': float,                     # quantity * unit_price
          'demands': [                         # 该物料所有缺口需求行明细
            {'demand_id': int, 'order_id': int, 'order_no': str,
             'customer_name': str, 'required_date': str, 'gap_qty': float}
          ],
        }
      ],
    }
  ],
  'part_count': int,                           # 所有组内不同 part 行数
  'total_qty': float,                          # 所有项数量合计
}
```
  - 分组算法：对 `_get_shortages(conn)` 中每个缺口解析 `_suggest_supplier_id(conn, part_id)` 并缓存；按该结果归组（`None` → `unspecified`/未指定供应商）；同组同 `part_id` 合并：`quantity += gap_qty`，收集 demand 明细；组按 `supplier_id` 升序、未指定组排最后；组内 items 按 `part_id` 升序；订单号去重排序。若某敏感名字（如 supplier 名）为空用 `''`。
  - `_suggest_supplier_id(conn, part_id: int) -> int | None`：
    1. `SELECT supplier_id FROM avl WHERE part_id = ? AND status = '合格' ORDER BY is_preferred DESC, id ASC LIMIT 1`；
    2. 若无：`SELECT po.supplier_id FROM purchase_order_item i JOIN purchase_order po ON po.id = i.po_id WHERE i.material_id = ? AND po.status != '已取消' ORDER BY po.id DESC, i.id DESC LIMIT 1`（按 `po.id DESC, i.id DESC` 取最近一次未取消 PO）；
    3. 否则 `None`。忽略 `考察中`/`停用` AVL。
  - `models.planning.create_shortage_po_drafts(group_assignments: dict[str, int | str | None], unit_prices: dict[int, float | str] | None = None, user_id: int | None = None) -> list[dict]`：
    - 单事务 `with transaction() as conn:`，先用同一 conn 计算 `_build_shortage_po_draft(conn)`（与 `get_shortage_po_draft` 相同内部实现，避免二次连接/竞态）。若 `groups` 为空抛 `ValueError('当前没有缺口，无法生成采购订单草稿')`。
    - 校验 `group_assignments` 为 dict；对每个 group 取其 `group_key`：
      - 值缺失/`None`/空串/空白 → `ValueError(f'请为分组「{label}」指定供应商')`，`label = group['supplier_name']`（未指定组 label 即 `未指定供应商`）。
      - 非合法有符号 64 位整数（bool/非数字/越界）→ `ValueError(f'分组「{label}」的供应商无效')`。
      - 供应商不存在由 `_create_po` 抛 `ValueError('供应商不存在')`；事务回滚所有组。
    - 校验单价：对每个 item，若 `unit_prices` 提供了 `part_id` 键：空白/None 视为 `0.0`；否则必须是有限非负数字（拒绝 bool、非数字、NaN/Inf、负数），非法抛 `ValueError(f'{part_number} 单价格式错误')` 或 `ValueError(f'{part_number} 单价不能为负数')`；未提供则用 item 默认 `unit_price`。
    - 对每个 group 调用 `from .purchasing import _create_po`：`_create_po(conn, supplier_id, None, [{'material_id': it['part_id'], 'description': it['description'], 'quantity': it['quantity'], 'unit_price': price}, ...], notes='缺口采购草稿', created_by=parsed_user_id, source_type='shortage', source_ref=group['source_ref'])`；`user_id` 非 None 时须为合法 64 位整数（否则 `ValueError('用户ID无效')`）。
    - 返回按创建顺序的列表项：`{'po_id': int, 'order_number': str, 'supplier_id': int, 'supplier_name': str, 'total_amount': float, 'item_count': int, 'source_ref': str}`；任何异常事务回滚。
    - 每组独立一张 PO（即使操作员给两个组选了同一供应商也创建两张，不合并）。
  - `models/planning.__all__ = ['UNSPECIFIED_GROUP_KEY', 'get_shortage_po_draft', 'create_shortage_po_drafts']`。

- [ ] **Step 1: 写失败测试** `tests/test_phase3_procurement_models.py`

```python
import pytest
import models


def _confirmed_gap(app, make_part):
    fg = make_part('FG-P3', item_type='成品')
    r_pref = make_part('R-PREF', unit_price=1.5)
    r_avl = make_part('R-AVL', unit_price=2.0)
    r_last = make_part('R-LAST', unit_price=3.0)
    r_none = make_part('R-NONE', unit_price=4.0)
    models.add_product_bom_line(fg, 'R-PREF', qty=2)
    models.add_product_bom_line(fg, 'R-AVL', qty=3)
    models.add_product_bom_line(fg, 'R-LAST', qty=4)
    models.add_product_bom_line(fg, 'R-NONE', qty=5)
    cid = models.create_customer('客户P3')
    o1, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 1}])
    o2, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 2}])
    models.confirm_sales_order(o1, 1)
    models.confirm_sales_order(o2, 1)
    return fg, r_pref, r_avl, r_last, r_none, o1, o2


def test_shortage_draft_supplier_precedence_and_grouping(app, make_part, make_supplier):
    fg, r_pref, r_avl, r_last, r_none, o1, o2 = _confirmed_gap(app, make_part)
    s_pref = make_supplier('供应商优选')
    s_plain = make_supplier('供应商普通')
    s_avl = make_supplier('供应商AVL')
    s_last = make_supplier('供应商历史')
    s_dead = make_supplier('供应商停用')
    s_cancel = make_supplier('供应商已取消')
    models.add_avl(r_pref, s_plain, status='合格')
    models.add_avl(r_pref, s_pref, is_preferred=True, status='合格')
    models.add_avl(r_avl, s_avl, status='合格')
    models.add_avl(r_last, s_dead, status='停用')
    # 历史 PO：旧的非取消单 + 更新的已取消单（取消单不能作为最近建议）
    models.create_po(s_last, None, [{'material_id': r_last, 'quantity': 1}])
    po_cancel, _ = models.create_po(s_cancel, None, [{'material_id': r_last, 'quantity': 1}])
    models.cancel_po(po_cancel, 1)
    draft = models.get_shortage_po_draft()
    groups = {g['group_key']: g for g in draft['groups']}
    assert groups[f'supplier:{s_pref}']['items'][0]['part_id'] == r_pref
    assert groups[f'supplier:{s_avl}']['items'][0]['part_id'] == r_avl
    assert groups[f'supplier:{s_last}']['items'][0]['part_id'] == r_last
    assert groups['unspecified']['items'][0]['part_id'] == r_none
    assert draft['groups'][-1]['group_key'] == 'unspecified'
    assert draft['groups'][-1]['supplier_id'] is None
    assert draft['groups'][-1]['supplier_name'] == '未指定供应商'
    chosen_suppliers = {g['supplier_id'] for g in draft['groups'] if g['supplier_id'] is not None}
    assert s_plain not in chosen_suppliers and s_dead not in chosen_suppliers and s_cancel not in chosen_suppliers


def test_shortage_draft_aggregates_orders_and_ignores_in_transit(app, make_part, make_supplier):
    fg, r_pref, r_avl, r_last, r_none, o1, o2 = _confirmed_gap(app, make_part)
    s_pref = make_supplier('供应商优选')
    models.add_avl(r_pref, s_pref, is_preferred=True)
    po_id, _ = models.create_po(s_pref, None, [
        {'material_id': r_pref, 'quantity': 99, 'unit_price': 1},
    ], expected_at='2026-12-01')
    models.approve_po(po_id, 1)
    draft = models.get_shortage_po_draft()
    group = next(g for g in draft['groups'] if g['group_key'] == f'supplier:{s_pref}')
    item = group['items'][0]
    assert item['quantity'] == pytest.approx(6.0)   # qty (1+2) * BOM 2
    assert item['unit_price'] == 1.5 and item['amount'] == pytest.approx(9.0)
    assert len(item['demands']) == 2
    assert [d['order_no'] for d in item['demands']] == sorted(d['order_no'] for d in item['demands'])
    assert models.get_sales_order(o1)['order_no'] in group['source_ref']
    assert models.get_sales_order(o2)['order_no'] in group['source_ref']
    # 在途 PO 99 不冲减缺口 6
    assert group['source_ref'] == ', '.join(sorted([models.get_sales_order(o1)['order_no'], models.get_sales_order(o2)['order_no']]))
    assert draft['part_count'] == 4
    assert draft['total_qty'] == pytest.approx(6.0 + 9.0 + 12.0 + 15.0)


def test_shortage_draft_empty_when_no_confirmed_gap(app, make_part):
    make_part('FG-NONE', item_type='成品')
    assert models.get_shortage_po_draft() == {'groups': [], 'part_count': 0, 'total_qty': 0.0}


def test_create_shortage_po_drafts_is_atomic_and_totals_correct(app, make_part, make_supplier):
    fg, r_pref, r_avl, r_last, r_none, o1, o2 = _confirmed_gap(app, make_part)
    s_pref = make_supplier('供应商优选')
    s_manual = make_supplier('供应商手工')
    models.add_avl(r_pref, s_pref, is_preferred=True)
    draft = models.get_shortage_po_draft()
    keys = [g['group_key'] for g in draft['groups']]
    assignments = {k: (s_manual if k == 'unspecified' else s_pref) for k in keys}
    prices = {r_pref: '2.5', r_none: '1.25'}  # 其余用主档默认价
    created = models.create_shortage_po_drafts(assignments, prices, user_id=1)
    assert len(created) == len(keys) >= 4
    pos, total = models.get_pos(status='待审批')
    assert total == len(keys)
    by_supplier = {po['supplier_id']: po for po in pos}
    fn = models.get_sales_order(o1)['order_no']
    fn2 = models.get_sales_order(o2)['order_no']
    for po in pos:
        assert po['source_type'] == 'shortage'
        assert po['status'] == '待审批'
        assert fn in po['source_ref'] and fn2 in po['source_ref']
    po_pref = by_supplier[s_pref]
    items_pref = {i['material_id']: i for i in models.get_po_items(po_pref['id'])}
    assert set(items_pref) == {r_pref}
    assert items_pref[r_pref]['quantity'] == 6 and items_pref[r_pref]['unit_price'] == 2.5
    assert items_pref[r_pref]['total_price'] == pytest.approx(15.0)
    assert po_pref['total_amount'] == pytest.approx(15.0)
    po_manual = by_supplier[s_manual]
    items_manual = {i['material_id']: i for i in models.get_po_items(po_manual['id'])}
    assert set(items_manual) == {r_avl, r_last, r_none}
    assert items_manual[r_none]['quantity'] == 15 and items_manual[r_none]['unit_price'] == 1.25
    assert items_manual[r_avl]['quantity'] == 9 and items_manual[r_avl]['unit_price'] == 2.0
    assert items_manual[r_last]['quantity'] == 12 and items_manual[r_last]['unit_price'] == 3.0
    assert po_manual['total_amount'] == pytest.approx(18.75 + 18.0 + 36.0)
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='purchase_order' AND action='create'").fetchone()[0] == len(keys)
    conn.close()


def test_create_shortage_po_drafts_rejects_missing_supplier_and_bad_prices(app, make_part, make_supplier):
    fg, r_pref, r_avl, r_last, r_none, o1, o2 = _confirmed_gap(app, make_part)
    s_pref = make_supplier('供应商优选')
    s_manual = make_supplier('供应商手工')
    models.add_avl(r_pref, s_pref, is_preferred=True)
    draft = models.get_shortage_po_draft()
    keys = [g['group_key'] for g in draft['groups']]
    assignments = {k: (s_manual if k == 'unspecified' else s_pref) for k in keys}
    with pytest.raises(ValueError, match='未指定供应商'):
        models.create_shortage_po_drafts({k: v for k, v in assignments.items() if k != 'unspecified'}, user_id=1)
    assert models.get_pos()[1] == 0
    with pytest.raises(ValueError, match='单价格式错误'):
        models.create_shortage_po_drafts(assignments, {r_pref: 'abc'}, user_id=1)
    with pytest.raises(ValueError, match='单价不能为负数'):
        models.create_shortage_po_drafts(assignments, {r_pref: '-1'}, user_id=1)
    with pytest.raises(ValueError, match='单价格式错误'):
        models.create_shortage_po_drafts(assignments, {r_pref: 'nan'}, user_id=1)
    bad = dict(assignments)
    bad[keys[-1]] = 999999999
    with pytest.raises(ValueError, match='供应商不存在'):
        models.create_shortage_po_drafts(bad, user_id=1)
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM purchase_order').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM purchase_order_item').fetchone()[0] == 0
    conn.close()
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_phase3_procurement_models.py -q`
Expected: FAIL（`models.get_shortage_po_draft`/`create_shortage_po_drafts` 缺失）

- [ ] **Step 3: 按 Interfaces 实现**
  - `models/demand.py` 将现有 `get_shortages` 的 SQL/组装抽为 `_get_shortages(conn, order_id=None)`（保留 `_in_transit_qty` 调用）；`get_shortages` 负责打开/关闭连接。保持 `get_shortages` 返回字段/排序完全不变。
  - 新建 `models/planning.py`（顶部只 `from .db import get_connection, transaction`、`from .demand import _get_shortages, _parse_id`、`from .purchasing import _create_po`；`_parse_id` 已是内部 helper，或在 planning 里重复小型 64 位解析，不影响行为）；实现上述函数与 `__all__`。
  - `models/__init__.py` 末尾添加 `from .planning import *`（放在 `.orders` 之后）。
  - 注意 `_create_po` 校验 `quantity > 0`、单价 >=0，并写审计；不要在 planning 内再自己插入 PO 行/审计。`unit_prices` 中 `bool` 拒绝；`None`/空串按 0.0。

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_phase3_procurement_models.py tests/test_order_lifecycle.py tests/test_po_receiving.py -q`
Expected: 全部 passed；再跑 `venv/bin/python -m pytest -q`（阶段 2 基线 145 passed 不回归）。

- [ ] **Step 5: Commit**

```bash
git add models/demand.py models/planning.py models/__init__.py tests/test_phase3_procurement_models.py
git commit -m "feat: shortage procurement draft models and supplier suggestions"
```

---

### Task 2: `/planning/po-draft` 路由与草稿页面

**Files:**
- Modify: `routes/planning.py`
- Create: `templates/po_draft.html`
- Modify: `templates/planning.html`
- Test: `tests/test_phase3_routes.py`

**Interfaces:**
- `POST /planning/po-draft` → `planning.po_draft`（`@login_required`，无新角色限制）。一次 POST 两种模式：
  - 预览（默认或 `action != 'save'`）：调用 `models.get_shortage_po_draft()`；若 `draft['groups']` 为空 → `flash('当前没有缺口，无法生成采购订单草稿', 'info')`，302 `/planning`；否则渲染 `po_draft.html`，传入 `draft, suppliers=models.get_suppliers()`。
  - 保存（`action == 'save'`）：从 `request.form.getlist('group_key[]')` 与 `request.form.getlist('group_supplier[]')` 按 `zip` 构造 `group_assignments`（缺失 key 用 `group_key`；长度不一致也以 zip 结果交给模型校验）；扫描 `request.form` 所有 `unit_price_<int>` 键（键后缀可 `int()` 才接收，值字符串原样）构造 `unit_prices: dict[int,str]`；调用 `models.create_shortage_po_drafts(group_assignments, unit_prices, user_id=session.get('user_id'))`。`ValueError` → `flash(str(exc), 'error')`，302 `/planning`。成功 → `flash(f'已生成 {len(created)} 张采购订单草稿', 'success')`，302 `url_for('po.list_pos', status='待审批')`。
- `templates/planning.html`：在缺口清单卡片头部（`shortages` 非空时）增加一个 POST 表单按钮，`action="{{ url_for('planning.po_draft') }}"`，含 CSRF hidden，文案「生成采购订单草稿」；无缺口时不显示按钮。
- `templates/po_draft.html`：extends `base.html`，标题「采购订单草稿 - 物料管理系统」；显示提示/汇总（`draft.part_count` 种物料、`draft.total_qty`）；主表单 `method="POST" action="{{ url_for('planning.po_draft') }}"`，含 CSRF hidden 和 `<input type="hidden" name="action" value="save">`。遍历 `draft.groups`（按 `loop.index` 或 `group_key`）：
  - 分组卡片标题：建议供应商名（`group.supplier_name`），未指定组显示 `未指定供应商`；显示 `来源订单：{{ group.source_ref or '-' }}`。
  - `<input type="hidden" name="group_key[]" value="{{ group.group_key }}">`
  - 供应商下拉 `<select name="group_supplier[]" class="form-select" required>`：首项 `<option value="">请选择供应商</option>`，遍历 `suppliers` 生成 `<option value="{{ s.id }}" {{ 'selected' if group.supplier_id == s.id }}>{{ s.name }}</option>`；未指定组没有预选（`required` 强制操作员选择）。
  - 物料表列：内部料号 `item.internal_pn`、料号/名称 `item.part_number`、描述 `item.description`、单位 `item.unit`、数量 `item.quantity`、单价 input `<input type="number" step="any" min="0" class="form-control" name="unit_price_{{ item.part_id }}" value="{{ '%.4f'|format(item.unit_price) }}">`、金额 `item.amount`；需求来源可用小字显示 `item.demands` 的订单号/缺口（可选）。
  - 底部提交按钮「保存并生成采购订单」；返回 `/planning` 链接；空 `draft.groups` 不渲染此页（由路由重定向）。
  - 所有动态内容用 `{{ }}` 自动转义，禁止 `|safe`。

- [ ] **Step 1: 写失败测试** `tests/test_phase3_routes.py`

```python
import models


def _setup_shortage(app, make_part, make_supplier):
    fg = make_part('FG-P3R', item_type='成品')
    leaf = make_part('R-P3R', unit_price=2.0)
    models.add_product_bom_line(fg, 'R-P3R', qty=2)
    sid = make_supplier('供应商P3')
    models.add_avl(leaf, sid, is_preferred=True)
    cid = models.create_customer('客户P3R')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 3}])
    models.confirm_sales_order(oid, 1)
    return fg, leaf, sid, cid, oid


def _login(make_user, login):
    make_user('boss', 'pw123456', 'admin')
    login('boss', 'pw123456')


def test_po_draft_requires_login(client):
    resp = client.post('/planning/po-draft')
    assert resp.status_code == 302 and '/login' in resp.headers['Location']


def test_po_draft_preview_renders_groups_and_csrf(app, client, make_part, make_supplier, make_user, login):
    _login(make_user, login)
    fg, leaf, sid, cid, oid = _setup_shortage(app, make_part, make_supplier)
    html = client.get('/planning').get_data(as_text=True)
    assert '生成采购订单草稿' in html and '/planning/po-draft' in html
    resp = client.post('/planning/po-draft')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'R-P3R' in html and '供应商P3' in html
    assert '未指定供应商' not in html
    assert 'name="group_key[]"' in html and 'name="group_supplier[]"' in html
    assert f'name="unit_price_{leaf}"' in html
    assert 'name="csrf_token"' in html


def test_po_draft_save_creates_pending_po_and_handles_errors(app, client, make_part, make_supplier, make_user, login):
    _login(make_user, login)
    fg, leaf, sid, cid, oid = _setup_shortage(app, make_part, make_supplier)
    draft = models.get_shortage_po_draft()
    group = draft['groups'][0]
    resp = client.post('/planning/po-draft', data={
        'action': 'save',
        'group_key[]': [group['group_key']],
        'group_supplier[]': [str(sid)],
        f'unit_price_{leaf}': '2.5',
    })
    assert resp.status_code == 302 and '/purchase-orders' in resp.headers['Location']
    pos, total = models.get_pos(status='待审批')
    assert total == 1
    po = pos[0]
    assert po['source_type'] == 'shortage' and po['total_amount'] == 12.5
    assert models.get_sales_order(oid)['order_no'] in po['source_ref']
    # 缺供应商
    resp = client.post('/planning/po-draft', data={
        'action': 'save', 'group_key[]': [group['group_key']], 'group_supplier[]': [''],
    }, follow_redirects=True)
    assert resp.status_code == 200 and '请为分组' in resp.get_data(as_text=True)
    assert models.get_pos()[1] == 1
    # 非法单价
    resp = client.post('/planning/po-draft', data={
        'action': 'save', 'group_key[]': [group['group_key']],
        'group_supplier[]': [str(sid)], f'unit_price_{leaf}': 'abc',
    }, follow_redirects=True)
    assert resp.status_code == 200 and '单价格式错误' in resp.get_data(as_text=True)
    assert models.get_pos()[1] == 1
    # 畸形键不 500
    resp = client.post('/planning/po-draft', data={
        'action': 'save', 'group_key[]': ['bogus'], 'group_supplier[]': ['x'],
    }, follow_redirects=True)
    assert resp.status_code == 200 and '请为分组「供应商P3」指定供应商' in resp.get_data(as_text=True)
    assert models.get_pos()[1] == 1


def test_po_draft_empty_and_unspecified_group(app, client, make_part, make_supplier, make_user, login):
    _login(make_user, login)
    resp = client.post('/planning/po-draft', follow_redirects=True)
    assert resp.status_code == 200 and '当前没有缺口' in resp.get_data(as_text=True)
    fg = make_part('FG-P3E', item_type='成品')
    leaf = make_part('R-P3E')
    models.add_product_bom_line(fg, 'R-P3E', qty=1)
    cid = models.create_customer('客户P3E')
    oid, _ = models.create_sales_order(cid, [{'product_part_id': fg, 'qty': 2}])
    models.confirm_sales_order(oid, 1)
    resp = client.post('/planning/po-draft')
    html = resp.get_data(as_text=True)
    assert '未指定供应商' in html and '<option value="">请选择供应商</option>' in html
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_phase3_routes.py -q`
Expected: FAIL（路由 404 / 缺少模板/按钮）

- [ ] **Step 3: 实现路由与模板**
  - 按 Interfaces 修改 `routes/planning.py`（新增 imports `request, redirect, url_for, flash, session`；实现 `_parse_unit_price_fields` 或内联读取）。所有 `ValueError` 捕获转 flash，其他异常不吞。
  - 创建 `templates/po_draft.html`、修改 `templates/planning.html`。POST 表单均含 CSRF、无 `|safe`。
  - 确认 `routes/planning.py` 不直接写数据库/不 `commit`；所有写由 `models.create_shortage_po_drafts` 完成。

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_phase3_routes.py tests/test_security.py -q`
Expected: 全部 passed（含全模板 CSRF 扫描）。再跑 `venv/bin/python -m pytest -q` 全量不回归。

- [ ] **Step 5: Commit**

```bash
git add routes/planning.py templates/po_draft.html templates/planning.html tests/test_phase3_routes.py
git commit -m "feat: planning PO draft route and template"
```

---

### Task 3: 阶段 3 端到端验收与全量验证

**Files:**
- Create: `tests/test_phase3_acceptance.py`
- 预期不修改生产代码；若验收暴露真实缺陷，修复并在报告中逐条记录。

**Interfaces:**
- Consumes: Task 1 `get_shortage_po_draft`/`create_shortage_po_drafts`，Task 2 `/planning/po-draft`、`po_draft.html`、`planning.html`，既有 PO 审批/收货路由与 `receive_po` 预留刷新；测试 fixtures `app`, `client`, `make_part`, `make_supplier`, `make_user`, `login`。

- [ ] **Step 1: 写验收测试** `tests/test_phase3_acceptance.py`

```python
import pytest
import models


def _shortages_by_part(order_id):
    return {s['part_id']: s['gap_qty'] for s in models.get_shortages(order_id)}


def test_phase3_acceptance_shortage_to_po_receipt_and_kitting(
        app, client, make_part, make_supplier, make_user, login):
    make_user('boss', 'pw123456', 'admin')
    assert login('boss', 'pw123456').status_code == 302

    fg = make_part('FG-P3A', item_type='成品')
    r1 = make_part('R-P3-1', unit_price=2.0)
    r2 = make_part('R-P3-2', unit_price=3.0)
    models.add_product_bom_line(fg, 'R-P3-1', qty=2)
    models.add_product_bom_line(fg, 'R-P3-2', qty=1)
    s1 = make_supplier('优选供应商P3')
    s2 = make_supplier('手工供应商P3')
    models.add_avl(r1, s1, is_preferred=True)
    cid = models.create_customer('验收客户P3')
    oid, order_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 100},
    ], customer_po_no='P3-ACC', order_date='2026-12-01', due_date='2026-12-31')
    models.confirm_sales_order(oid, 1)
    assert _shortages_by_part(oid) == {r1: pytest.approx(10.0), r2: pytest.approx(5.0)}

    # 缺口预览
    resp = client.post('/planning/po-draft')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'R-P3-1' in html and 'R-P3-2' in html
    assert '优选供应商P3' in html and '未指定供应商' in html
    draft = models.get_shortage_po_draft()
    assert len(draft['groups']) == 2
    assignments = {}
    for g in draft['groups']:
        assignments[g['group_key']] = s1 if g['supplier_id'] == s1 else s2
    data = {
        'action': 'save',
        'group_key[]': [g['group_key'] for g in draft['groups']],
        'group_supplier[]': [str(assignments[g['group_key']]) for g in draft['groups']],
        f'unit_price_{r1}': '2.5',
        f'unit_price_{r2}': '1.5',
    }
    resp = client.post('/planning/po-draft', data=data, follow_redirects=True)
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert '已生成 2 张采购订单草稿' in page

    pos, total = models.get_pos(status='待审批')
    assert total == 2
    po_by_leaf = {}
    for po in pos:
        items = models.get_po_items(po['id'])
        leaf_id = items[0]['material_id']
        po_by_leaf[leaf_id] = po
        assert po['source_type'] == 'shortage'
        assert po['status'] == '待审批'
        assert order_no in po['source_ref']
    assert po_by_leaf[r1]['total_amount'] == pytest.approx(25.0)
    assert po_by_leaf[r2]['total_amount'] == pytest.approx(7.5)
    assert po_by_leaf[r1]['supplier_id'] == s1
    assert po_by_leaf[r2]['supplier_id'] == s2

    # 审批并部分收货：缺口减少
    po1 = po_by_leaf[r1]
    item1 = models.get_po_items(po1['id'])[0]
    assert client.post(f'/purchase-orders/{po1["id"]}/approve').status_code == 302
    assert client.post(f'/purchase-orders/{po1["id"]}/receive', data={
        f'item_qty_{item1["id"]}': '4',
    }).status_code == 302
    assert _shortages_by_part(oid)[r1] == pytest.approx(6.0)
    assert _shortages_by_part(oid)[r2] == pytest.approx(5.0)
    # 收满 R1，再收满 R2：缺口清零、订单齐套
    assert client.post(f'/purchase-orders/{po1["id"]}/receive', data={
        f'item_qty_{item1["id"]}': '6',
    }).status_code == 302
    po2 = po_by_leaf[r2]
    assert client.post(f'/purchase-orders/{po2["id"]}/approve').status_code == 302
    item2 = models.get_po_items(po2['id'])[0]
    assert client.post(f'/purchase-orders/{po2["id"]}/receive', data={
        f'item_qty_{item2["id"]}': '5',
    }).status_code == 302
    assert models.get_shortages(oid) == []
    view = models.get_sales_order_view(oid)
    assert view['kitting']['kitting_status'] == '已齐套'
    assert view['lines'][0]['kitting_status'] == '已齐套'
    assert models.get_po(po1['id'])['status'] == '已完成'
    assert models.get_po(po2['id'])['status'] == '已完成'
```

- [ ] **Step 2: 运行验收测试**

Run: `venv/bin/python -m pytest tests/test_phase3_acceptance.py -v`
Expected: PASS；若失败按真实缺陷修复并记录（不得削弱断言）。

- [ ] **Step 3: 全量验证与导入检查**

Run: `venv/bin/python -m pytest -q`
Expected: 全绿（不少于阶段 2 的 145 + 新增测试）
Run: `venv/bin/python -c "import app, models; print('ok')"`
Expected: 输出 `ok`

- [ ] **Step 4: Commit**

```bash
git add tests/test_phase3_acceptance.py
git commit -m "test: phase 3 procurement draft acceptance"
```
