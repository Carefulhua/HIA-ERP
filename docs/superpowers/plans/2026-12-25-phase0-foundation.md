# 阶段 0 地基：库存批次化 + 采购审批/批次收货 + 安全与测试基线 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 建立后续阶段依赖的地基：库存只经 `stock_move` 变动（仓库/批次/主仓缓存）、采购单审批与批次收货、CSRF/持久化密钥/随机初始管理员/gunicorn、`audit_log`、pytest 与 `models/` 包结构。

**Architecture:** 同一个 Flask 应用、同一个 SQLite。把 `models.py` 拆为 `models/` 包（`core.py` 保留既有函数并重导出），新增 `db.py`/`schema.py`/`audit.py`/`sequence.py`/`inventory.py`/`purchasing.py`。跨表写统一 `models.transaction()`（`BEGIN IMMEDIATE`），库存写只经 `models.inventory` 原语；采购审批/收货在模型层完成事务与校验，路由只做参数解析和权限判断。表单统一 Flask-WTF CSRF。

**Tech Stack:** Python 3.12、Flask 3.1.1、SQLite（WAL + `busy_timeout=5000`）、Jinja2/Bootstrap 5、Flask-WTF、openpyxl、pytest、gunicorn（单 worker + 线程）。

**Spec:** `docs/superpowers/specs/2026-12-25-order-production-integration-design.md`（本计划只覆盖 §7 的**阶段 0**；阶段 1–6 在此阶段验收后各自单独成计划）

## Global Constraints

- 库存变化只能经 `stock_move` 同一事务内更新 `stock_lot.qty` 与 `part.stock_qty`（主仓缓存）；禁止其他入口修改 `stock_qty`。
- v1 无质检：所有 `stock_lot` 即可用，不建 `qc_status`。
- 角色保持 `admin` / `approver` / `user`，不新增角色；PO 审批/取消限 `admin` 或 `approver`。
- 所有 POST 表单必须带 CSRF token；`SECRET_KEY` 不再每次启动随机；不再要求 `MATERIAL_PASSWORD`。
- 金额/数量用 `REAL`；不引入单位换算。
- 新表用 `CREATE TABLE IF NOT EXISTS`，新列先 `PRAGMA table_info` 检查再 `ALTER TABLE`；`schema_version` 记录阶段版本。
- 测试命令统一用仓库虚拟环境：`venv/bin/python -m pytest ...`；每个任务独立提交一次 git commit。
- 全部代码/提示文案用中文，风格沿用项目现有页面（Bootstrap 5 `base.html`）。

## Review Focus

1. **事务原子性与并发**：取号/收货/调整中途失败不得留下部分写入或重复单号；`BEGIN IMMEDIATE` 内校验并写入。
2. **绕过流水的库存写入**：`/material/<id>/update` 提交 `stock_qty`、`models.update_material({'stock_qty': ...})`、ECO 回滚恢复都不得改变库存；只有 `stock_in/stock_out/stock_move_fifo` 能改。
3. **CSRF 覆盖**：所有模板 POST 表单（含登录、导入、审批/取消）带 token；无 token 的 POST 返回 400。
4. **PO 非法输入**：未匹配主档/模糊匹配的行、待审批单收货、超收都拒绝且无副作用。
5. **初始化迁移幂等**：`init_db()` 重复启动不重复生成 `WH-MAIN`/期初批次，已有 `stock_qty > 0` 的主档迁移为 `initial` 批次。

---

### Task 1: 仓库基线、pytest 与持久化密钥

**Files:**
- Create: `.gitignore`, `tests/conftest.py`, `tests/test_app_factory.py`
- Modify: `requirements.txt`, `config.py`, `app.py`

**Interfaces:**
- Consumes: 现有 `Config`、`create_app()`。
- Produces:
  - `config.load_secret_key(secret_file: str | None = None, env_key: str | None = None) -> str`：`env_key` 非空直接用；否则读 `secret_file`（默认 `data/.secret_key`），不存在则生成 64 位 hex 并 `chmod 600` 后返回。
  - `config.Config.SECRET_KEY: str | None = os.environ.get('SECRET_KEY')`；删除 `MATERIAL_PASSWORD` 及其 `RuntimeError`。
  - `app.create_app(test_config: dict | None = None) -> Flask`：`from_object(Config)` 后 `update(test_config)`；`SECRET_KEY` 为空时调用 `load_secret_key(app.config.get('SECRET_KEY_FILE'))`；同步 `Config.DB_PATH = app.config['DB_PATH']`；创建数据目录。
  - `tests/conftest.py` 提供 `app`（临时 DB、`TESTING=True`、`SECRET_KEY='test-secret'`、`WTF_CSRF_ENABLED=False`）与 `client` fixture。

- [ ] **Step 1: 写失败测试**

`tests/test_app_factory.py`：

```python
import os
import config
from app import create_app


def test_load_secret_key_persists_and_uses_600_permissions(tmp_path):
    secret_file = tmp_path / '.secret_key'
    key1 = config.load_secret_key(str(secret_file), '')
    key2 = config.load_secret_key(str(secret_file), '')
    assert key1 == key2 and len(key1) >= 32
    assert oct(secret_file.stat().st_mode & 0o777) == '0o600'


def test_env_secret_key_wins_without_creating_file(tmp_path):
    secret_file = tmp_path / '.secret_key'
    assert config.load_secret_key(str(secret_file), 'from-env') == 'from-env'
    assert not secret_file.exists()


def test_secret_key_survives_app_restart(tmp_path):
    db = str(tmp_path / 'm.db')
    secret_file = str(tmp_path / '.secret_key')
    kw = {'TESTING': True, 'DB_PATH': db, 'SECRET_KEY_FILE': secret_file, 'WTF_CSRF_ENABLED': False}
    app1 = create_app(kw)
    app2 = create_app(kw)
    assert app1.secret_key and app1.secret_key == app2.secret_key
    assert not hasattr(config.Config, 'MATERIAL_PASSWORD')


def test_create_app_serves_login(tmp_path):
    app = create_app({'TESTING': True, 'DB_PATH': str(tmp_path / 'app.db'),
                      'SECRET_KEY': 'test', 'WTF_CSRF_ENABLED': False})
    assert os.path.exists(tmp_path / 'app.db')
    assert app.test_client().get('/login').status_code == 200
```

`tests/conftest.py`：

```python
import pytest
from app import create_app


@pytest.fixture
def app(tmp_path):
    return create_app({
        'TESTING': True,
        'DB_PATH': str(tmp_path / 'test.db'),
        'SECRET_KEY': 'test-secret',
        'WTF_CSRF_ENABLED': False,
    })


@pytest.fixture
def client(app):
    return app.test_client()
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_app_factory.py -q`
Expected: FAIL（`ModuleNotFoundError: pytest` 或 `ImportError: cannot import name 'load_secret_key'`）。

- [ ] **Step 3: 最小实现**

- `requirements.txt` 追加：`pytest==8.3.4`、`Flask-WTF==1.2.2`、`gunicorn==23.0.0`。
- `config.py`：删除 `MATERIAL_PASSWORD` 块；`SECRET_KEY = os.environ.get('SECRET_KEY')`；实现 `load_secret_key`（`os.makedirs(dirname, exist_ok=True)`，写文件后 `os.chmod(path, 0o600)`；注意 `env_key is None` 时才回退读 `os.environ.get('SECRET_KEY')`，显式传 `''` 视为强制读文件）。
- `app.py`：按 Interfaces 修改 `create_app`；注册蓝图、`models.init_db()` 等逻辑保持不变。
- `.gitignore`：

```
venv/
data/
__pycache__/
*.pyc
.pytest_cache/
.opencode/
```

- 安装依赖：`venv/bin/pip install -r requirements.txt`

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_app_factory.py -q`
Expected: 4 passed。

- [ ] **Step 5: 提交**

```bash
git init
git add .gitignore requirements.txt config.py app.py tests/
git add -A
git commit -m "chore: add pytest baseline, app factory test config and persistent secret key"
```

---

### Task 2: CSRF、随机初始管理员、gunicorn

**Files:**
- Modify: `app.py`, `models.py`（仅 `ensure_admin_seeded`）, `Dockerfile`, `docker-compose.yml`, `templates/*.html`（所有 POST 表单）
- Create: `tests/test_security.py`

**Interfaces:**
- Consumes: Task 1 的 `create_app`。
- Produces:
  - `create_app` 内 `CSRFProtect(app)`。
  - `models.ensure_admin_seeded()`：无用户时生成 `secrets.token_urlsafe(12)` 密码建 `admin`，`print(f'[material-manager] 已创建管理员账号 admin，初始密码：{password}（请登录后修改）')`；不再使用 `admin123`。
  - 所有 POST 表单内第一行子元素为 `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`。

- [ ] **Step 1: 写失败测试**

`tests/test_security.py`：

```python
import re
from pathlib import Path
import models
from app import create_app


def _csrf(html):
    m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', html)
    assert m, 'csrf_token input not found'
    return m.group(1)


def test_post_without_csrf_is_rejected(tmp_path):
    app = create_app({'TESTING': True, 'DB_PATH': str(tmp_path / 'c.db'),
                      'SECRET_KEY': 'k', 'WTF_CSRF_ENABLED': True})
    resp = app.test_client().post('/login', data={'username': 'x', 'password': 'y'})
    assert resp.status_code == 400


def test_login_with_csrf_succeeds(tmp_path):
    app = create_app({'TESTING': True, 'DB_PATH': str(tmp_path / 'c2.db'),
                      'SECRET_KEY': 'k', 'WTF_CSRF_ENABLED': True})
    models.create_user('tester', 'secret123', 'admin')
    client = app.test_client()
    token = _csrf(client.get('/login').get_data(as_text=True))
    resp = client.post('/login', data={'username': 'tester', 'password': 'secret123',
                                       'csrf_token': token})
    assert resp.status_code == 302
    assert client.get('/materials').status_code == 200


def test_every_post_form_template_has_csrf_token():
    for path in Path('templates').glob('*.html'):
        html = path.read_text(encoding='utf-8')
        forms = re.findall(r'<form\b[^>]*method=["\']post["\'][^>]*>(.*?)</form>',
                           html, re.S | re.I)
        for form in forms:
            assert 'csrf_token' in form, f'{path} has a POST form without csrf_token'


def test_initial_admin_password_is_random_and_printed(tmp_path, capsys):
    app = create_app({'TESTING': True, 'DB_PATH': str(tmp_path / 'a.db'),
                      'SECRET_KEY': 'k', 'WTF_CSRF_ENABLED': False})
    out = capsys.readouterr().out
    m = re.search(r'初始密码：(\S+?)（', out)
    assert m, out
    client = app.test_client()
    bad = client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    assert bad.status_code == 200
    good = client.post('/login', data={'username': 'admin', 'password': m.group(1)})
    assert good.status_code == 302


def test_gunicorn_and_no_compose_password():
    assert 'gunicorn' in Path('requirements.txt').read_text()
    assert 'Flask-WTF' in Path('requirements.txt').read_text()
    assert 'gunicorn' in Path('Dockerfile').read_text()
    assert 'MATERIAL_PASSWORD' not in Path('docker-compose.yml').read_text()
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_security.py -q`
Expected: FAIL（CSRF 未启用、模板缺 token、`admin123` 仍可用、Dockerfile 非 gunicorn）。

- [ ] **Step 3: 实现**

- `app.py`：`from flask_wtf.csrf import CSRFProtect`，`create_app` 里 `CSRFProtect(app)`（在设置 `SECRET_KEY` 之后）。
- 所有 `templates/*.html` 中 `<form ... method="POST" ...>` 内加 CSRF 隐藏输入（用上面的 `csrf_token` 测试逐个修正，约 28 个表单）。
- `models.py` 的 `ensure_admin_seeded`：`import secrets`；无用户时生成随机密码并 `print` 上述固定格式，`generate_password_hash(password)`。
- `Dockerfile`：`CMD ["gunicorn", "--workers", "1", "--threads", "4", "--bind", "0.0.0.0:5000", "app:create_app()"]`。
- `docker-compose.yml`：删除 `environment: MATERIAL_PASSWORD` 块（保留 ports/volumes）。

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_security.py tests/test_app_factory.py -q`
Expected: 全部 passed。

- [ ] **Step 5: 提交**

```bash
git add -A
git commit -m "feat: enable CSRF, random initial admin password and gunicorn entrypoint"
```

---

### Task 3: `models/` 包拆分、事务助手、schema/audit/sequence

**Files:**
- Move: `models.py` → `models/core.py`
- Create: `models/__init__.py`, `models/db.py`, `models/audit.py`, `models/schema.py`, `models/sequence.py`, `tests/test_db_schema.py`
- Modify: `models/core.py`（`init_db` 调用 `init_phase0_schema`）

**Interfaces:**
- `models.db.get_connection() -> sqlite3.Connection`：`sqlite3.connect(Config.DB_PATH)`、`row_factory=Row`、`PRAGMA journal_mode=WAL`、`PRAGMA foreign_keys=ON`、`PRAGMA busy_timeout=5000`。
- `models.db.transaction() -> contextmanager[Connection]`：`BEGIN IMMEDIATE`，正常 `commit()`，异常 `rollback()` 后重抛，最后 `close()`。
- `models.audit.log_audit(conn, user_id, entity_type, entity_id, action, detail=None) -> None`：写 `audit_log`（`detail` 为 `None` 存 `'{}'`，否则 `json.dumps(detail, ensure_ascii=False)`）。
- `models.audit.record_audit(user_id, entity_type, entity_id, action, detail=None) -> None`：开独立事务调用 `log_audit`。
- `models.sequence.next_document_number(conn, seq_type: str, prefix: str) -> str`：`name = f'{seq_type}:{YYYYMMDD}'`，在调用方事务内 `SELECT/UPDATE`（无行则 `INSERT value=1`），返回 `f'{prefix}-{YYYYMMDD}-{value:03d}'`。
- `models.schema.ensure_columns(conn, table: str, columns: dict[str, str]) -> None`：`PRAGMA table_info` 后对缺失列 `ALTER TABLE {table} ADD COLUMN {name} {ddl}`。
- `models.schema.init_phase0_schema(conn) -> None`：建 §3.4/§3.9 的 `warehouse`、`stock_lot`、`stock_move`、`audit_log` 与 `sequence(name TEXT PRIMARY KEY, value INTEGER NOT NULL DEFAULT 0)`、`schema_version(version INTEGER PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)`；给 `purchase_order` 补 `approved_by INTEGER, approved_at TIMESTAMP, source_type TEXT DEFAULT '', source_ref TEXT DEFAULT '', created_by INTEGER`；`INSERT OR IGNORE` 插入 `WH-MAIN/主仓/main` 与 `schema_version.version=1`。
- `models/__init__.py`：`from .core import *`，再显式导出 `get_connection, transaction, log_audit, record_audit, next_document_number, ensure_columns, init_phase0_schema`。

- [ ] **Step 1: 写失败测试**

`tests/test_db_schema.py`：

```python
import json
import models
from models import log_audit, next_document_number, transaction


def test_models_package_reexports_existing_api():
    assert callable(models.get_projects)
    assert callable(models.create_material)
    assert callable(models.get_connection)
    assert callable(models.transaction)


def test_init_db_creates_phase0_schema_idempotently(app):
    models.init_db()
    models.init_db()
    conn = models.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'warehouse', 'stock_lot', 'stock_move', 'audit_log', 'sequence',
            'schema_version'} <= tables
    assert conn.execute("SELECT COUNT(*) FROM warehouse WHERE code='WH-MAIN'").fetchone()[0] == 1
    cols = {r[1] for r in conn.execute('PRAGMA table_info(purchase_order)')}
    assert {'approved_by', 'approved_at', 'source_type', 'source_ref', 'created_by'} <= cols
    assert conn.execute('SELECT COUNT(*) FROM schema_version WHERE version=1').fetchone()[0] == 1
    conn.close()


def test_connection_sets_busy_timeout(app):
    conn = models.get_connection()
    assert conn.execute('PRAGMA busy_timeout').fetchone()[0] == 5000
    conn.close()


def test_next_document_number_increments_per_type(app):
    with transaction() as conn:
        first = next_document_number(conn, 'po', 'PO')
        second = next_document_number(conn, 'po', 'PO')
        other = next_document_number(conn, 'os', 'OS')
    assert first.startswith('PO-') and first.endswith('-001')
    assert second.endswith('-002') and other.startswith('OS-') and other.endswith('-001')


def test_log_audit_persists_detail(app):
    with transaction() as conn:
        log_audit(conn, 7, 'purchase_order', 3, 'approve', {'status': '已下单'})
    conn = models.get_connection()
    row = conn.execute("SELECT * FROM audit_log WHERE entity_type='purchase_order'").fetchone()
    conn.close()
    assert row['user_id'] == 7 and row['entity_id'] == 3 and row['action'] == 'approve'
    assert json.loads(row['detail_json']) == {'status': '已下单'}
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_db_schema.py -q`
Expected: FAIL（`models` 仍是单文件，缺新表与助手）。

- [ ] **Step 3: 实现**

- `git mv models.py models/core.py`；新建 `models/__init__.py`。
- `models/db.py` 实现连接与事务；`models/core.py` 删除原 `get_connection`，改为 `from .db import get_connection`。
- `models/schema.py` 写全部 DDL/列检查/种子（不含期初批次迁移，Task 4 再加）；`core.init_db()` 在 `conn.commit()` 前调用 `init_phase0_schema(conn)`。
- `models/audit.py`、`models/sequence.py` 按 Interfaces 实现。
- 确认全项目 `import models` 与 `from models import ...` 无需改动。

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_db_schema.py tests/test_app_factory.py tests/test_security.py -q`
Expected: 全部 passed。

- [ ] **Step 5: 提交**

```bash
git add -A
git commit -m "refactor: split models into package with transactions, schema version, audit and sequences"
```

---

### Task 4: 库存模型原语与期初迁移

**Files:**
- Create: `models/inventory.py`, `tests/test_inventory_models.py`
- Modify: `models/__init__.py`, `models/schema.py`（调用 `migrate_initial_stock`）, `models/core.py`（移除 `stock_qty` 直接写入口）, `tests/conftest.py`（`make_part`/`make_supplier`）

**Interfaces:**
- `models.inventory.get_warehouses() -> list[dict]`
- `get_lots(part_id=None, warehouse_id=None, include_zero=False) -> list[dict]`（join part、warehouse、supplier，按 `id`）
- `get_stock_moves(part_id=None, warehouse_id=None, move_type=None, page=1, per_page=50) -> tuple[list[dict], int]`（`warehouse_id` 匹配 from 或 to；join part、lot、from/to 仓库名；`id DESC`）
- `get_or_create_main_warehouse(conn) -> int`（`code='WH-MAIN'`）
- `get_or_create_subcontract_warehouse(conn, supplier_id: int) -> int`（`code=f'WH-SUB-{supplier_id}'`、`name=f'外协仓-{supplier_name}'`、`type='subcontract'`）
- `stock_in(conn, *, part_id, warehouse_id, qty, move_type, lot_no='', supplier_id=None, source_type='', source_id=None, ref_type='', ref_id=None, operator_id=None, notes='') -> int`：插入 `stock_lot` + `stock_move(from=None,to=warehouse)`，主仓时重算 `part.stock_qty`，返回 `lot_id`；`qty <= 0` 抛 `ValueError('数量必须大于0')`。
- `stock_out(conn, *, lot_id, qty, move_type, ref_type='', ref_id=None, operator_id=None, notes='') -> None`：校验 `qty>0` 且批次余量足够（不足抛 `ValueError('库存不足')`），扣减并写 `stock_move(from=批次仓库)`，主仓时重算缓存。
- `stock_move_fifo(conn, *, part_id, warehouse_id, qty, move_type, ref_type='', ref_id=None, operator_id=None, notes='', lot_ids=None) -> list[tuple[int, float]]`：按 `lot_ids` 指定顺序或 `ORDER BY received_at, id`，校验总量足够后逐批 `stock_out` 同参数，返回 `[(lot_id, 扣减量)]`。
- `migrate_initial_stock(conn) -> None`：对 `stock_qty > 0` 且主仓无任何 `stock_lot` 的 part，建 `lot_no='期初'`、`source_type='initial'` 的批次与一条 `move_type='期初'` 的 `stock_move`；重复调用无副作用。
- `models/__init__.py` 导出以上全部函数。
- `models/core.py`：
  - `_PART_UPDATE_FIELDS` 与 `update_material_by_part_number` 的 `allowed_fields`/part 分支去除 `stock_qty`；
  - `create_material` 的 `allowed` 去除 `stock_qty`（仍固定插入 0）；
  - `execute_eco` 恢复采购数据的 UPDATE 去除 `stock_qty = ?` 与对应参数。

- [ ] **Step 1: 写失败测试**

`tests/conftest.py` 追加：

```python
import models


@pytest.fixture
def make_part(app):
    def _make(part_number='R-0001', **overrides):
        fields = {'part_number': part_number, 'description': 'part ' + part_number,
                  'unit': 'PCS', 'approval_status': 'approved'}
        fields.update(overrides)
        return models.create_material(None, fields)
    return _make


@pytest.fixture
def make_supplier(app):
    def _make(name='Supplier A'):
        return models.create_supplier(name)
    return _make
```

`tests/test_inventory_models.py`：

```python
import pytest
import models
from models import transaction


def test_stock_in_creates_lot_move_and_updates_main_cache(app, make_part):
    part_id = make_part()
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        lot_id = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=100,
                                 move_type='采购入库', lot_no='L1', source_type='purchase',
                                 source_id=1, ref_type='purchase_order', ref_id=1,
                                 operator_id=1)
    lot = models.get_lots(part_id=part_id)[0]
    assert lot['id'] == lot_id and lot['qty'] == 100 and lot['lot_no'] == 'L1'
    assert models.get_material(part_id)['stock_qty'] == 100
    moves, total = models.get_stock_moves(part_id=part_id)
    assert total == 1 and moves[0]['move_type'] == '采购入库'
    assert moves[0]['to_warehouse_id'] == wh and moves[0]['lot_id'] == lot_id


def test_stock_out_rejects_insufficient_and_updates_cache(app, make_part):
    part_id = make_part()
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        lot_id = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=100,
                                 move_type='期初', lot_no='L1')
        models.stock_out(conn, lot_id=lot_id, qty=40, move_type='库存调整')
    assert models.get_lots(part_id=part_id)[0]['qty'] == 60
    assert models.get_material(part_id)['stock_qty'] == 60
    with pytest.raises(ValueError, match='库存不足'):
        with transaction() as conn:
            models.stock_out(conn, lot_id=lot_id, qty=70, move_type='库存调整')
    assert models.get_lots(part_id=part_id)[0]['qty'] == 60
    assert models.get_material(part_id)['stock_qty'] == 60


def test_stock_move_fifo_uses_oldest_lots_and_explicit_order(app, make_part):
    part_id = make_part()
    with transaction() as conn:
        wh = models.get_or_create_main_warehouse(conn)
        lot1 = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=30,
                               move_type='期初', lot_no='A')
        lot2 = models.stock_in(conn, part_id=part_id, warehouse_id=wh, qty=50,
                               move_type='期初', lot_no='B')
        alloc = models.stock_move_fifo(conn, part_id=part_id, warehouse_id=wh, qty=40,
                                       move_type='库存调整')
        assert alloc == [(lot1, 30.0), (lot2, 10.0)]
        alloc2 = models.stock_move_fifo(conn, part_id=part_id, warehouse_id=wh, qty=5,
                                        move_type='库存调整', lot_ids=[lot2])
        assert alloc2 == [(lot2, 5.0)]
    assert models.get_lots(part_id=part_id)[0]['qty'] == 0
    assert models.get_lots(part_id=part_id)[1]['qty'] == 35
    assert models.get_material(part_id)['stock_qty'] == 35


def test_initial_stock_migration_is_idempotent(app, make_part):
    part_id = make_part()
    conn = models.get_connection()
    conn.execute('UPDATE part SET stock_qty = 25 WHERE id = ?', (part_id,))
    conn.commit()
    conn.close()
    with transaction() as conn:
        models.migrate_initial_stock(conn)
        models.migrate_initial_stock(conn)
    lots = models.get_lots(part_id=part_id)
    assert len(lots) == 1 and lots[0]['qty'] == 25
    assert lots[0]['source_type'] == 'initial' and lots[0]['lot_no'] == '期初'
    moves, total = models.get_stock_moves(part_id=part_id)
    assert total == 1 and moves[0]['move_type'] == '期初'


def test_subcontract_warehouse_is_not_in_main_cache(app, make_part, make_supplier):
    part_id = make_part()
    supplier_id = make_supplier('加工厂 A')
    with transaction() as conn:
        wh1 = models.get_or_create_subcontract_warehouse(conn, supplier_id)
        wh2 = models.get_or_create_subcontract_warehouse(conn, supplier_id)
        assert wh1 == wh2
        models.stock_in(conn, part_id=part_id, warehouse_id=wh1, qty=12,
                        move_type='委外发料', lot_no='S1')
    wh = next(w for w in models.get_warehouses() if w['id'] == wh1)
    assert wh['type'] == 'subcontract' and wh['supplier_id'] == supplier_id
    assert models.get_material(part_id)['stock_qty'] == 0
    assert models.get_lots(part_id=part_id, warehouse_id=wh1)[0]['qty'] == 12


def test_update_material_cannot_write_stock_qty(app, make_part):
    part_id = make_part()
    models.update_material(part_id, {'stock_qty': 999, 'moq': 5})
    material = models.get_material(part_id)
    assert material['stock_qty'] == 0 and material['moq'] == 5
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_inventory_models.py -q`
Expected: FAIL（`models.get_or_create_main_warehouse` 不存在）。

- [ ] **Step 3: 实现**

- 按 Interfaces 写 `models/inventory.py`；所有函数只接收 `conn`、不 commit。
- `models/schema.py` 的 `init_phase0_schema` 末尾 `from .inventory import migrate_initial_stock; migrate_initial_stock(conn)`（放在 seed 主仓之后）；`models/__init__.py` 导出库存函数。
- 按 Interfaces 修改 `models/core.py` 的三处 `stock_qty` 写入点。

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_inventory_models.py tests/test_db_schema.py -q`
Expected: 全部 passed。

- [ ] **Step 5: 提交**

```bash
git add -A
git commit -m "feat: add warehouse/lot stock primitives and initial stock migration"
```

---

### Task 5: 库存路由与页面

**Files:**
- Modify: `routes/inventory.py`, `templates/inventory_log.html`, `templates/base.html`
- Create: `templates/stock.html`, `tests/test_inventory_routes.py`
- Modify: `tests/conftest.py`（`make_user`/`login` fixtures）

**Interfaces:**
- Consumes: Task 4 的库存函数、`models.transaction`、`models.record_audit`。
- Produces 端点：
  - `inventory.stock_overview` — GET `/stock`：参数 `warehouse_id`、`part_id`、`page`；模板变量 `warehouses, lots, moves, total_moves, page, total_pages, warehouse_id, part_id`。
  - `inventory.adjust_stock` — POST `/stock/adjust`（登录）：表单 `part_id, warehouse_id, direction('in'|'out'), qty, lot_id(可选), notes`；`in` 调 `stock_in(move_type='库存调整', lot_no=notes or '手工调整', source_type='adjust', ref_type='adjust')`，`out` 指定 `lot_id` 时 `stock_out`，否则 `stock_move_fifo`；同一事务 `log_audit(conn, user_id, 'stock', part_id, 'adjust', {...})`；异常 flash 并重定向，成功 flash 并重定向 `/stock?part_id=...`。
  - `inventory.material_inventory` — GET `/materials/<int:material_id>/inventory`：渲染 `material, lots, moves, total_moves`。
  - `inventory.inventory_log` — GET `/inventory`：`redirect(url_for('inventory.stock_overview'))`。
  - 删除旧的 `/materials/<int:material_id>/adjust` 路由与 `models.INVENTORY_LOG_TYPES` 引用。
- `templates/base.html` 采购管理下拉中「库存变动」改为 `url_for('inventory.stock_overview')`、文字「库存与批次」。

- [ ] **Step 1: 写失败测试**

`tests/conftest.py` 追加：

```python
@pytest.fixture
def make_user(app):
    def _make(username='tester', password='pass123', role='user'):
        return models.create_user(username, password, role)
    return _make


@pytest.fixture
def login(client):
    def _login(username='tester', password='pass123'):
        return client.post('/login', data={'username': username, 'password': password})
    return _login
```

`tests/test_inventory_routes.py`：

```python
import models


def _main_wh(app):
    conn = models.get_connection()
    wh_id = conn.execute("SELECT id FROM warehouse WHERE code='WH-MAIN'").fetchone()[0]
    conn.close()
    return wh_id


def test_adjust_in_out_and_error_flash(client, login, make_user, make_part, app):
    make_user()
    login()
    part_id = make_part()
    wh_id = _main_wh(app)
    r = client.post('/stock/adjust', data={
        'part_id': part_id, 'warehouse_id': wh_id, 'direction': 'in',
        'qty': '15', 'notes': '初盘'}, follow_redirects=True)
    assert r.status_code == 200 and '成功' in r.get_data(as_text=True)
    lot = models.get_lots(part_id=part_id)[0]
    assert lot['qty'] == 15 and lot['lot_no'] == '初盘'
    assert models.get_material(part_id)['stock_qty'] == 15

    client.post('/stock/adjust', data={
        'part_id': part_id, 'warehouse_id': wh_id, 'direction': 'out',
        'qty': '5', 'lot_id': str(lot['id'])}, follow_redirects=True)
    assert models.get_lots(part_id=part_id)[0]['qty'] == 10
    assert models.get_material(part_id)['stock_qty'] == 10

    r = client.post('/stock/adjust', data={
        'part_id': part_id, 'warehouse_id': wh_id, 'direction': 'out',
        'qty': '999'}, follow_redirects=True)
    assert '库存不足' in r.get_data(as_text=True)
    assert models.get_lots(part_id=part_id)[0]['qty'] == 10

    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='stock' AND action='adjust'").fetchone()[0] == 2
    conn.close()


def test_stock_and_material_inventory_pages(client, login, make_user, make_part, app):
    make_user()
    login()
    part_id = make_part()
    wh_id = _main_wh(app)
    client.post('/stock/adjust', data={
        'part_id': part_id, 'warehouse_id': wh_id, 'direction': 'in',
        'qty': '7', 'notes': '批次-X'})
    page = client.get('/stock')
    assert page.status_code == 200 and '批次-X' in page.get_data(as_text=True)
    page = client.get(f'/materials/{part_id}/inventory')
    html = page.get_data(as_text=True)
    assert page.status_code == 200 and '库存调整' in html
    resp = client.get('/inventory')
    assert resp.status_code == 302 and resp.headers['Location'].endswith('/stock')
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_inventory_routes.py -q`
Expected: FAIL（`/stock` 404、路由仍是旧库存逻辑）。

- [ ] **Step 3: 实现**

- 按 Interfaces 重写 `routes/inventory.py`；数量用 `float`，`qty <= 0` flash `'数量必须大于0'`；`ValueError` 捕获后 flash `str(e)`。
- `templates/stock.html`：extends `base.html`；筛选表单（GET，仓库下拉、`part_id`）；批次表（物料编码/名称、仓库、批次号、数量、来源类型、来源单据、收货时间）；调整表单（POST `/stock/adjust` + csrf，字段同上，`part_id` 在已筛选时用 hidden + 显示物料名，否则数字输入 `part_id`）；移动流水表。所有金额/数量直接显示，避免未定义变量。
- `templates/inventory_log.html` 重写为：物料信息头 + 该物料批次表 + 移动流水表（列含类型、数量、从/到仓库、批次、备注、时间），删除旧库存增减表单。
- `templates/base.html` 改导航链接。

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_inventory_routes.py tests/test_inventory_models.py tests/test_security.py -q`
Expected: 全部 passed（含模板 CSRF 扫描）。

- [ ] **Step 5: 提交**

```bash
git add -A
git commit -m "feat: stock batch pages and adjustment flow via stock moves"
```

---

### Task 6: 采购单模型（取号、创建、审批、取消）

**Files:**
- Create: `models/purchasing.py`, `tests/test_purchasing_models.py`
- Modify: `models/__init__.py`, `models/core.py`（删除旧 PO/旧库存流水函数）

**Interfaces:**
- `models.purchasing.PO_STATUSES = ['待审批', '已下单', '部分到货', '已完成', '已取消']`
- `resolve_po_part(part_number: str) -> dict | None`：按 `part.part_number` 或 `part.internal_pn` 精确匹配；无匹配返回 `None`；匹配到多个 part 抛 `ValueError(f'料号 {part_number} 匹配到多个主档，请改用物料ID')`。
- `create_po(supplier_id, project_id, items, notes='', ordered_at=None, expected_at=None, created_by=None, source_type='manual', source_ref='') -> tuple[int, str]`：独立 `transaction()`；校验供应商存在、`items` 非空；每个 item 通过 `material_id`（校验 part 存在）或 `part_number`（`resolve` 逻辑，缺失/多匹配报错，错误消息含 `第 {行号} 行`）解析；`quantity > 0`、`unit_price >= 0`；单号 `next_document_number(conn, 'po', 'PO')`；`status='待审批'`；`part_number`/`description` 以主档为准、description 为空时回退主档；写 `audit_log` create；任何错误整体回滚。
- `approve_po(po_id: int, user_id: int) -> None`：仅 `待审批` 可审批；置 `已下单`、`approved_by`、`approved_at`（`datetime.now().isoformat()`）、`updated_at`；审计 `approve`；否则 `ValueError`。
- `cancel_po(po_id: int, user_id: int) -> None`：仅 `待审批/已下单/部分到货` 可取消，置 `已取消`；审计 `cancel`。
- 读函数保持原签名：`get_pos(project_id=None, supplier_id=None, status=None, page=1, per_page=50) -> tuple[list[dict], int]`、`get_po(po_id) -> dict | None`（带 `supplier_name, project_name, approved_by_name`）、`get_po_items(po_id) -> list[dict]`。
- `models/core.py` 删除：`get_next_order_number`、`create_po`、`get_pos`、`get_po`、`get_po_items`、`update_po_status`、`update_po_item_received`、`PO_STATUSES`、`INVENTORY_LOG_TYPES`、`add_inventory_log`、`get_inventory_logs`（旧 `inventory_log` 表只读保留）。

- [ ] **Step 1: 写失败测试**

`tests/test_purchasing_models.py`：

```python
import pytest
import models


def test_create_po_resolves_parts_and_numbers(app, make_part, make_supplier):
    p1 = make_part('R-001')
    p2 = make_part('R-002', internal_pn='5001000099')
    sid = make_supplier()
    po_id, num = models.create_po(sid, None, [
        {'part_number': 'R-001', 'quantity': 2, 'unit_price': 1.5},
        {'part_number': '5001000099', 'quantity': 3, 'unit_price': 2},
    ], created_by=1)
    assert num.startswith('PO-') and num.endswith('-001')
    po = models.get_po(po_id)
    assert po['status'] == '待审批' and po['total_amount'] == 9.0
    items = models.get_po_items(po_id)
    assert [i['material_id'] for i in items] == [p1, p2]
    _, num2 = models.create_po(sid, None, [{'part_number': 'R-001', 'quantity': 1}])
    assert num2.endswith('-002')
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity_type='purchase_order' AND action='create'").fetchone()[0] == 2
    conn.close()


def test_create_po_is_atomic_on_unresolved_or_invalid_items(app, make_part, make_supplier):
    make_part('R-001')
    sid = make_supplier()
    with pytest.raises(ValueError, match='未匹配'):
        models.create_po(sid, None, [
            {'part_number': 'R-001', 'quantity': 2, 'unit_price': 1},
            {'part_number': 'NOPE', 'quantity': 1},
        ])
    with pytest.raises(ValueError):
        models.create_po(sid, None, [{'part_number': 'R-001', 'quantity': 0}])
    with pytest.raises(ValueError):
        models.create_po(sid, None, [])
    assert models.get_pos()[1] == 0
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM purchase_order_item').fetchone()[0] == 0
    conn.close()


def test_resolve_po_part(app, make_part):
    pid = make_part('R-010', internal_pn='5001000010')
    assert models.resolve_po_part('R-010')['id'] == pid
    assert models.resolve_po_part('5001000010')['id'] == pid
    assert models.resolve_po_part('NOPE') is None
    make_part('R-010')
    with pytest.raises(ValueError, match='多个主档'):
        models.resolve_po_part('R-010')


def test_approve_and_cancel_rules(app, make_part, make_supplier):
    make_part('R-001')
    sid = make_supplier()
    po_id, _ = models.create_po(sid, None, [{'part_number': 'R-001', 'quantity': 1}])
    models.approve_po(po_id, 2)
    po = models.get_po(po_id)
    assert po['status'] == '已下单' and po['approved_by'] == 2 and po['approved_at']
    with pytest.raises(ValueError):
        models.approve_po(po_id, 2)
    models.cancel_po(po_id, 2)
    assert models.get_po(po_id)['status'] == '已取消'
    po2, _ = models.create_po(sid, None, [{'part_number': 'R-001', 'quantity': 1}])
    conn = models.get_connection()
    conn.execute("UPDATE purchase_order SET status='已完成' WHERE id=?", (po2,))
    conn.commit()
    conn.close()
    with pytest.raises(ValueError):
        models.cancel_po(po2, 2)
    with pytest.raises(ValueError):
        models.approve_po(9999, 2)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_purchasing_models.py -q`
Expected: FAIL（`models.create_po` 仍是旧实现，参数/状态不符）。

- [ ] **Step 3: 实现**

- 新建 `models/purchasing.py` 按 Interfaces 实现；内部 `_resolve_po_part(conn, pn)` 与 `_create_po(conn, ...)`；`create_po` 用 `with transaction() as conn: return ...`。
- `models/__init__.py` 追加 `from .purchasing import *`（放在 `core` 之后）；`models/purchasing.py` 用 `__all__` 明确导出。
- `models/core.py` 删除旧 PO 与旧库存流水函数/常量。

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_purchasing_models.py tests/test_inventory_models.py -q`
Expected: 全部 passed。

- [ ] **Step 5: 提交**

```bash
git add -A
git commit -m "feat: purchase order model with sequence numbering, approval and cancellation"
```

---

### Task 7: 采购批次收货

**Files:**
- Modify: `models/purchasing.py`
- Create: `tests/test_po_receiving.py`

**Interfaces:**
- `models.purchasing.receive_po(po_id: int, receipts: dict[int, float], user_id: int) -> dict`：
  - 独立 `transaction()`；订单不存在/状态不在 `已下单/部分到货` → `ValueError`；
  - `receipts` 为 `{purchase_order_item.id: 本次数量}`，忽略 `<=0` 但全空时抛 `ValueError('请填写收货数量')`；数量非数字抛 `ValueError('收货数量格式错误')`；
  - 事务内先整体校验：item 属于该 PO、`material_id` 非空、`received_qty + qty <= quantity + 1e-9`，否则 `ValueError` 且不写任何行；
  - 每行：`stock_in(conn, part_id=item['material_id'], warehouse_id=main_wh, qty=amt, move_type='采购入库', lot_no=f'{po["order_number"]}-{item["id"]}-{datetime.now():%Y%m%d%H%M%S}', supplier_id=po['supplier_id'], source_type='purchase', source_id=po_id, ref_type='purchase_order', ref_id=po_id, operator_id=user_id, notes=po['order_number'])`；更新 `purchase_order_item.received_qty`；
  - 全部行 `received_qty >= quantity - 1e-9` → PO `已完成`，否则 `部分到货`；写 `audit_log` action `receive`（detail 含 `receipts` 与 `status`）；
  - 返回 `{'status': new_status, 'received': {item_id: amt}}`。

- [ ] **Step 1: 写失败测试**

`tests/test_po_receiving.py`：

```python
import pytest
import models


def _approved_po(make_part, make_supplier, qty=10):
    part_id = make_part('R-100')
    sid = make_supplier('S1')
    po_id, _ = models.create_po(sid, None, [
        {'part_number': 'R-100', 'quantity': qty, 'unit_price': 2}], created_by=1)
    models.approve_po(po_id, 1)
    return po_id, models.get_po_items(po_id)[0], part_id


def test_receive_po_creates_lot_move_and_updates_cache(app, make_part, make_supplier):
    po_id, item, part_id = _approved_po(make_part, make_supplier)
    result = models.receive_po(po_id, {item['id']: 6}, user_id=3)
    assert result['status'] == '部分到货'
    assert models.get_po(po_id)['status'] == '部分到货'
    assert models.get_po_items(po_id)[0]['received_qty'] == 6
    lot = models.get_lots(part_id=part_id)[0]
    assert lot['qty'] == 6 and lot['source_type'] == 'purchase'
    assert lot['source_id'] == po_id and lot['supplier_id'] == models.get_po(po_id)['supplier_id']
    assert models.get_po(po_id)['order_number'] in lot['lot_no']
    moves, total = models.get_stock_moves(part_id=part_id)
    assert total == 1 and moves[0]['move_type'] == '采购入库'
    assert models.get_material(part_id)['stock_qty'] == 6
    conn = models.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='receive'").fetchone()[0] == 1
    conn.close()


def test_receive_po_blocks_pending_and_empty(app, make_part, make_supplier):
    part_id = make_part('R-101')
    sid = make_supplier('S1')
    po_id, _ = models.create_po(sid, None, [{'part_number': 'R-101', 'quantity': 5}])
    item = models.get_po_items(po_id)[0]
    with pytest.raises(ValueError, match='状态'):
        models.receive_po(po_id, {item['id']: 1}, 1)
    models.approve_po(po_id, 1)
    with pytest.raises(ValueError, match='收货数量'):
        models.receive_po(po_id, {}, 1)
    assert models.get_lots(part_id=part_id) == []
    assert models.get_po(po_id)['status'] == '已下单'


def test_receive_po_rejects_over_receive_atomically(app, make_part, make_supplier):
    make_part('R-102')
    make_part('R-103')
    sid = make_supplier('S1')
    po_id, _ = models.create_po(sid, None, [
        {'part_number': 'R-102', 'quantity': 10},
        {'part_number': 'R-103', 'quantity': 10},
    ])
    models.approve_po(po_id, 1)
    items = models.get_po_items(po_id)
    with pytest.raises(ValueError, match='超过'):
        models.receive_po(po_id, {items[0]['id']: 5, items[1]['id']: 11}, 3)
    assert [i['received_qty'] for i in models.get_po_items(po_id)] == [0, 0]
    assert models.get_po(po_id)['status'] == '已下单'
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM stock_lot').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM stock_move').fetchone()[0] == 0
    conn.close()


def test_receive_po_completes_after_multiple_receipts(app, make_part, make_supplier):
    po_id, item, part_id = _approved_po(make_part, make_supplier, qty=10)
    models.receive_po(po_id, {item['id']: 6}, 1)
    result = models.receive_po(po_id, {item['id']: 4}, 1)
    assert result['status'] == '已完成'
    assert models.get_lots(part_id=part_id)[0]['qty'] + models.get_lots(part_id=part_id)[1]['qty'] == 10
    assert models.get_material(part_id)['stock_qty'] == 10
    with pytest.raises(ValueError):
        models.receive_po(po_id, {item['id']: 1}, 1)


def test_receive_po_requires_material_link(app, make_part, make_supplier):
    po_id, item, _ = _approved_po(make_part, make_supplier)
    conn = models.get_connection()
    conn.execute('UPDATE purchase_order_item SET material_id=NULL WHERE id=?', (item['id'],))
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match='物料'):
        models.receive_po(po_id, {item['id']: 1}, 1)
    conn = models.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM stock_lot').fetchone()[0] == 0
    conn.close()
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_po_receiving.py -q`
Expected: FAIL（`AttributeError: module 'models' has no attribute 'receive_po'`）。

- [ ] **Step 3: 实现**

按 Interfaces 在 `models/purchasing.py` 增加 `receive_po`（复用 `get_or_create_main_warehouse`、`stock_in`、`log_audit`），并加入 `__all__`。

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_po_receiving.py tests/test_purchasing_models.py -q`
Expected: 全部 passed。

- [ ] **Step 5: 提交**

```bash
git add -A
git commit -m "feat: purchase order batch receiving into stock lots"
```

---

### Task 8: 采购路由、模板与 Excel 导入改造

**Files:**
- Modify: `routes/purchase_orders.py`, `routes/materials.py`, `templates/po_detail.html`, `templates/po_form.html`, `templates/po_import.html`, `templates/material_detail.html`
- Create: `tests/test_po_routes.py`

**Interfaces:**
- 端点（`po` 蓝图）：
  - `GET/POST /purchase-orders/create`：不要求 `material_id[]`；提交 `part_number[]`（料号或内部料号）、`quantity[]`、`unit_price[]`、`description[]` 可空；调用 `models.create_po(..., created_by=session['user_id'])`，`ValueError` → flash 错误并重定向新建页。
  - `GET /purchase-orders/<id>`：模板含 `po`、`items`；不再传 `statuses` 用于改状态。
  - `POST /purchase-orders/<id>/approve`（`po.approve_po`）：`login_required`；`can_approve(models.get_user(session['user_id']))` 否则 `abort(403)`；调 `models.approve_po`。
  - `POST /purchase-orders/<id>/cancel`（`po.cancel_po`）：同上权限；调 `models.cancel_po`。
  - `POST /purchase-orders/<id>/receive`（`po.receive_items`）：`login_required`；逐行读 `request.form.get(f'item_qty_{item["id"]}')` 解析 float，非空且 `>0` 的进 `receipts`；调 `models.receive_po(id, receipts, session['user_id'])`；成功 flash `收货成功，订单状态: {status}`；`ValueError` flash 错误。
  - 删除 `POST /purchase-orders/<id>/status` 与 `update_po_status` 端点。
  - `POST /purchase-orders/import`：`_parse_po_excel` 每行加 `_row`（Excel 行号）；对每个数据行调用 `models.resolve_po_part(part_number)`；不匹配/多匹配收集 `errors` 中 `f'第{row["_row"]}行 料号 {pn or "(空)"} 未匹配到物料主档'` 并跳过该行；其余行按原 `(supplier, project, ordered_at)` 分组、带 `material_id` 调 `models.create_po`；无有效行的组不建单；结果仍在 `po_import.html` 显示 `result.errors`。
- `routes/materials.py` 更新：数字字段循环移除 `'stock_qty'`；`templates/material_detail.html` 移除 `stock_qty` 输入（改为只读显示「库存数量由库存流水维护」）。

- [ ] **Step 1: 写失败测试**

`tests/test_po_routes.py`：

```python
import io
from openpyxl import Workbook
import models


def _po(make_part, make_supplier, part_number='R-200', qty=10):
    make_part(part_number)
    sid = make_supplier('S1')
    po_id, _ = models.create_po(sid, None, [{'part_number': part_number, 'quantity': qty, 'unit_price': 2}], created_by=1)
    item = models.get_po_items(po_id)[0]
    return po_id, item, sid


def test_approve_cancel_route_permissions(client, login, make_user, make_part, make_supplier):
    po_id, _, _ = _po(make_part, make_supplier)
    make_user('u1', 'pw123456', 'user')
    make_user('ap', 'pw123456', 'approver')
    login('u1', 'pw123456')
    assert client.post(f'/purchase-orders/{po_id}/approve').status_code == 403
    client.get('/logout')
    login('ap', 'pw123456')
    r = client.post(f'/purchase-orders/{po_id}/approve')
    assert r.status_code == 302 and models.get_po(po_id)['status'] == '已下单'
    assert client.post(f'/purchase-orders/{po_id}/cancel').status_code == 302
    assert models.get_po(po_id)['status'] == '已取消'


def test_receive_route_reads_item_qty_fields(client, login, make_user, make_part, make_supplier):
    po_id, item, _ = _po(make_part, make_supplier, 'R-201')
    make_user()
    login()
    r = client.post(f'/purchase-orders/{po_id}/receive', data={f'item_qty_{item["id"]}': '4'})
    assert r.status_code == 302
    assert models.get_po(po_id)['status'] == '部分到货'
    assert models.get_po_items(po_id)[0]['received_qty'] == 4
    assert models.get_material(item['material_id'])['stock_qty'] == 4


def test_create_po_route_resolves_part_number(client, login, make_user, make_part, make_supplier):
    make_user()
    login()
    make_part('R-202')
    sid = make_supplier('S1')
    r = client.post('/purchase-orders/create', data={
        'supplier_id': sid, 'part_number[]': ['R-202'], 'description[]': [''],
        'quantity[]': ['2'], 'unit_price[]': ['3']})
    assert r.status_code == 302
    pos, total = models.get_pos()
    assert total == 1 and pos[0]['status'] == '待审批'
    assert models.get_po_items(pos[0]['id'])[0]['material_id'] is not None
    r = client.post('/purchase-orders/create', data={
        'supplier_id': sid, 'part_number[]': ['NOPE'], 'description[]': [''],
        'quantity[]': ['1'], 'unit_price[]': ['1']}, follow_redirects=True)
    assert '未匹配' in r.get_data(as_text=True)
    assert models.get_pos()[1] == 1


def test_material_update_route_ignores_stock_qty(client, login, make_user, make_part):
    make_user('boss', 'pw123456', 'admin')
    login('boss', 'pw123456')
    part_id = make_part('R-203')
    r = client.post(f'/material/{part_id}/update',
                    data={'part_number': 'R-203', 'stock_qty': '999'}, follow_redirects=True)
    assert r.status_code == 200
    assert models.get_material(part_id)['stock_qty'] == 0


def test_import_po_matches_internal_pn_and_reports_bad_row(client, login, make_user, make_part, make_supplier):
    make_user()
    login()
    make_part('R-204', internal_pn='5001000204')
    make_supplier('S1')
    wb = Workbook()
    ws = wb.active
    ws.append(['供应商', '料号', '描述', '数量', '单价', '下单日期'])
    ws.append(['S1', '5001000204', 'ok', 2, 5, '2026-12-25'])
    ws.append(['S1', 'NOPE', 'bad', 1, 1, '2026-12-25'])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    r = client.post('/purchase-orders/import', data={'file': (buf, 'po.xlsx')},
                    content_type='multipart/form-data')
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and 'NOPE' in html and '第3行' in html
    pos, total = models.get_pos()
    assert total == 1
    items = models.get_po_items(pos[0]['id'])
    assert len(items) == 1 and items[0]['material_id'] is not None


def test_manual_po_status_route_removed(client, login, make_user, make_part, make_supplier):
    po_id, _, _ = _po(make_part, make_supplier, 'R-205')
    make_user()
    login()
    assert client.post(f'/purchase-orders/{po_id}/status', data={'status': '已完成'}).status_code == 404
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_po_routes.py -q`
Expected: FAIL（旧路由使用 `update_po_status`/`material_id[]`，导入不解析主档）。

- [ ] **Step 3: 实现**

- 按 Interfaces 重写 `routes/purchase_orders.py`（`abort` 从 flask 导入、`can_approve` 从 `routes.auth` 导入）；`po_detail` 渲染 `items`。
- `templates/po_detail.html`：
  - 状态区：`待审批` 且 `current_user.role in ('admin','approver')` 显示「审批通过」「取消订单」两个 POST 表单（带 csrf）；`已下单/部分到货` 且为审批角色显示「取消订单」；其他状态显示文字。
  - 收货表单：表头/输入列使用 `name="item_qty_{{ item.id }}"`，仅在 `po.status in ('已下单','部分到货')` 显示。
  - 订单信息补充 `来源类型`、`来源单据`、`审批人`、`审批时间`（为空显示 `-`）。
- `templates/po_form.html`：列头「名称」改「料号/内部料号」，移除隐藏 `material_id[]` 依赖（可保留字段但不再要求），JS 新增行使用同样字段名。
- `templates/po_import.html`：保持现有 `result.errors` 展示，页面上说明「料号需匹配主档的料号或内部料号，匹配不到的行会被拒绝」。
- `routes/materials.py` 与 `templates/material_detail.html` 按 Interfaces 去掉 `stock_qty` 编辑入口。

- [ ] **Step 4: 运行测试确认通过**

Run: `venv/bin/python -m pytest tests/test_po_routes.py tests/test_security.py -q`
Expected: 全部 passed（含所有 POST 表单 CSRF 扫描）。

- [ ] **Step 5: 提交**

```bash
git add -A
git commit -m "feat: PO approval/cancel/batch-receive routes and part-resolved Excel import"
```

---

### Task 9: 物料操作审计接线与阶段验收

**Files:**
- Modify: `routes/materials.py`
- Create: `tests/test_audit_wiring.py`

**Interfaces:**
- Consumes: `models.record_audit(user_id, entity_type, entity_id, action, detail=None)`。
- Produces 审计记录：
  - `/material/<id>/update` 成功 → `entity_type='part'`, `action='update'`, `detail={'fields': sorted(fields.keys())}`；
  - 审批通过/驳回 → `entity_type='part'`, `action='approve'|'reject'`, `detail={'comment': comment}`；
  - 启用/作废 → `entity_type='part'`, `action='activate'|'deactivate'`。

- [ ] **Step 1: 写失败测试**

`tests/test_audit_wiring.py`：

```python
import models


def _audit_row(entity_type, action):
    conn = models.get_connection()
    row = conn.execute(
        'SELECT * FROM audit_log WHERE entity_type=? AND action=? ORDER BY id DESC LIMIT 1',
        (entity_type, action)).fetchone()
    conn.close()
    return row


def test_material_update_route_records_audit(client, login, make_user, make_part):
    make_user('boss', 'pw123456', 'admin')
    login('boss', 'pw123456')
    part_id = make_part('R-500')
    client.post(f'/material/{part_id}/update',
                data={'part_number': 'R-500', 'description': 'new desc'},
                follow_redirects=True)
    row = _audit_row('part', 'update')
    assert row and row['entity_id'] == part_id
    assert 'description' in row['detail_json']


def test_material_approve_route_records_audit(client, login, make_user, make_part):
    make_user('boss', 'pw123456', 'admin')
    login('boss', 'pw123456')
    part_id = make_part('R-501', approval_status='pending')
    client.post(f'/material/{part_id}/approve',
                data={'review_comment': 'ok'}, follow_redirects=True)
    row = _audit_row('part', 'approve')
    assert row and row['entity_id'] == part_id and 'ok' in row['detail_json']
```

- [ ] **Step 2: 运行测试确认失败**

Run: `venv/bin/python -m pytest tests/test_audit_wiring.py -q`
Expected: FAIL（审计表无记录）。

- [ ] **Step 3: 实现**

在 `routes/materials.py` 的 `update_material`、`approve_material`、`reject_material`、`toggle_material_active` 成功分支调用 `models.record_audit(...)`（参数按 Interfaces）。

- [ ] **Step 4: 全量测试与静态核验**

Run: `venv/bin/python -m pytest -q`
Expected: 全部 passed。
Run: `venv/bin/python -c "import app, models; print('ok')"`
Expected: 输出 `ok`。
Run: `grep -rn "MATERIAL_PASSWORD\|admin123\|stock_qty = ?" --include=*.py --include=*.yml --include=Dockerfile . | grep -v venv`
Expected: 无匹配（除了测试文件中的 `admin123` 断言）。

- [ ] **Step 5: 提交**

```bash
git add -A
git commit -m "feat: audit material update/approval operations; phase 0 verification"
```

---

## 阶段 0 完成定义

- `stock_lot` / `stock_move` 生效；`inventory_log` 不再写入；`part.stock_qty` 只随主仓批次变动。
- PO 新建（手工/Excel）强制匹配主档；审批/取消限 admin/approver；待审批不能收货；收货生成可用批次，支持多次部分收货、拒绝超收且事务原子。
- 所有 POST 表单带 CSRF；`SECRET_KEY` 持久化；初始管理员随机密码只在首次启动打印；Docker 用 gunicorn；compose 不再含明文密码。
- pytest 覆盖库存原语/迁移、PO 模型/收货、路由/权限/导入、CSRF/密钥/初始管理员、审计；全量测试通过。
- 后续阶段（1 产品与多层 BOM、2 订单与需求、3 采购联动、4 委外、5 发货与对账、6 追溯与报表）各自据此另写实施计划。
