# 委外计划联动收尾 Implementation Plan（计划页委外草稿 / 生产中推进 / 发料核销预留）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 补齐设计 §5 `/planning/outsourcing-draft` 与 §3.3 预留生命周期：计划页为订单行生成预填委外单草稿表单；委外首次发料推进关联订单进入 `生产中`；委外发料核销关联订单的叶子需求 active 预留并累加 `fulfilled_qty`；订单详情展示关联委外单。

**Architecture:** 保持同一 Flask 应用 + SQLite，无 schema 变化（仍 v5）。`models/planning.py` 新增 `get_outsourcing_draft_candidate`（只读查询，返回可行订单行与预填数量）；`routes/planning.py` 新增 POST `/planning/outsourcing-draft` 渲染现有 `outsourcing_form.html` 预填表单；`models/demand.py` 抽取可复用的需求核销 helper，供 `shipments.py` 与 `outsourcing.py` 共用；`issue_outsourcing_materials` 在单事务内完成发料、关联订单需求核销、状态推进与预留刷新；`routes/orders.py`/`order_detail.html` 展示关联委外单。

**Tech Stack:** Flask 3.1、SQLite（WAL、`BEGIN IMMEDIATE`）、Jinja2/Bootstrap 5、pytest。

**Spec:** `docs/superpowers/specs/2026-12-25-order-production-integration-design.md`（§3.3 预留核销/订单状态、§3.6 委外流程、§4.1 计划页与主流程、§5 路由/订单详情、§7 验收、§9 裁量项）

## Global Constraints

- 同一 Flask 应用 + SQLite；所有跨表写操作必须在单个 `models.transaction()`（`BEGIN IMMEDIATE`）内完成，异常整体回滚；本计划不新增表、列或 schema_version（保持 5）。
- 库存变化只能经 `stock_move`/库存原语更新 `stock_lot.qty` 与主仓缓存 `part.stock_qty`；预留只引用主仓 `stock_lot`，外协仓不可被订单预留。
- `reservation` 核销：核销对象限关联 `sales_order_id` 且订单行产品等于委外产品的叶子 demand；优先消费 active 预留并置 `consumed`（部分核销拆行），`demand.fulfilled_qty += 核销量`（不超过 demand 剩余容量）；不触碰其他订单/其他产品需求的 active 预留。
- 订单状态推进：仅在关联销售订单当前为 `已确认` 时，首次委外**发料**置 `生产中` 并同步该产品未发订单行状态为 `生产中`；创建委外单阶段保持 `已确认`（既有 `已确认` 订单改单/取消的委外单守卫继续生效）。写 `audit_log`：`entity_type='sales_order'`, action `'start_production'`；原委外 issue 审计保留。
- 委外草稿：`GET /planning` 仅列已确认订单；`POST /planning/outsourcing-draft` 读取 `order_line_id`，仅允许订单状态 `已确认/生产中/部分发货` 且未发数量 >0；`草稿数量 = 订单行数量 − shipped_qty`，路由渲染 `outsourcing_form.html` 预填产品/关联销售订单/数量/交期/默认最近加工厂；用户仍须在表单手动选择加工厂并提交 `/outsourcing/new`，不允许绕过现有创建校验。
- 全部提示/标签中文；所有 POST 表单必须包含 `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`；模板输出自动转义，禁止 `|safe`。
- 所有模型/路由 ID 与数字参数安全解析（有符号 64 位，非法/越界/超长数字不 500，中文 `ValueError` 或 flash+redirect）；测试命令 `venv/bin/python -m pytest ...`；每任务独立 commit。

## Review Focus

1. **草稿入口与预填契约**：`/planning` 每行订单显示 POST 表单（含 CSRF、hidden `order_line_id`）；草稿表单必须预选对应产品、销售订单与最近加工厂，数量为未发数量（可编辑）；草稿订单链接必须保留来源 `sales_order_id`，创建后不串产品/订单。
2. **预填与参数坏输入**：缺失/非法/100 位/越界 `order_line_id`、草稿/已完成/已取消订单行、已发完数量、`/outsourcing/new` 非法 `sales_order_id`/`qty` 均不产生 500，给中文提示或安全忽略；CSRF 模板扫描通过。
3. **发料核销与预留独占**：部分发料核销部分预留（拆行 active/consumed）且 `fulfilled_qty` 精确累加；全部发料后需求 fulfilled=qty、reserved=0/open=0；关联订单其他产品/其他订单共享同一叶子物料的 active 预留绝不被错误核销；无关联订单时既有行为保持。
4. **生产中状态推进与原子性**：仅在关联订单为 `已确认` 且发生发料时置 `生产中`，匹配订单行置 `生产中`，仅写一条 `start_production` 审计；重复/后续发料不重复写；草稿订单或关联订单缺失保持原状态；发料校验失败整体回滚（库存、越界物料、预留、状态、审计）。
5. **订单详情联动**：订单详情展示关联委外单列表（单号链接/加工厂/产品/数量/状态/交期）并允许进入新建委外单表单预选该订单；无关联时显示「暂无委外单」；原有发货单/需求/缺口/发货链接不回归。

---

### Task 1: 计划页委外单草稿与委外表单预填

**Files:**
- Modify: `models/planning.py`（新增 `get_outsourcing_draft_candidate` 并导出）
- Modify: `routes/planning.py`（新增 `POST /planning/outsourcing-draft`）
- Modify: `routes/outsourcing.py`（`new_outsourcing` GET 支持 `sales_order_id`/`qty` 预填）
- Modify: `templates/planning.html`（订单行新增「操作」列/「生成委外加工单」POST 表单）
- Modify: `templates/outsourcing_form.html`（支持 `sales_order_id` 选中、`draft_qty`、`draft_due_date`、`draft_candidate` 提示）
- Test: `tests/test_planning_outsourcing_draft.py`

**Interfaces:**
- Consumes: `models.get_sales_order_lines` / `get_sales_orders` / `get_products` / `get_suppliers` / `get_default_outsourcing_supplier` / `get_outsourcing_supplier_defaults`；`routes.auth.login_required`。
- Produces:
  - `models.planning.get_outsourcing_draft_candidate(order_line_id) -> dict[str, Any]`（`__all__` 导出）：
    - 解析有符号 64 位 ID；非法/缺失/不存在抛 `ValueError('订单行不存在')`。
    - 查询 `sales_order_line` join `sales_order`/`customer`/`part`；订单状态不在 `('已确认','生产中','部分发货')` 抛 `ValueError(f'当前订单状态 {status} 不可生成委外加工单')`。
    - `qty = float(line.qty) - float(line.shipped_qty)`；`qty <= 1e-9` 抛 `ValueError('订单行已无待生产数量')`。
    - 返回键：`order_line_id, order_id, order_no, order_status, customer_name, product_part_id, product_part_number, product_internal_pn, product_description, product_item_type, qty, due_date`（`due_date` 取行交期回退订单交期）。
  - `routes.planning.outsourcing_draft` — `POST /planning/outsourcing-draft`，`@login_required`：
    - 读取 `request.form.get('order_line_id','')`，调 `get_outsourcing_draft_candidate`；`ValueError` → `flash(str(exc),'error')` + redirect `planning.planning`。
    - 成功渲染 `outsourcing_form.html`，传入 `suppliers, products, sales_orders, today, default_suppliers, product_part_id=candidate['product_part_id'], sales_order_id=candidate['order_id'], default_supplier_id=models.get_default_outsourcing_supplier(product_part_id), draft_qty=format(candidate['qty'], 'g'), draft_due_date=candidate.get('due_date') or '', draft_candidate=candidate`。
  - `routes.outsourcing.new_outsourcing` — GET 额外读取 `sales_order_id = _optional_int(request.args.get('sales_order_id'))` 与 `qty`（有限正数文本则保留，否则空串），传 `sales_order_id, draft_qty, draft_due_date='', draft_candidate=None`；原 `product_part_id`/默认加工厂逻辑不变。
  - 模板 `planning.html`：订单行表新增 `<th>操作</th>` 和 `<td>` POST 表单（`action=url_for('planning.outsourcing_draft')`, hidden csrf_token, hidden `order_line_id={{ line.id }}`, 按钮 `生成委外加工单`）。
  - 模板 `outsourcing_form.html`：`sales_order_id` 选项按传入值 selected；qty input `value="{{ draft_qty or '' }}"`；due_date input `value="{{ draft_due_date or '' }}"`；若 `draft_candidate` 显示提示「由计划页生成的委外单草稿，请选择加工厂并确认数量与交期」。

- [ ] **Step 1: 写失败测试** `tests/test_planning_outsourcing_draft.py`

```python
import re
import pytest
import models
from models import transaction


def _setup(make_part, make_supplier):
    fg = make_part('FG-PLAN', item_type='成品')
    leaf = make_part('R-PLAN')
    models.add_product_bom_line(fg, 'R-PLAN', qty=2)
    cid = models.create_customer('计划客户')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 10},
    ])
    models.confirm_sales_order(oid, user_id=1)
    line_id = models.get_sales_order_lines(oid)[0]['id']
    sid = make_supplier('加工厂草稿')
    return fg, leaf, cid, oid, line_id, sid


def _login(make_user, login):
    make_user('planner', 'pw123456', 'user')
    login('planner', 'pw123456')


def _option_selected(html, value):
    return re.search(rf'value="{value}"[^>]*selected', html, re.S) is not None


def test_planning_page_and_draft_form_prefill_and_default_supplier(
        app, client, make_part, make_supplier, make_user, login):
    _login(make_user, login)
    fg, leaf, cid, oid, line_id, sid = _setup(make_part, make_supplier)
    # 最近一张该产品委外单的加工厂作为默认预选
    models.create_outsourcing_order(sid, fg, 1, created_by=1)

    page = client.get('/planning').get_data(as_text=True)
    assert '生成委外加工单' in page and '/planning/outsourcing-draft' in page
    assert f'name="order_line_id" value="{line_id}"' in page
    assert 'csrf_token' in page

    candidate = models.get_outsourcing_draft_candidate(line_id)
    assert candidate['order_id'] == oid and candidate['product_part_id'] == fg
    assert candidate['qty'] == pytest.approx(5.0)
    assert candidate['order_no'] and candidate['product_part_number'] == 'FG-PLAN'

    resp = client.post('/planning/outsourcing-draft',
                       data={'order_line_id': str(line_id)})
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '委外单草稿' in html and 'FG-PLAN' in html and '计划客户' in html
    assert _option_selected(html, fg) and _option_selected(html, oid)
    assert _option_selected(html, sid)
    assert re.search(r'name="qty"[^>]*value="5"', html, re.S)


def test_outsourcing_draft_rejects_invalid_or_ineligible_lines(
        app, client, make_part, make_supplier, make_user, login):
    _login(make_user, login)
    for bad in ('', 'abc', str(2 ** 63), '9' * 100):
        resp = client.post('/planning/outsourcing-draft',
                           data={'order_line_id': bad}, follow_redirects=True)
        assert resp.status_code == 200
        assert '订单行不存在' in resp.get_data(as_text=True)

    # 草稿订单不可生成
    fg = make_part('FG-DRAFT-PLAN', item_type='成品')
    leaf = make_part('R-DRAFT-PLAN')
    models.add_product_bom_line(fg, 'R-DRAFT-PLAN', qty=1)
    cid = models.create_customer('草稿客户')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 2, 'unit_price': 10},
    ])
    line_id = models.get_sales_order_lines(oid)[0]['id']
    resp = client.post('/planning/outsourcing-draft',
                       data={'order_line_id': str(line_id)}, follow_redirects=True)
    assert resp.status_code == 200
    assert '不可生成委外加工单' in resp.get_data(as_text=True)

    # 部分发货订单按未发数量预填；全部发完报错
    fg2 = make_part('FG-PART-PLAN', item_type='成品')
    leaf2 = make_part('R-PART-PLAN')
    models.add_product_bom_line(fg2, 'R-PART-PLAN', qty=1)
    oid2, _ = models.create_sales_order(cid, [
        {'product_part_id': fg2, 'qty': 5, 'unit_price': 10},
    ])
    models.confirm_sales_order(oid2, user_id=1)
    line2 = models.get_sales_order_lines(oid2)[0]['id']
    with transaction() as conn:
        conn.execute("UPDATE sales_order SET status = '部分发货' WHERE id = ?", (oid2,))
        conn.execute('UPDATE sales_order_line SET shipped_qty = 2 WHERE id = ?', (line2,))
    cand = models.get_outsourcing_draft_candidate(line2)
    assert cand['qty'] == pytest.approx(3.0)
    resp = client.post('/planning/outsourcing-draft',
                       data={'order_line_id': str(line2)})
    assert resp.status_code == 200
    assert re.search(r'name="qty"[^>]*value="3"', resp.get_data(as_text=True), re.S)
    with transaction() as conn:
        conn.execute('UPDATE sales_order_line SET shipped_qty = 5 WHERE id = ?', (line2,))
    resp = client.post('/planning/outsourcing-draft',
                       data={'order_line_id': str(line2)}, follow_redirects=True)
    assert resp.status_code == 200
    assert '订单行已无待生产数量' in resp.get_data(as_text=True)


def test_outsourcing_draft_requires_login(client):
    resp = client.post('/planning/outsourcing-draft', data={'order_line_id': '1'})
    assert resp.status_code == 302 and '/login' in resp.headers['Location']


def test_outsourcing_new_query_prefill(
        app, client, make_part, make_supplier, make_user, login):
    _login(make_user, login)
    fg, leaf, cid, oid, line_id, sid = _setup(make_part, make_supplier)
    models.create_outsourcing_order(sid, fg, 1, created_by=1)
    html = client.get(f'/outsourcing/new?sales_order_id={oid}&qty=3.5').get_data(as_text=True)
    assert _option_selected(html, oid) and _option_selected(html, sid)
    assert re.search(r'name="qty"[^>]*value="3.5"', html, re.S)
    bad = client.get('/outsourcing/new?sales_order_id=abc&qty=abc')
    assert bad.status_code == 200 and 'value="abc"' not in bad.get_data(as_text=True)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_planning_outsourcing_draft.py -v`
Expected: FAIL（`get_outsourcing_draft_candidate`/路由不存在，页面无按钮/预填）。

- [ ] **Step 3: 按 Interfaces 实现** `models/planning.py`、`routes/planning.py`、`routes/outsourcing.py`、`templates/planning.html`、`templates/outsourcing_form.html`。注意 `routes/outsourcing.py` 的 `new_outsourcing` GET 在模板变量中始终传入 `sales_order_id/draft_qty/draft_due_date/draft_candidate`；`routes/planning.py` 导入 `date` 与 `render_template`。`templates/planning.html` 表单按钮必须含 CSRF。

- [ ] **Step 4: 运行确认通过**

Run: `venv/bin/python -m pytest tests/test_planning_outsourcing_draft.py tests/test_security.py tests/test_phase3_routes.py tests/test_outsourcing_routes.py -q`
Expected: 全部 passed（含模板 CSRF 扫描）。

- [ ] **Step 5: Commit**

```bash
git add models/planning.py routes/planning.py routes/outsourcing.py templates/planning.html templates/outsourcing_form.html tests/test_planning_outsourcing_draft.py
git commit -m "feat: planning outsourcing draft and outsourcing form prefill"
```

---

### Task 2: 委外首次发料推进生产与核销关联订单叶子预留

**Files:**
- Modify: `models/demand.py`（抽取/新增需求核销 helper；`consume_outsourcing_demand`）
- Modify: `models/shipments.py`（复用共享核销 helper，保持发货行为不变）
- Modify: `models/outsourcing.py`（`issue_outsourcing_materials` 收集批次分配、核销关联需求、推进订单/行状态、审计）
- Test: `tests/test_outsourcing_linked_order.py`

**Interfaces:**
- Consumes: `models.demand._parse_id` / `refresh_demand_reservations`、`models.orders` 表、`models.inventory.stock_move_fifo`（返回 `[(lot_id, qty)]`）、`models.audit.log_audit`。
- Produces:
  - `models.demand._consume_demand_rows(conn, demand_rows, qty, preferred_lot_ids=None) -> float`（内部 helper）：遍历 demand 行，`take=min(remaining, qty-fulfilled_qty)`；`fulfilled_qty += take`；按 active reservation 顺序（优先 preferred lot ids，再 reservation.id）置 `consumed` 或拆分（保留余量 active + 插入 consumed 行）；返回实际满足数量。
  - `models.demand._consume_finished_demand(conn, order_id, order_line_id, product_part_id, qty, preferred_lots)`：保持原发货核销语义，内部调用 `_consume_demand_rows`。
  - `models.demand.consume_outsourcing_demand(conn, order_id, product_part_id, issued_by_part, issued_lots_by_part=None) -> float`：仅对 `demand d JOIN sales_order_line sol ON sol.id=d.order_line_id` 且 `d.order_id=? AND sol.product_part_id=? AND d.part_id=?` 的 demand 行调用 `_consume_demand_rows`；不连接、不提交。
  - `models.outsourcing.issue_outsourcing_materials`：
    - 读取 `order` 增加字段 `sales_order_id, product_part_id`；记录每个物料 `stock_move_fifo` 返回的 allocations，累计 `issued_by_part[part_id] += amount` 与 `issued_lots_by_part[part_id].extend(lot_ids)`。
    - 所有库存移动完成后，若 `order['sales_order_id']` 非空：调用 `consume_outsourcing_demand(conn, int(sales_order_id), int(product_part_id), issued_by_part, issued_lots_by_part)`；若关联销售订单当前 `status == '已确认'`，置 `sales_order.status='生产中'`、`updated_at`，将该订单中 `product_part_id` 匹配且 `shipped_qty < qty - 1e-9` 且状态不在 `('部分发货','已发货')` 的 `sales_order_line.status='生产中'`，并写 `log_audit(conn, actor, 'sales_order', sales_order_id, 'start_production', {'out_id': parsed_id, 'out_no': out_no, 'from_status': '已确认', 'to_status': '生产中'})`。
    - 随后保持原有委外单状态/`loss_qty` 重算、`refresh_demand_reservations(conn)`、`outsourcing_order` issue 审计与返回 `{'status','issued'}`；缺失关联订单/草稿订单不推进也不报错。

- [ ] **Step 1: 写失败测试** `tests/test_outsourcing_linked_order.py`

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


def _demands(order_id):
    return {d['part_id']: d for d in models.get_order_demands(order_id)}


def _reservation_sums(demand_id):
    conn = models.get_connection()
    rows = conn.execute(
        'SELECT status, COALESCE(SUM(qty), 0) FROM reservation '
        'WHERE demand_id = ? GROUP BY status',
        (demand_id,),
    ).fetchall()
    conn.close()
    return {row[0]: float(row[1]) for row in rows}


def test_issue_advances_order_and_consumes_leaf_reservations(
        app, make_part, make_supplier, make_user):
    uid = make_user('issuer', 'pw123456', 'user')
    fg = make_part('FG-LINK', item_type='成品')
    r1 = make_part('R-LINK1')
    r2 = make_part('R-LINK2')
    models.add_product_bom_line(fg, 'R-LINK1', qty=2)
    models.add_product_bom_line(fg, 'R-LINK2', qty=1)
    _stock(r1, 10, 'L1')
    _stock(r2, 5, 'L2')
    cid = models.create_customer('关联客户')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 10},
    ])
    models.confirm_sales_order(oid, user_id=1)
    assert models.get_sales_order(oid)['status'] == '已确认'
    sid = make_supplier('关联加工厂')
    out_id, _ = models.create_outsourcing_order(sid, fg, 5, sales_order_id=oid, created_by=uid)
    # 创建阶段保持已确认，发料才推进生产
    assert models.get_sales_order(oid)['status'] == '已确认'
    mats = {m['part_id']: m for m in models.get_outsourcing_materials(out_id)}
    m1, m2 = mats[r1]['id'], mats[r2]['id']

    models.issue_outsourcing_materials(out_id, {m1: 4}, user_id=uid)
    assert models.get_outsourcing_order(out_id)['status'] == '待发料'
    assert models.get_sales_order(oid)['status'] == '生产中'
    assert models.get_sales_order_lines(oid)[0]['status'] == '生产中'
    d = _demands(oid)
    assert d[r1]['qty'] == pytest.approx(10.0)
    assert d[r1]['fulfilled_qty'] == pytest.approx(4.0)
    assert d[r1]['reserved_qty'] == pytest.approx(6.0)
    assert d[r1]['open_qty'] == pytest.approx(0.0)
    assert d[r2]['fulfilled_qty'] == pytest.approx(0.0)
    assert d[r2]['reserved_qty'] == pytest.approx(5.0)
    assert _reservation_sums(d[r1]['id']) == {'active': pytest.approx(6.0), 'consumed': pytest.approx(4.0)}
    assert _reservation_sums(d[r2]['id']) == {'active': pytest.approx(5.0)}
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='sales_order' AND entity_id=? AND action='start_production'",
        (oid,)).fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='outsourcing_order' AND entity_id=? AND action='issue'",
        (out_id,)).fetchone()[0] == 1
    conn.close()

    models.issue_outsourcing_materials(out_id, {m1: 6, m2: 5}, user_id=uid)
    assert models.get_outsourcing_order(out_id)['status'] == '已发料'
    assert models.get_sales_order(oid)['status'] == '生产中'
    d = _demands(oid)
    assert d[r1]['fulfilled_qty'] == pytest.approx(10.0)
    assert d[r1]['reserved_qty'] == pytest.approx(0.0)
    assert d[r1]['open_qty'] == pytest.approx(0.0)
    assert d[r2]['fulfilled_qty'] == pytest.approx(5.0)
    assert d[r2]['reserved_qty'] == pytest.approx(0.0)
    assert _reservation_sums(d[r1]['id']) == {'consumed': pytest.approx(10.0)}
    assert _reservation_sums(d[r2]['id']) == {'consumed': pytest.approx(5.0)}
    assert models.get_material(r1)['stock_qty'] == pytest.approx(0.0)
    assert models.get_material(r2)['stock_qty'] == pytest.approx(0.0)
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='sales_order' AND entity_id=? AND action='start_production'",
        (oid,)).fetchone()[0] == 1
    conn.close()


def test_issue_consumption_isolated_to_linked_order_and_product(
        app, make_part, make_supplier, make_user):
    uid = make_user('issuer2', 'pw123456', 'user')
    leaf = make_part('R-SHARE')
    fg_a = make_part('FG-SHARE-A', item_type='成品')
    fg_b = make_part('FG-SHARE-B', item_type='成品')
    models.add_product_bom_line(fg_a, 'R-SHARE', qty=1)
    models.add_product_bom_line(fg_b, 'R-SHARE', qty=1)
    _stock(leaf, 5, 'LS')
    cid = models.create_customer('隔离客户')
    oid_a, _ = models.create_sales_order(cid, [
        {'product_part_id': fg_a, 'qty': 2, 'unit_price': 5},
    ])
    oid_b, _ = models.create_sales_order(cid, [
        {'product_part_id': fg_b, 'qty': 3, 'unit_price': 5},
    ])
    models.confirm_sales_order(oid_a, user_id=1)
    models.confirm_sales_order(oid_b, user_id=1)
    sid = make_supplier('隔离加工厂')
    out_id, _ = models.create_outsourcing_order(sid, fg_a, 2, sales_order_id=oid_a, created_by=uid)
    models.issue_outsourcing_materials(out_id, None, user_id=uid)

    da = _demands(oid_a)
    db = _demands(oid_b)
    assert da[leaf]['fulfilled_qty'] == pytest.approx(2.0)
    assert da[leaf]['reserved_qty'] == pytest.approx(0.0)
    assert da[leaf]['open_qty'] == pytest.approx(0.0)
    assert db[leaf]['fulfilled_qty'] == pytest.approx(0.0)
    assert db[leaf]['reserved_qty'] == pytest.approx(3.0)
    assert db[leaf]['open_qty'] == pytest.approx(0.0)
    assert models.get_sales_order(oid_a)['status'] == '生产中'
    assert models.get_sales_order(oid_b)['status'] == '已确认'
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='sales_order' AND entity_id=? AND action='start_production'",
        (oid_b,)).fetchone()[0] == 0
    conn.close()


def test_issue_linked_draft_order_does_not_advance_status(
        app, make_part, make_supplier, make_user):
    uid = make_user('issuer3', 'pw123456', 'user')
    fg = make_part('FG-DRAFT-LINK', item_type='成品')
    leaf = make_part('R-DRAFT-LINK')
    models.add_product_bom_line(fg, 'R-DRAFT-LINK', qty=1)
    _stock(leaf, 2, 'LD')
    cid = models.create_customer('草稿客户L')
    oid, _ = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 2, 'unit_price': 5},
    ])  # 草稿
    sid = make_supplier('草稿加工厂')
    out_id, _ = models.create_outsourcing_order(sid, fg, 2, sales_order_id=oid, created_by=uid)
    models.issue_outsourcing_materials(out_id, None, user_id=uid)
    assert models.get_sales_order(oid)['status'] == '草稿'
    assert models.get_outsourcing_order(out_id)['status'] == '已发料'
    conn = models.get_connection()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type='sales_order' AND entity_id=? AND action='start_production'",
        (oid,)).fetchone()[0] == 0
    conn.close()
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_outsourcing_linked_order.py -v`
Expected: FAIL（当前发料不核销 fulfilled、不推进订单状态；`consume_outsourcing_demand` 不存在）。

- [ ] **Step 3: 按 Interfaces 实现**：在 `models/demand.py` 抽取 `_consume_demand_rows` 与 `_consume_finished_demand`，新增 `consume_outsourcing_demand`；修改 `models/shipments.py` 导入共享 helper 保持发货行为；修改 `models/outsourcing.py` 的发料收集分配、调用核销、推进状态/行状态/审计。注意 `models/outsourcing.py` 导入 `datetime`，保持查询连接/事务单次。

- [ ] **Step 4: 运行确认通过**

Run: `venv/bin/python -m pytest tests/test_outsourcing_linked_order.py tests/test_outsourcing_issue.py tests/test_shipments_models.py tests/test_phase5_acceptance.py -q`
Expected: 全部 passed（既有无关联订单发料/发货测试不回归）。

- [ ] **Step 5: Commit**

```bash
git add models/demand.py models/shipments.py models/outsourcing.py tests/test_outsourcing_linked_order.py
git commit -m "feat: advance production and consume leaf reservations on outsourcing issue"
```

---

### Task 3: 订单详情展示关联委外单与端到端验收

**Files:**
- Modify: `routes/orders.py`（`order_detail` 传 `outsourcings`）
- Modify: `templates/order_detail.html`（新增「委外单」卡片/列表/新建委外单链接）
- Test: `tests/test_phase6_1_acceptance.py`

**Interfaces:**
- Consumes: `models.get_outsourcing_orders(sales_order_id=order['id'])`；Task 1 `planning.outsourcing_draft`/`outsourcing_form.html`；Task 2 发料核销/生产推进。
- Produces:
  - `GET /orders/<id>` 模板变量增加 `outsourcings`（`models.get_outsourcing_orders(sales_order_id=order['id'])`）；订单详情新增卡片「委外单」，表格列：委外单号（链接 `outsourcing.outsourcing_detail`）、加工厂、产品（内部料号/料号）、委外数量、状态、交期、创建时间；标题旁链接「新建委外单」→ `url_for('outsourcing.new_outsourcing', sales_order_id=order['id'])`；空时显示「暂无委外单」。卡片放在发货单卡片附近，保留原有发货单/需求/缺口内容。
  - `forms` 无新增 POST 表单（仅 GET 链接）；模板无 `|safe`。

- [ ] **Step 1: 写失败测试** `tests/test_phase6_1_acceptance.py`

```python
import re
import pytest
import models
from models import transaction


def test_phase6_1_planning_outsourcing_production_end_to_end(
        app, client, make_part, make_supplier, make_user, login):
    uid = make_user('p61user', 'pw123456', 'user')
    assert login('p61user', 'pw123456').status_code == 302
    fg = make_part('FG-P61', item_type='成品')
    leaf = make_part('R-P61')
    models.add_product_bom_line(fg, 'R-P61', qty=2)
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        models.stock_in(conn, part_id=leaf, warehouse_id=wh, qty=10,
                        move_type='期初', lot_no='P61-LOT')
    cid = models.create_customer('验收客户P61')
    oid, order_no = models.create_sales_order(cid, [
        {'product_part_id': fg, 'qty': 5, 'unit_price': 10},
    ])
    models.confirm_sales_order(oid, user_id=uid)
    line_id = models.get_sales_order_lines(oid)[0]['id']
    assert models.get_order_demands(oid)[0]['reserved_qty'] == pytest.approx(10.0)

    planning = client.get('/planning').get_data(as_text=True)
    assert '生成委外加工单' in planning and '/planning/outsourcing-draft' in planning
    resp = client.post('/planning/outsourcing-draft',
                       data={'order_line_id': str(line_id)})
    assert resp.status_code == 200
    form_html = resp.get_data(as_text=True)
    assert '委外单草稿' in form_html and 'FG-P61' in form_html and '验收客户P61' in form_html
    assert re.search(rf'value="{oid}"[^>]*selected', form_html, re.S)
    assert re.search(r'name="qty"[^>]*value="5"', form_html, re.S)

    sid = make_supplier('加工厂P61')
    resp = client.post('/outsourcing/new', data={
        'supplier_id': str(sid), 'product_part_id': str(fg), 'qty': '5',
        'sales_order_id': str(oid), 'due_date': '2027-01-31', 'notes': '计划联动验收',
    })
    assert resp.status_code == 302
    out_id = int(resp.headers['Location'].rstrip('/').split('/')[-1])
    out = models.get_outsourcing_order(out_id)
    assert out['sales_order_id'] == oid and out['status'] == '待发料'
    assert models.get_sales_order(oid)['status'] == '已确认'

    detail = client.get(f'/orders/{oid}').get_data(as_text=True)
    assert '委外单' in detail and out['out_no'] in detail and '暂无委外单' not in detail
    detail_link = f'/outsourcing/{out_id}'
    assert detail_link in detail

    mate = models.get_outsourcing_materials(out_id)[0]
    resp = client.post(f'/outsourcing/{out_id}/issue', data={
        f'issue_qty_{mate["id"]}': '10',
    })
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '已发料'
    assert models.get_sales_order(oid)['status'] == '生产中'
    assert models.get_sales_order_lines(oid)[0]['status'] == '生产中'
    demand = models.get_order_demands(oid)[0]
    assert demand['fulfilled_qty'] == pytest.approx(10.0)
    assert demand['reserved_qty'] == pytest.approx(0.0)
    assert demand['open_qty'] == pytest.approx(0.0)
    detail_after = client.get(f'/orders/{oid}').get_data(as_text=True)
    assert '生产中' in detail_after and out['out_no'] in detail_after
    planning_after = client.get('/planning').get_data(as_text=True)
    assert order_no not in planning_after

    resp = client.post(f'/outsourcing/{out_id}/receive', data={'qty': '5', 'notes': '完工'})
    assert resp.status_code == 302
    assert models.get_outsourcing_order(out_id)['status'] == '已完工'
    assert models.get_material(fg)['stock_qty'] == pytest.approx(5.0)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_phase6_1_acceptance.py -v`
Expected: FAIL（订单详情尚无委外单卡片/变量，或 Task 1/2 未完成时的断言失败）。

- [ ] **Step 3: 实现** `routes/orders.py` 传 `outsourcings=models.get_outsourcing_orders(sales_order_id=order['id'])`；`templates/order_detail.html` 增加委外单卡片与链接；不修改既有发货单/需求/缺口渲染。确认 `base.html` 无需改动。

- [ ] **Step 4: 运行全量测试与 import 验证**

Run: `venv/bin/python -m pytest -q`
Expected: 全套 passed（基线 205 + 新增 8 = 213 passed）。

Run: `venv/bin/python -c "import app, models; print('ok')"`
Expected: 输出 `ok`。

- [ ] **Step 5: Commit**

```bash
git add routes/orders.py templates/order_detail.html tests/test_phase6_1_acceptance.py
git commit -m "feat: show linked outsourcing on order detail and add acceptance"
```

---

## 自检

- **Spec coverage**：§5 `/planning/outsourcing-draft` → Task 1；§4.1 计划页「生成委外加工单」携带来源订单 → Task 1/3；§3.3 预留核销与订单 `生产中` 状态推进 → Task 2；§5 订单详情关联委外/发货 → Task 3；无 schema 变更符合既有设计。
- **Step scan**：每个任务有精确文件、接口、可运行失败测试、实现步骤、定向/全量验证命令与单独 commit；无占位边界描述。
- **Type consistency**：`get_outsourcing_draft_candidate` 返回字段与 Task 1 路由/模板一致；`consume_outsourcing_demand(conn, order_id, product_part_id, issued_by_part, issued_lots_by_part)` 签名在 Task 2 实现与 `outsourcing.py` 调用一致；Task 3 使用 Task 1/2 已定接口和字段。
- **Review Focus**：5 条均映射测试（草稿预填/默认供应商 → Task1 test1/4；坏输入/状态 → Task1 test2/3；核销/隔离/无关联 → Task2 test1/2；生产中/草稿不推进/原子审计 → Task2 test1/3；订单详情/全流程 → Task3）。
- **Proportion**：计划以接口、具体断言与三个任务为主，未转写完整实现。
