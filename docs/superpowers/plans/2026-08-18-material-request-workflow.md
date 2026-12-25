# 物料申请流程 + 用户角色体系 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 删除 MEC/Thor/TestUpload 项目数据，引入用户/角色体系，物料新增/变更/作废/恢复全部走管理员审批的申请流程，支持 Excel 批量导入新增申请。

**Architecture:** 在现有 Flask + SQLite 应用上增量改造。新增 `users` 与 `material_request` 两张表；认证从单一密码改为用户名密码 + 真实 session 校验；物料写操作从直接路由改为「发起申请 → 管理员审批 → 自动写库」两级流程；合并库类操作（脚本 + BOM 覆盖导入 + PLM 导入）加 `admin_required` 守卫。

**Tech Stack:** Flask 3.1.1, SQLite, openpyxl 3.1.5, Werkzeug（密码哈希）

**Spec:** `docs/superpowers/specs/2026-08-18-material-request-workflow-design.md`

## Global Constraints

- 项目无 git 仓库、无 pytest：**不做 commit 步骤**；验证方式 = Flask `test_client` 测试脚本 + curl 实际运行（`MATERIAL_PASSWORD=debug python3 app.py`，127.0.0.1:5000）。
- 禁止 `@ts-ignore`/`any` 类绕过（Python 侧同理：禁止空 except、禁止掩盖错误）。
- 禁止删除废弃路由代码时破坏现有功能：`/material/<id>/update`、`/material/new`、`/material/<id>/toggle_active` 路由保留但内部重定向到申请流程（防旧链接越权写）。
- 所有密码用 `werkzeug.security.generate_password_hash` 存储，禁止明文。
- 数据库修改前必须备份：`cp data/materials.db data/backup_before_<change>_<ts>.db`。
- 中文 UI 文案；模板继承 base.html；Bootstrap 5.3.3。
- 数据删除脚本只删 project id IN (1,2,3)，`plm_part` 主档不删。

---

### Task 1: 删除 MEC/Thor/TestUpload 项目数据

**Files:**
- Create: `/home/jayden/my-project/material-manager/delete_projects.py`

**Interfaces:**
- Consumes: 现有 models.py 表结构（project/material/purchase_order/bom_version/bom_change，FK CASCADE 生效：material_document、inventory_log、bom_version、bom_change、purchase_order_item 均 ON DELETE CASCADE）
- Produces: 可重复执行的删除脚本，输出各表删除计数

- [ ] **Step 1: 写备份 + 删除脚本**

```python
"""删除 MEC(id=1)/Thor(id=2)/TestUpload(id=3) 项目全部数据。主档 plm_part 保留。"""
import sqlite3, shutil, os, sys

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, 'data', 'materials.db')
TS = __import__('datetime').datetime.now().strftime('%Y%m%d_%H%M%S')

def main(project_ids=(1, 2, 3)):
    backup = os.path.join(BASE, 'data', f'backup_before_delete_projects_{TS}.db')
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

    # 显式删有 project_id 的表（即使有 CASCADE 也显式删，保证可移植）
    for t in ['purchase_order_item', 'purchase_order', 'bom_change', 'bom_version', 'material']:
        cur.execute(f'SELECT COUNT(*) FROM {t} WHERE project_id IN ({placeholders})', project_ids)
        n = cur.fetchone()[0]
        if n:
            cur.execute(f'DELETE FROM {t} WHERE project_id IN ({placeholders})', project_ids)
        counts[t] = n

    cur.execute(f'DELETE FROM project WHERE id IN ({placeholders})', project_ids)
    counts['project'] = cur.rowcount
    conn.commit()
    conn.close()

    remaining = sqlite3.connect(DB).execute('SELECT id, name FROM project').fetchall()
    print('删除计数:', counts)
    print('剩余项目:', remaining)

if __name__ == '__main__':
    main()
```

- [ ] **Step 2: 运行脚本并验证**

```bash
cd /home/jayden/my-project/material-manager && python3 delete_projects.py
```

Expected: 备份文件生成；输出删除计数（material≈482、purchase_order=4、bom_version=11、bom_change=5、project=3）；剩余项目只剩 `[(4, 'AICM')]`。

- [ ] **Step 3: 验证主档完好 + 服务正常**

```bash
cd /home/jayden/my-project/material-manager && python3 -c "import sqlite3; print('plm_part:', sqlite3.connect('data/materials.db').execute('SELECT COUNT(*) FROM plm_part').fetchone()[0])"
```

Expected: plm_part 计数仍为 2206（不变）。重启 flask 会话后 `curl -s http://127.0.0.1:5000/dashboard -o /dev/null -w "%{http_code}"` 返回 200。

---

### Task 2: users 表 + 物料申请表 + 预置管理员

**Files:**
- Modify: `/home/jayden/my-project/material-manager/models.py`（init_db 加两张表 + 用户/申请 CRUD + 预置 admin）

**Interfaces:**
- Produces:
  - `create_user(username, password, role='user', email='') -> int`
  - `get_user_by_username(username) -> dict|None`
  - `get_user(user_id) -> dict|None`
  - `list_users() -> list[dict]`
  - `update_user_password(user_id, new_password)`
  - `set_user_active(user_id, is_active)`
  - `ensure_admin_seeded()`（无任何用户时创建 admin/admin123）
  - `create_material_request(request_type, material_id, project_id, reason, changes_json, requested_by) -> int`
  - `get_material_request(req_id) -> dict|None`
  - `list_material_requests(user_id=None, status=None, page=1, per_page=20) -> (list, total)`
  - `has_pending_request(material_id=None, project_id=None, part_number=None) -> bool`
  - `update_material_request_status(req_id, status, reviewed_by, review_comment='')`
  - `update_request_change_json(req_id, changes_json, reason)`（驳回后重新提交）
  - `apply_request(req_id) -> dict`（审批通过自动写库，返回 {status, material_id}）

- [ ] **Step 1: init_db 追加两张表**

在 `init_db()` 的 plm_part 创建之后（约 line 251 后）、commit 之前插入：

```python
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'user',
            is_active INTEGER DEFAULT 1,
            email TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS material_request (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_type TEXT NOT NULL,
            material_id INTEGER,
            project_id INTEGER,
            reason TEXT DEFAULT '',
            changes_json TEXT DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'pending',
            requested_by INTEGER NOT NULL,
            reviewed_by INTEGER,
            review_comment TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            reviewed_at TIMESTAMP,
            FOREIGN KEY (material_id) REFERENCES material(id),
            FOREIGN KEY (project_id) REFERENCES project(id),
            FOREIGN KEY (requested_by) REFERENCES users(id),
            FOREIGN KEY (reviewed_by) REFERENCES users(id)
        )
    ''')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_req_status ON material_request(status)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_req_material ON material_request(material_id)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_req_requested ON material_request(requested_by)')
```

新增 import（文件顶部）：`from werkzeug.security import generate_password_hash, check_password_hash`

- [ ] **Step 2: 用户 CRUD + 预置 admin**

在 models.py 文件末尾追加：

```python
# ---------- Users ----------
def ensure_admin_seeded():
    """首次启动无任何用户时创建预置管理员 admin/admin123"""
    conn = get_connection()
    count = conn.execute('SELECT COUNT(*) FROM users').fetchone()[0]
    if count == 0:
        conn.execute(
            'INSERT INTO users (username, password_hash, role, is_active) VALUES (?, ?, ?, 1)',
            ('admin', generate_password_hash('admin123'), 'admin')
        )
        conn.commit()
    conn.close()


def create_user(username, password, role='user', email=''):
    conn = get_connection()
    try:
        cur = conn.execute(
            'INSERT INTO users (username, password_hash, role, is_active, email) VALUES (?, ?, ?, 1, ?)',
            (username, generate_password_hash(password), role, email)
        )
        conn.commit()
        return cur.lastrowid
    except sqlite3.IntegrityError:
        return None
    finally:
        conn.close()


def get_user_by_username(username):
    conn = get_connection()
    row = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_user(user_id):
    conn = get_connection()
    row = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def list_users():
    conn = get_connection()
    rows = conn.execute('SELECT * FROM users ORDER BY id').fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_user_password(user_id, new_password):
    conn = get_connection()
    conn.execute('UPDATE users SET password_hash = ? WHERE id = ?',
                 (generate_password_hash(new_password), user_id))
    conn.commit()
    conn.close()


def set_user_active(user_id, is_active):
    conn = get_connection()
    conn.execute('UPDATE users SET is_active = ? WHERE id = ?', (1 if is_active else 0, user_id))
    conn.commit()
    conn.close()
```

- [ ] **Step 3: 物料申请 CRUD + 锁检查 + 审批应用**

在 models.py 文件末尾追加：

```python
# ---------- Material Requests ----------
def create_material_request(request_type, requested_by, material_id=None, project_id=None,
                            reason='', changes_json=None):
    conn = get_connection()
    cur = conn.execute(
        'INSERT INTO material_request (request_type, material_id, project_id, reason, changes_json, requested_by) '
        'VALUES (?, ?, ?, ?, ?, ?)',
        (request_type, material_id, project_id, reason,
         json.dumps(changes_json or {}, ensure_ascii=False), requested_by)
    )
    conn.commit()
    new_id = cur.lastrowid
    conn.close()
    return new_id


def get_material_request(req_id):
    conn = get_connection()
    row = conn.execute('''
        SELECT mr.*, u.username AS requested_by_name, rv.username AS reviewed_by_name,
               m.part_number AS material_name, m.internal_pn AS material_internal_pn,
               p.name AS project_name
        FROM material_request mr
        LEFT JOIN users u ON mr.requested_by = u.id
        LEFT JOIN users rv ON mr.reviewed_by = rv.id
        LEFT JOIN material m ON mr.material_id = m.id
        LEFT JOIN project p ON mr.project_id = p.id
        WHERE mr.id = ?
    ''', (req_id,)).fetchone()
    conn.close()
    if row:
        d = dict(row)
        try:
            d['changes_json'] = json.loads(d['changes_json']) if d['changes_json'] else {}
        except (ValueError, TypeError):
            d['changes_json'] = {}
        return d
    return None


def list_material_requests(user_id=None, status=None, page=1, per_page=20):
    where, args = [], []
    if user_id is not None:
        where.append('mr.requested_by = ?')
        args.append(user_id)
    if status:
        where.append('mr.status = ?')
        args.append(status)
    where_sql = ('WHERE ' + ' AND '.join(where)) if where else ''
    conn = get_connection()
    total = conn.execute(
        f'SELECT COUNT(*) FROM material_request mr {where_sql}', args
    ).fetchone()[0]
    rows = conn.execute(f'''
        SELECT mr.*, u.username AS requested_by_name, m.part_number AS material_name,
               p.name AS project_name
        FROM material_request mr
        LEFT JOIN users u ON mr.requested_by = u.id
        LEFT JOIN material m ON mr.material_id = m.id
        LEFT JOIN project p ON mr.project_id = p.id
        {where_sql}
        ORDER BY mr.id DESC LIMIT ? OFFSET ?
    ''', args + [per_page, (page - 1) * per_page]).fetchall()
    conn.close()
    return [dict(r) for r in rows], total


def has_pending_request(material_id=None, project_id=None, part_number=''):
    conn = get_connection()
    if material_id is not None:
        row = conn.execute(
            'SELECT 1 FROM material_request WHERE material_id = ? AND status = \'pending\' LIMIT 1',
            (material_id,)).fetchone()
    elif project_id is not None and part_number:
        # 新增申请防重：同项目 + 同名称（changes_json 含 part_number）的 pending new 申请
        like = f'%"{part_number}"%'
        row = conn.execute('''
            SELECT 1 FROM material_request
            WHERE project_id = ? AND status = 'pending' AND request_type = 'new'
              AND changes_json LIKE ? LIMIT 1
        ''', (project_id, like)).fetchone()
    else:
        row = None
    conn.close()
    return row is not None


def update_material_request_status(req_id, status, reviewed_by, review_comment=''):
    conn = get_connection()
    conn.execute(
        'UPDATE material_request SET status = ?, reviewed_by = ?, review_comment = ?, reviewed_at = CURRENT_TIMESTAMP '
        'WHERE id = ?',
        (status, reviewed_by, review_comment, req_id))
    conn.commit()
    conn.close()


def update_request_change_json(req_id, changes_json, reason=''):
    conn = get_connection()
    conn.execute(
        'UPDATE material_request SET changes_json = ?, reason = ? WHERE id = ?',
        (json.dumps(changes_json, ensure_ascii=False), reason, req_id))
    conn.commit()
    conn.close()


def apply_request(req_id):
    """审批通过后自动写库。返回 dict {status, material_id}"""
    req = get_material_request(req_id)
    if not req or req['status'] != 'pending':
        return {'status': 'invalid', 'material_id': None}
    rt = req['request_type']
    changes = req['changes_json']
    material_id = req['material_id']

    if rt == 'new':
        fields = {k: v for k, v in changes.items() if k != 'project_id'}
        new_id = create_material(req['project_id'], fields)
        conn = get_connection()
        conn.execute('UPDATE material_request SET material_id = ? WHERE id = ?', (new_id, req_id))
        conn.commit()
        conn.close()
        return {'status': 'applied', 'material_id': new_id}

    if rt == 'modify' and material_id:
        new_values = {k: v.get('new') if isinstance(v, dict) else v for k, v in changes.items()}
        update_material(material_id, new_values)
        return {'status': 'applied', 'material_id': material_id}

    if rt == 'obsolete' and material_id:
        set_material_active(material_id, 0)
        return {'status': 'applied', 'material_id': material_id}

    if rt == 'restore' and material_id:
        set_material_active(material_id, 1)
        return {'status': 'applied', 'material_id': material_id}

    return {'status': 'invalid', 'material_id': None}
```

- [ ] **Step 4: init_db 末尾调用 ensure_admin_seeded**

`init_db()` 最后一行（conn.close 前或后）加：`ensure_admin_seeded()`。同时 `app.py` 的 `create_app()` 中 `models.init_db()` 之后已可依赖此种子。

- [ ] **Step 5: 语法/导入验证**

```bash
cd /home/jayden/my-project/material-manager && python3 -c "import models; models.init_db(); print(models.list_users()); print(models.get_user_by_username('admin')['role'])"
```

Expected: 输出 `[{'id': 1, 'username': 'admin', ...}]` 且 role='admin'。

---

### Task 3: 认证改造（用户名密码 + login_required/admin_required）

**Files:**
- Modify: `/home/jayden/my-project/material-manager/routes/auth.py`
- Modify: `/home/jayden/my-project/material-manager/templates/login.html`
- Modify: `/home/jayden/my-project/material-manager/app.py`

**Interfaces:**
- Produces: `login_required(f)`（真实校验，未登录跳 /login）；`admin_required(f)`（非 admin 返回 403 页面）

- [ ] **Step 1: 重写 auth.py**

```python
from flask import Blueprint, render_template, request, redirect, url_for, session, flash, abort
from functools import wraps
import models
from werkzeug.security import check_password_hash

auth_bp = Blueprint('auth', __name__)


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get('user_id'):
            return redirect(url_for('auth.login', next=request.path))
        user = models.get_user(session['user_id'])
        if not user or not user['is_active']:
            session.clear()
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return decorated_function


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user = models.get_user(session.get('user_id')) if session.get('user_id') else None
        if not user or not user['is_active']:
            return redirect(url_for('auth.login'))
        if user['role'] != 'admin':
            abort(403)
        return f(*args, **kwargs)
    return decorated_function


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if session.get('user_id'):
        return redirect(url_for('dashboard.index'))

    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        user = models.get_user_by_username(username)
        if user and user['is_active'] and check_password_hash(user['password_hash'], password):
            session['user_id'] = user['id']
            session['username'] = user['username']
            session['role'] = user['role']
            session.permanent = True
            flash('登录成功', 'success')
            next_page = request.args.get('next')
            if next_page and next_page.startswith('/'):
                return redirect(next_page)
            return redirect(url_for('dashboard.index'))
        flash('用户名或密码错误', 'error')

    return render_template('login.html')


@auth_bp.route('/logout')
def logout():
    session.clear()
    flash('已退出登录', 'info')
    return redirect(url_for('auth.login'))
```

- [ ] **Step 2: 改造 login.html**

读取现有 login.html 后替换表单部分为：

```html
<form method="POST">
    <div class="mb-3">
        <label class="form-label">用户名</label>
        <input type="text" class="form-control" name="username" required autofocus>
    </div>
    <div class="mb-3">
        <label class="form-label">密码</label>
        <input type="password" class="form-control" name="password" required>
    </div>
    <button type="submit" class="btn btn-primary w-100">登录</button>
</form>
```

- [ ] **Step 3: app.py 注册 403 错误页 + 上下文注入当前用户**

app.py 的 create_app() 中（`@app.context_processor` 函数内）追加：

```python
    @app.errorhandler(403)
    def forbidden(e):
        return render_template('403.html'), 403
```

并在 context_processor 中注入：

```python
        current_user = None
        try:
            from models import get_user
            current_user = get_user(session.get('user_id')) if session.get('user_id') else None
        except Exception:
            current_user = None
        return dict(projects=projects, current_user=current_user)
```

注意：app.py 顶部需 `from flask import render_template, session`（当前只有 `Flask, redirect, url_for`）。

- [ ] **Step 4: 新建 403.html**

**Files:**
- Create: `/home/jayden/my-project/material-manager/templates/403.html`

```html
{% extends "base.html" %}
{% block title %}无权限 - 物料管理系统{% endblock %}
{% block content %}
<div class="text-center py-5">
    <i class="bi bi-shield-lock display-3 text-danger"></i>
    <h4 class="mt-3">无权限访问</h4>
    <p class="text-muted">当前账号没有执行此操作的权限。</p>
    <a href="{{ url_for('dashboard.index') }}" class="btn btn-primary">返回首页</a>
</div>
{% endblock %}
```

- [ ] **Step 5: base.html 导航改造**

base.html 导航右侧（退出按钮前）追加用户信息 + 申请/管理入口：

```html
                <ul class="navbar-nav me-2">
                    <li class="nav-item">
                        <a class="nav-link" href="{{ url_for('requests.list_requests') }}">
                            <i class="bi bi-clipboard-check"></i> 我的申请
                        </a>
                    </li>
                    {% if current_user and current_user.role == 'admin' %}
                    <li class="nav-item">
                        <a class="nav-link" href="{{ url_for('requests.list_requests', all=1) }}">
                            <i class="bi bi-inboxes"></i> 全部申请
                        </a>
                    </li>
                    <li class="nav-item">
                        <a class="nav-link" href="{{ url_for('users.user_list') }}">
                            <i class="bi bi-people"></i> 用户管理
                        </a>
                    </li>
                    {% endif %}
                    {% if current_user %}
                    <li class="nav-item">
                        <span class="nav-link text-light">
                            <i class="bi bi-person-circle"></i> {{ current_user.username }}
                            ({{ '管理员' if current_user.role == 'admin' else '普通用户' }})
                        </span>
                    </li>
                    {% endif %}
                </ul>
```

（注意 requests 蓝本 url_for 前缀需与 Task 5 注册名一致；若蓝本名为 `requests`。）

- [ ] **Step 6: 验证认证**

```bash
cd /home/jayden/my-project/material-manager && tmux kill-session -t flask 2>/dev/null; sleep 1; tmux new-session -d -s flask -c /home/jayden/my-project/material-manager 'MATERIAL_PASSWORD=debug python3 app.py'; sleep 3
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:5000/materials
```

Expected: 未登录访问 `/materials` 返回 **302**（重定向 /login）。登录后 200。验证脚本见 Task 8 步骤（用 test_client 保持 session）。

---

### Task 4: 用户管理路由（仅管理员）

**Files:**
- Create: `/home/jayden/my-project/material-manager/routes/users.py`
- Create: `/home/jayden/my-project/material-manager/templates/user_manage.html`
- Modify: `/home/jayden/my-project/material-manager/app.py`（注册 users_bp）

**Interfaces:**
- Consumes: `models.create_user / list_users / get_user / update_user_password / set_user_active`
- Produces: `users_bp` 路由集

- [ ] **Step 1: routes/users.py**

```python
from flask import Blueprint, render_template, request, redirect, url_for, flash
from routes.auth import login_required, admin_required
import models

users_bp = Blueprint('users', __name__)


@users_bp.route('/users')
@login_required
@admin_required
def user_list():
    users = models.list_users()
    return render_template('user_manage.html', users=users)


@users_bp.route('/users/create', methods=['GET', 'POST'])
@login_required
@admin_required
def user_create():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        role = request.form.get('role', 'user')
        email = request.form.get('email', '').strip()
        if not username or not password:
            flash('用户名和密码不能为空', 'error')
        elif role not in ('admin', 'user'):
            flash('无效角色', 'error')
        else:
            new_id = models.create_user(username, password, role, email)
            if new_id:
                flash(f'用户 {username} 创建成功', 'success')
                return redirect(url_for('users.user_list'))
            flash('用户名已存在', 'error')
    return render_template('user_manage.html', users=models.list_users(), create_form=True)


@users_bp.route('/users/<int:user_id>/reset-password', methods=['POST'])
@login_required
@admin_required
def user_reset_password(user_id):
    new_password = request.form.get('new_password', '')
    if len(new_password) < 6:
        flash('密码至少 6 位', 'error')
    else:
        models.update_user_password(user_id, new_password)
        flash('密码已重置', 'success')
    return redirect(url_for('users.user_list'))


@users_bp.route('/users/<int:user_id>/toggle-active', methods=['POST'])
@login_required
@admin_required
def user_toggle_active(user_id):
    user = models.get_user(user_id)
    if user and user['id'] == 1:
        flash('不能停用预置管理员', 'error')
    else:
        models.set_user_active(user_id, 0 if user['is_active'] else 1)
        flash('用户状态已更新', 'success')
    return redirect(url_for('users.user_list'))
```

- [ ] **Step 2: user_manage.html**

```html
{% extends "base.html" %}
{% block title %}用户管理 - 物料管理系统{% endblock %}
{% block content %}
<div class="d-flex justify-content-between align-items-center mb-4">
    <h4><i class="bi bi-people"></i> 用户管理</h4>
    <button class="btn btn-success btn-sm" data-bs-toggle="modal" data-bs-target="#createUserModal">
        <i class="bi bi-plus-lg"></i> 创建用户
    </button>
</div>

<div class="card">
    <div class="table-responsive">
        <table class="table table-hover mb-0">
            <thead>
                <tr><th>ID</th><th>用户名</th><th>角色</th><th>邮箱</th><th>状态</th><th>创建时间</th><th>操作</th></tr>
            </thead>
            <tbody>
                {% for u in users %}
                <tr class="{{ 'table-secondary' if not u.is_active }}">
                    <td>{{ u.id }}</td>
                    <td>{{ u.username }}</td>
                    <td><span class="badge {{ 'bg-primary' if u.role == 'admin' else 'bg-secondary' }}">{{ '管理员' if u.role == 'admin' else '普通用户' }}</span></td>
                    <td>{{ u.email or '-' }}</td>
                    <td>{{ '启用' if u.is_active else '停用' }}</td>
                    <td>{{ u.created_at[:16] if u.created_at else '-' }}</td>
                    <td>
                        <div class="d-flex gap-1">
                            {% if u.id != 1 %}
                            <form method="POST" action="{{ url_for('users.user_toggle_active', user_id=u.id) }}">
                                <button class="btn btn-sm btn-outline-{{ 'success' if not u.is_active else 'warning' }}">
                                    {{ '启用' if not u.is_active else '停用' }}
                                </button>
                            </form>
                            {% endif %}
                            <button class="btn btn-sm btn-outline-secondary" data-bs-toggle="modal"
                                    data-bs-target="#resetPw{{ u.id }}">重置密码</button>
                        </div>
                        <div class="modal fade" id="resetPw{{ u.id }}" tabindex="-1">
                            <div class="modal-dialog modal-sm">
                                <div class="modal-content">
                                    <form method="POST" action="{{ url_for('users.user_reset_password', user_id=u.id) }}">
                                        <div class="modal-header"><h6 class="modal-title">重置密码 - {{ u.username }}</h6>
                                            <button type="button" class="btn-close" data-bs-dismiss="modal"></button></div>
                                        <div class="modal-body">
                                            <input type="password" class="form-control" name="new_password" placeholder="新密码(至少6位)" required>
                                        </div>
                                        <div class="modal-footer">
                                            <button type="button" class="btn btn-sm btn-outline-secondary" data-bs-dismiss="modal">取消</button>
                                            <button type="submit" class="btn btn-sm btn-primary">确认重置</button>
                                        </div>
                                    </form>
                                </div>
                            </div>
                        </div>
                    </td>
                </tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
</div>

<!-- Create Modal -->
<div class="modal fade" id="createUserModal" tabindex="-1">
    <div class="modal-dialog">
        <div class="modal-content">
            <form method="POST" action="{{ url_for('users.user_create') }}">
                <div class="modal-header"><h6 class="modal-title">创建用户</h6>
                    <button type="button" class="btn-close" data-bs-dismiss="modal"></button></div>
                <div class="modal-body">
                    <div class="mb-3">
                        <label class="form-label">用户名 <span class="text-danger">*</span></label>
                        <input type="text" class="form-control" name="username" required>
                    </div>
                    <div class="mb-3">
                        <label class="form-label">密码 <span class="text-danger">*</span></label>
                        <input type="password" class="form-control" name="password" required minlength="6">
                    </div>
                    <div class="mb-3">
                        <label class="form-label">角色</label>
                        <select class="form-select" name="role">
                            <option value="user">普通用户</option>
                            <option value="admin">管理员</option>
                        </select>
                    </div>
                    <div class="mb-3">
                        <label class="form-label">邮箱</label>
                        <input type="email" class="form-control" name="email" placeholder="选填">
                    </div>
                </div>
                <div class="modal-footer">
                    <button type="button" class="btn btn-sm btn-outline-secondary" data-bs-dismiss="modal">取消</button>
                    <button type="submit" class="btn btn-sm btn-primary">创建</button>
                </div>
            </form>
        </div>
    </div>
</div>
{% endblock %}
```

- [ ] **Step 3: app.py 注册蓝本**

```python
    from routes.users import users_bp
    app.register_blueprint(users_bp)
```

- [ ] **Step 4: 验证**

```bash
cd /home/jayden/my-project/material-manager && python3 -c "
import os; os.environ['MATERIAL_PASSWORD']='debug'
from app import create_app
app = create_app()
c = app.test_client()
# 未登录跳转
r = c.get('/users'); assert r.status_code == 302, r.status_code
# 登录 admin
r = c.post('/login', data={'username':'admin','password':'admin123'}, follow_redirects=True)
assert r.status_code == 200
r = c.get('/users'); print('admin /users:', r.status_code); assert b'用户管理' in r.data
# 创建用户
c.post('/users/create', data={'username':'tom','password':'tom123','role':'user'})
from models import get_user_by_username
assert get_user_by_username('tom') is not None
print('user create: OK')
"
```

Expected: 全部断言通过，输出 `admin /users: 200` 和 `user create: OK`。

---

### Task 5: 申请路由（发起/列表/详情/驳回重新提交）

**Files:**
- Create: `/home/jayden/my-project/material-manager/routes/requests.py`
- Create: `/home/jayden/my-project/material-manager/templates/request_list.html`
- Create: `/home/jayden/my-project/material-manager/templates/request_form.html`
- Create: `/home/jayden/my-project/material-manager/templates/request_detail.html`
- Modify: `/home/jayden/my-project/material-manager/app.py`

**Interfaces:**
- Consumes: `models.create_material_request / get_material_request / list_material_requests / has_pending_request / update_request_change_json`；`routes.auth login_required/admin_required`
- Produces: `requests_bp`（name='requests'）

- [ ] **Step 1: routes/requests.py（发起 + 列表 + 详情）**

```python
import json
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, abort
from routes.auth import login_required, admin_required
import models

requests_bp = Blueprint('requests', __name__)

REQUEST_TYPES = {'new': '新增', 'modify': '变更', 'obsolete': '作废', 'restore': '恢复'}
EDITABLE_FIELDS = {
    'part_number': '名称', 'description': '描述', 'supplier': '供应商',
    'category': '分类', 'internal_pn': '内部料号', 'supplier_pn': '供应商料号',
    'unit': '单位', 'reference': '位号', 'quantity': '用量',
    'symbol_name': '符号名', 'footprint': '封装名', 'symbol_lib': '符号库',
    'footprint_lib': '封装库', 'part': '简称',
    'procurement_status': '采购状态', 'stock_qty': '库存数量', 'unit_price': '单价',
    'total_price': '总价', 'lead_time_days': '交期(天)', 'moq': 'MOQ',
    'lifecycle_status': '生命周期', 'alternative_parts': '替代料', 'notes': '备注',
    'datasheet_link': 'Datasheet链接',
}


def _changes_to_rows(changes):
    """changes_json -> [(字段, 旧值, 新值)]，modify 类型用"""
    rows = []
    for k, v in changes.items():
        if isinstance(v, dict):
            rows.append((EDITABLE_FIELDS.get(k, k), v.get('old', ''), v.get('new', '')))
        else:
            rows.append((EDITABLE_FIELDS.get(k, k), '', v))
    return rows


@requests_bp.route('/requests')
@login_required
def list_requests():
    page = request.args.get('page', 1, type=int)
    status = request.args.get('status', '')
    show_all = request.args.get('all') == '1'
    user = models.get_user(session['user_id'])
    is_admin = user and user['role'] == 'admin'
    user_id = None if (is_admin and show_all) else session['user_id']
    requests_list, total = models.list_material_requests(
        user_id=user_id, status=status or None, page=page, per_page=20)
    total_pages = (total + 20 - 1) // 20
    return render_template(
        'request_list.html',
        requests_list=requests_list, page=page, total_pages=total_pages,
        total=total, current_status=status, show_all=bool(show_all),
        is_admin=is_admin, request_types=REQUEST_TYPES,
    )


@requests_bp.route('/requests/new', methods=['GET', 'POST'])
@login_required
def new_request():
    req_type = request.args.get('type', 'modify')
    if req_type not in REQUEST_TYPES:
        req_type = 'modify'
    material_id = request.args.get('material_id', type=int)
    project_id = request.args.get('project_id', type=int)

    material = models.get_material(material_id) if material_id else None
    if req_type in ('modify', 'obsolete', 'restore') and not material:
        flash('物料不存在', 'error')
        return redirect(url_for('materials.list_materials'))
    if req_type == 'new' and not project_id:
        project_id = (models.get_projects() or [None])[0] and models.get_projects()[0]['id']

    if request.method == 'POST':
        reason = request.form.get('reason', '').strip()
        if req_type == 'new':
            changes = {
                'project_id': request.form.get('project_id', type=int),
                'part_number': request.form.get('part_number', '').strip(),
                'description': request.form.get('description', ''),
                'supplier': request.form.get('supplier', ''),
                'category': request.form.get('category', ''),
                'internal_pn': request.form.get('internal_pn', ''),
                'supplier_pn': request.form.get('supplier_pn', ''),
                'unit': request.form.get('unit', 'PCS'),
                'quantity': request.form.get('quantity', 0, type=int),
                'reference': request.form.get('reference', ''),
                'symbol_name': request.form.get('symbol_name', ''),
                'footprint': request.form.get('footprint', ''),
                'symbol_lib': request.form.get('symbol_lib', ''),
                'footprint_lib': request.form.get('footprint_lib', ''),
                'part': request.form.get('part', ''),
            }
            changes = {k: v for k, v in changes.items() if v not in (None, '')}
            if not changes.get('part_number'):
                flash('名称不能为空', 'error')
                return redirect(url_for('requests.new_request', type='new'))
            pid = changes['project_id']
            if models.has_pending_request(project_id=pid, part_number=changes['part_number']):
                flash('该项目下同名物料已有待审批的申请', 'error')
                return redirect(url_for('requests.new_request', type='new'))
            new_id = models.create_material_request(
                'new', session['user_id'], project_id=pid, reason=reason, changes_json=changes)
            flash('新增申请已提交', 'success')
            return redirect(url_for('requests.request_detail', req_id=new_id))

        if req_type in ('obsolete', 'restore'):
            if models.has_pending_request(material_id=material_id):
                flash('该物料已有待审批的申请', 'error')
                return redirect(url_for('requests.new_request', type=req_type, material_id=material_id))
            new_id = models.create_material_request(
                req_type, session['user_id'], material_id=material_id,
                project_id=material['project_id'], reason=reason, changes_json={})
            flash('申请已提交', 'success')
            return redirect(url_for('requests.request_detail', req_id=new_id))

        if req_type == 'modify':
            if models.has_pending_request(material_id=material_id):
                flash('该物料已有待审批的申请', 'error')
                return redirect(url_for('requests.new_request', type='modify', material_id=material_id))
            changes = {}
            for key in EDITABLE_FIELDS:
                val = request.form.get(key)
                if val is not None and str(val).strip():
                    old = material.get(key, '')
                    # 数值字段类型化
                    if key in ('quantity', 'stock_qty', 'lead_time_days', 'moq'):
                        try:
                            new_val = int(val)
                        except ValueError:
                            continue
                    elif key in ('unit_price', 'total_price'):
                        try:
                            new_val = float(val)
                        except ValueError:
                            continue
                    else:
                        new_val = str(val).strip()
                    if str(old) != str(new_val):
                        changes[key] = {'old': old, 'new': new_val}
            if not changes:
                flash('没有需要变更的字段', 'warning')
                return redirect(url_for('requests.new_request', type='modify', material_id=material_id))
            new_id = models.create_material_request(
                'modify', session['user_id'], material_id=material_id,
                project_id=material['project_id'], reason=reason, changes_json=changes)
            flash('变更申请已提交', 'success')
            return redirect(url_for('requests.request_detail', req_id=new_id))

    projects = models.get_projects()
    return render_template(
        'request_form.html',
        req_type=req_type, material=material, projects=projects,
        request_types=REQUEST_TYPES, editable_fields=EDITABLE_FIELDS,
        lifecycle_list=models.LIFECYCLE_STATUS,
    )


@requests_bp.route('/requests/<int:req_id>')
@login_required
def request_detail(req_id):
    req = models.get_material_request(req_id)
    if not req:
        flash('申请不存在', 'error')
        return redirect(url_for('requests.list_requests'))
    user = models.get_user(session['user_id'])
    is_admin = user and user['role'] == 'admin'
    is_owner = req['requested_by'] == session['user_id']
    if not (is_admin or is_owner):
        abort(403)
    changes_rows = _changes_to_rows(req['changes_json']) if req['request_type'] == 'modify' else []
    return render_template(
        'request_detail.html', req=req, changes_rows=changes_rows,
        request_types=REQUEST_TYPES, is_admin=is_admin, is_owner=is_owner,
    )


@requests_bp.route('/requests/<int:req_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_request(req_id):
    req = models.get_material_request(req_id)
    if not req or req['status'] != 'rejected':
        flash('仅驳回的申请可重新编辑', 'error')
        return redirect(url_for('requests.list_requests'))
    if req['requested_by'] != session['user_id']:
        abort(403)
    if request.method == 'POST':
        reason = request.form.get('reason', '').strip()
        if req['request_type'] == 'modify':
            changes = json.loads(request.form.get('changes_json', '{}') or '{}')
        else:
            changes = req['changes_json']
        models.update_request_change_json(req_id, changes, reason)
        models.update_material_request_status(req_id, 'pending', None, '')
        flash('申请已重新提交', 'success')
        return redirect(url_for('requests.request_detail', req_id=req_id))
    return render_template(
        'request_edit.html', req=req, request_types=REQUEST_TYPES,
    )
```

- [ ] **Step 2: 审批路由（同文件追加）**

```python
@requests_bp.route('/requests/<int:req_id>/approve', methods=['POST'])
@login_required
@admin_required
def approve_request(req_id):
    req = models.get_material_request(req_id)
    if not req or req['status'] != 'pending':
        flash('该申请不在待审批状态', 'error')
        return redirect(url_for('requests.list_requests'))
    result = models.apply_request(req_id)
    models.update_material_request_status(req_id, 'approved', session['user_id'], '')
    flash('申请已通过并生效', 'success')
    if result['material_id']:
        return redirect(url_for('materials.material_detail', material_id=result['material_id']))
    return redirect(url_for('requests.request_detail', req_id=req_id))


@requests_bp.route('/requests/<int:req_id>/reject', methods=['POST'])
@login_required
@admin_required
def reject_request(req_id):
    req = models.get_material_request(req_id)
    if not req or req['status'] != 'pending':
        flash('该申请不在待审批状态', 'error')
        return redirect(url_for('requests.list_requests'))
    comment = request.form.get('review_comment', '').strip()
    models.update_material_request_status(req_id, 'rejected', session['user_id'], comment)
    flash('申请已驳回', 'warning')
    return redirect(url_for('requests.request_detail', req_id=req_id))
```

- [ ] **Step 3: request_list.html**

```html
{% extends "base.html" %}
{% block title %}物料申请 - 物料管理系统{% endblock %}
{% block content %}
<div class="d-flex justify-content-between align-items-center mb-4">
    <h4><i class="bi bi-clipboard-check"></i> {{ '全部申请' if show_all else '我的申请' }}</h4>
    <div>
        <a href="{{ url_for('requests.new_request', type='new') }}" class="btn btn-success btn-sm">
            <i class="bi bi-plus-lg"></i> 新增物料申请
        </a>
        <a href="{{ url_for('requests.new_request', type='modify') }}" class="btn btn-outline-primary btn-sm">
            <i class="bi bi-pencil"></i> {{ '变更物料申请' if false else '发起变更申请' }}
        </a>
    </div>
</div>

<form class="row g-2 align-items-center mb-3" method="GET">
    <div class="col-auto">
        <select class="form-select form-select-sm" name="status">
            <option value="">全部状态</option>
            <option value="pending" {{ 'selected' if current_status == 'pending' }}>待审批</option>
            <option value="approved" {{ 'selected' if current_status == 'approved' }}>已通过</option>
            <option value="rejected" {{ 'selected' if current_status == 'rejected' }}>已驳回</option>
        </select>
    </div>
    {% if is_admin %}
    <div class="col-auto">
        <div class="form-check">
            <input class="form-check-input" type="checkbox" name="all" value="1" id="allReq" {{ 'checked' if show_all }}>
            <label class="form-check-label" for="allReq">查看全部</label>
        </div>
    </div>
    {% endif %}
    <div class="col-auto"><button class="btn btn-sm btn-primary">筛选</button></div>
    <a href="{{ url_for('requests.list_requests') }}" class="btn btn-sm btn-outline-secondary">重置</a>
</form>

<div class="card">
    <div class="table-responsive">
        <table class="table table-hover mb-0">
            <thead>
                <tr>
                    <th>ID</th><th>类型</th><th>物料</th><th>项目</th><th>申请人</th>
                    <th>状态</th><th>申请时间</th><th>操作</th>
                </tr>
            </thead>
            <tbody>
                {% for r in requests_list %}
                <tr>
                    <td>#{{ r.id }}</td>
                    <td><span class="badge bg-info text-dark">{{ request_types.get(r.request_type, r.request_type) }}</span></td>
                    <td>{{ r.material_name or '-' }}</td>
                    <td>{{ r.project_name or '-' }}</td>
                    <td>{{ r.requested_by_name }}</td>
                    <td>
                        <span class="badge bg-{{ 'warning text-dark' if r.status == 'pending' else 'success' if r.status == 'approved' else 'danger' }}">
                            {{ '待审批' if r.status == 'pending' else '已通过' if r.status == 'approved' else '已驳回' }}
                        </span>
                    </td>
                    <td>{{ (r.created_at or '')[:16] }}</td>
                    <td><a href="{{ url_for('requests.request_detail', req_id=r.id) }}" class="btn btn-sm btn-outline-primary">详情</a></td>
                </tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
</div>

{% if total_pages > 1 %}
<nav class="mt-3">
    <ul class="pagination justify-content-center">
        {% for p in range(1, total_pages + 1) %}
        <li class="page-item {{ 'active' if p == page }}">
            <a class="page-link" href="?page={{ p }}{{ '&status=' + current_status if current_status }}{{ '&all=1' if show_all }}">{{ p }}</a>
        </li>
        {% endfor %}
    </ul>
</nav>
{% endif %}
{% endblock %}
```

- [ ] **Step 4: request_form.html（核心：modify 动态全字段 + new 表单 + obsolete/restore 确认）**

```html
{% extends "base.html" %}
{% block title %}{{ request_types[req_type] }}物料申请 - 物料管理系统{% endblock %}
{% block content %}
<div class="d-flex justify-content-between align-items-center mb-4">
    <h4><i class="bi bi-pencil-square"></i> {{ request_types[req_type] }}物料申请</h4>
    <a href="{{ url_for('requests.list_requests') }}" class="btn btn-outline-secondary"><i class="bi bi-arrow-left"></i> 返回</a>
</div>

<div class="row justify-content-center">
    <div class="col-md-9">
        <div class="card">
            <div class="card-header">
                申请内容
                {% if material %}
                <span class="badge bg-primary ms-2">{{ material.part_number }}</span>
                <code class="ms-1">{{ material.internal_pn or material.item_no }}</code>
                {% endif %}
            </div>
            <div class="card-body">
                {% if req_type == 'new' %}
                <form method="POST">
                    <input type="hidden" name="project_id" value="{{ projects[0].id if projects }}">
                    <div class="row mb-3">
                        <div class="col-6">
                            <label class="form-label">项目 <span class="text-danger">*</span></label>
                            <select class="form-select" name="project_id" required>
                                {% for p in projects %}<option value="{{ p.id }}">{{ p.name }}</option>{% endfor %}
                            </select>
                        </div>
                        <div class="col-6">
                            <label class="form-label">名称 <span class="text-danger">*</span></label>
                            <input type="text" class="form-control" name="part_number" required placeholder="如: RES-10K-0402">
                        </div>
                    </div>
                    <div class="row mb-3">
                        <div class="col-6">
                            <label class="form-label">分类</label>
                            <select class="form-select" name="category" id="catSel">
                                <option value="">未选择</option>
                                {% for c in ['Resistor','Capacitor','BJT&MOS','SMT connector','Diode','Processor','Memory','Logic','Power','Interface','Module','Analog','Switch','Bead','Inductor','Misc（包含 PCB、SMD 泡棉）','PCBA（不带软件）'] %}
                                <option value="{{ c }}">{{ c }}</option>
                                {% endfor %}
                            </select>
                        </div>
                        <div class="col-6">
                            <label class="form-label">内部料号</label>
                            <input type="text" class="form-control" name="internal_pn" placeholder="选择分类自动生成" readonly>
                        </div>
                    </div>
                    <div class="row mb-3">
                        <div class="col-4"><label class="form-label">描述</label><input type="text" class="form-control" name="description"></div>
                        <div class="col-4"><label class="form-label">供应商</label><input type="text" class="form-control" name="supplier"></div>
                        <div class="col-4"><label class="form-label">供应商料号</label><input type="text" class="form-control" name="supplier_pn"></div>
                    </div>
                    <div class="row mb-3">
                        <div class="col-4"><label class="form-label">用量</label><input type="number" class="form-control" name="quantity" value="1" min="0"></div>
                        <div class="col-4"><label class="form-label">单位</label><input type="text" class="form-control" name="unit" value="PCS"></div>
                        <div class="col-4"><label class="form-label">位号</label><input type="text" class="form-control" name="reference"></div>
                    </div>
                    <div class="row mb-3">
                        <div class="col-4"><label class="form-label">符号名</label><input type="text" class="form-control" name="symbol_name"></div>
                        <div class="col-4"><label class="form-label">封装名</label><input type="text" class="form-control" name="footprint"></div>
                        <div class="col-4"><label class="form-label">简称</label><input type="text" class="form-control" name="part"></div>
                    </div>
                    <div class="row mb-3">
                        <div class="col-6"><label class="form-label">符号库</label><input type="text" class="form-control" name="symbol_lib"></div>
                        <div class="col-6"><label class="form-label">封装库</label><input type="text" class="form-control" name="footprint_lib"></div>
                    </div>
                    <div class="mb-3">
                        <label class="form-label">申请理由</label>
                        <textarea class="form-control" name="reason" rows="2"></textarea>
                    </div>
                    <button type="submit" class="btn btn-primary w-100"><i class="bi bi-send"></i> 提交申请</button>
                </form>

                {% elif req_type == 'modify' %}
                <form method="POST">
                    <div class="mb-3">
                        <label class="form-label">申请理由</label>
                        <textarea class="form-control" name="reason" rows="2"></textarea>
                    </div>
                    <div class="table-responsive">
                        <table class="table table-sm" id="modifyTable">
                            <thead><tr><th>字段</th><th>当前值</th><th>新值</th></tr></thead>
                            <tbody>
                                {% for key, label in editable_fields.items() %}
                                <tr>
                                    <td>{{ label }}</td>
                                    <td class="text-muted">{{ material.get(key) or '-' }}</td>
                                    <td>
                                        {% if key == 'lifecycle_status' %}
                                        <select class="form-select form-select-sm" name="{{ key }}">
                                            <option value="">不修改</option>
                                            {% for lc in lifecycle_list %}
                                            <option value="{{ lc }}">{{ lc }}</option>
                                            {% endfor %}
                                        </select>
                                        {% elif key in ['quantity','stock_qty','lead_time_days','moq'] %}
                                        <input type="number" class="form-control form-control-sm" name="{{ key }}" placeholder="不修改">
                                        {% elif key in ['unit_price','total_price'] %}
                                        <input type="number" step="0.0001" class="form-control form-control-sm" name="{{ key }}" placeholder="不修改">
                                        {% else %}
                                        <input type="text" class="form-control form-control-sm" name="{{ key }}" placeholder="不修改">
                                        {% endif %}
                                    </td>
                                </tr>
                                {% endfor %}
                            </tbody>
                        </table>
                    </div>
                    <button type="submit" class="btn btn-primary w-100"><i class="bi bi-send"></i> 提交申请</button>
                </form>

                {% else %}
                <form method="POST">
                    <div class="alert alert-warning">
                        {% if req_type == 'obsolete' %}
                        确认对物料 <strong>{{ material.part_number }}</strong> 发起<strong>作废申请</strong>？审批通过后将从物料清单隐藏。
                        {% else %}
                        确认对物料 <strong>{{ material.part_number }}</strong> 发起<strong>恢复申请</strong>？审批通过后将恢复显示。
                        {% endif %}
                    </div>
                    <div class="mb-3">
                        <label class="form-label">申请理由</label>
                        <textarea class="form-control" name="reason" rows="2"></textarea>
                    </div>
                    <button type="submit" class="btn btn-primary w-100"><i class="bi bi-send"></i> 提交申请</button>
                </form>
                {% endif %}
            </div>
        </div>
    </div>
</div>

{% if req_type == 'new' %}
<script>
document.addEventListener('DOMContentLoaded', () => {
    const sel = document.getElementById('catSel');
    const pn = document.querySelector('input[name="internal_pn"]');
    sel.addEventListener('change', () => {
        if (!sel.value) { pn.value = ''; pn.readOnly = false; return; }
        fetch(`{{ url_for("materials.generate_internal_pn") }}?category=${encodeURIComponent(sel.value)}`)
            .then(r => r.json())
            .then(d => { pn.value = d.internal_pn || ''; pn.readOnly = true; })
            .catch(() => { pn.value = ''; pn.readOnly = false; });
    });
});
</script>
{% endif %}
{% endblock %}
```

- [ ] **Step 5: request_detail.html**

```html
{% extends "base.html" %}
{% block title %}申请 #{{ req.id }} - 物料管理系统{% endblock %}
{% block content %}
<div class="d-flex justify-content-between align-items-center mb-4">
    <h4>申请详情 #{{ req.id }}</h4>
    <a href="{{ url_for('requests.list_requests') }}" class="btn btn-outline-secondary"><i class="bi bi-arrow-left"></i> 返回</a>
</div>

<div class="card mb-3">
    <div class="card-body">
        <table class="table table-sm mb-0">
            <tr><th style="width:120px">类型</th><td><span class="badge bg-info text-dark">{{ request_types.get(req.request_type, req.request_type) }}</span></td></tr>
            <tr><th>物料</th><td>{{ req.material_name or '-' }} {% if req.material_internal_pn %}<code>{{ req.material_internal_pn }}</code>{% endif %}</td></tr>
            <tr><th>项目</th><td>{{ req.project_name or '-' }}</td></tr>
            <tr><th>申请人</th><td>{{ req.requested_by_name }}</td></tr>
            <tr><th>申请理由</th><td>{{ req.reason or '-' }}</td></tr>
            <tr><th>状态</th><td>
                <span class="badge bg-{{ 'warning text-dark' if req.status == 'pending' else 'success' if req.status == 'approved' else 'danger' }}">
                    {{ '待审批' if req.status == 'pending' else '已通过' if req.status == 'approved' else '已驳回' }}
                </span>
            </td></tr>
            <tr><th>申请时间</th><td>{{ (req.created_at or '')[:16] }}</td></tr>
            {% if req.reviewed_by_name %}
            <tr><th>审批人</th><td>{{ req.reviewed_by_name }} @ {{ (req.reviewed_at or '')[:16] }}</td></tr>
            {% endif %}
            {% if req.review_comment %}
            <tr><th>审批意见</th><td>{{ req.review_comment }}</td></tr>
            {% endif %}
        </table>
    </div>
</div>

{% if req.request_type == 'modify' and changes_rows %}
<div class="card mb-3">
    <div class="card-header">变更内容</div>
    <div class="table-responsive">
        <table class="table table-sm mb-0">
            <thead><tr><th>字段</th><th>当前值</th><th>新值</th></tr></thead>
            <tbody>
                {% for field, old, new in changes_rows %}
                <tr><td>{{ field }}</td><td class="text-muted">{{ old or '-' }}</td><td>{{ new or '-' }}</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
</div>
{% endif %}

{% if req.request_type == 'new' %}
<div class="card mb-3">
    <div class="card-header">新增物料内容</div>
    <div class="card-body">
        <table class="table table-sm mb-0">
            {% for k, v in req.changes_json.items() %}
            <tr><th style="width:150px">{{ k }}</th><td>{{ v }}</td></tr>
            {% endfor %}
        </table>
    </div>
</div>
{% endif %}

{% if is_admin and req.status == 'pending' %}
<div class="card mb-3">
    <div class="card-header">审批</div>
    <div class="card-body">
        <form method="POST" action="{{ url_for('requests.approve_request', req_id=req.id) }}" class="d-inline">
            <button class="btn btn-success"><i class="bi bi-check-lg"></i> 通过并生效</button>
        </form>
        <form method="POST" action="{{ url_for('requests.reject_request', req_id=req.id) }}" class="d-inline ms-2" onsubmit="return confirm('确认驳回该申请?')">
            <div class="input-group input-group-sm d-inline-flex" style="max-width:420px">
                <input type="text" class="form-control" name="review_comment" placeholder="驳回意见(可选)">
                <button class="btn btn-danger"><i class="bi bi-x-lg"></i> 驳回</button>
            </div>
        </form>
    </div>
</div>
{% endif %}

{% if is_owner and req.status == 'rejected' %}
<div class="card mb-3">
    <div class="card-header">重新提交</div>
    <div class="card-body">
        <a href="{{ url_for('requests.edit_request', req_id=req.id) }}" class="btn btn-outline-primary">
            <i class="bi bi-arrow-repeat"></i> 修改并重新提交
        </a>
    </div>
</div>
{% endif %}
{% endblock %}
```

- [ ] **Step 6: request_edit.html（驳回后重新提交）**

```html
{% extends "base.html" %}
{% block title %}重新提交申请 #{{ req.id }} - 物料管理系统{% endblock %}
{% block content %}
<div class="d-flex justify-content-between align-items-center mb-4">
    <h4>重新提交申请 #{{ req.id }}</h4>
    <a href="{{ url_for('requests.request_detail', req_id=req.id) }}" class="btn btn-outline-secondary"><i class="bi bi-arrow-left"></i> 返回</a>
</div>
<div class="row justify-content-center">
    <div class="col-md-6">
        <div class="card">
            <div class="card-header">{{ request_types.get(req.request_type, req.request_type) }}申请 - 重新提交</div>
            <div class="card-body">
                <form method="POST">
                    <div class="mb-3">
                        <label class="form-label">申请理由</label>
                        <textarea class="form-control" name="reason" rows="3">{{ req.reason }}</textarea>
                    </div>
                    {% if req.request_type == 'modify' %}
                    <div class="alert alert-info">
                        已提交的变更：<code>{{ req.changes_json }}</code>（如需调整，按下方 JSON 修改后重新提交）
                    </div>
                    <div class="mb-3">
                        <label class="form-label">变更内容 (JSON)</label>
                        <textarea class="form-control font-monospace" name="changes_json" rows="8">{{ req.changes_json | tojson }}</textarea>
                    </div>
                    {% endif %}
                    <button type="submit" class="btn btn-primary w-100"><i class="bi bi-send"></i> 重新提交</button>
                </form>
            </div>
        </div>
    </div>
</div>
{% endblock %}
```

注意：Jinja 中 `{{ req.changes_json | tojson }}` 会输出 dict 的 JSON；若为 `{}` 会输出空对象，正常。

- [ ] **Step 7: app.py 注册 + 验证**

app.py 加：

```python
    from routes.requests import requests_bp
    app.register_blueprint(requests_bp)
```

验证：

```bash
cd /home/jayden/my-project/material-manager && python3 << 'EOF'
import os; os.environ['MATERIAL_PASSWORD']='debug'
from app import create_app
import models
app = create_app()
c = app.test_client()
c.post('/login', data={'username':'admin','password':'admin123'})
# 发起 modify 申请（取物料 3669 - 5001000021 第三条）
r = c.post('/requests/new?type=modify&material_id=3669', data={
    'reason':'测试变更', 'description':'RES SMD 0R 1/10W 0603 修改'}, follow_redirects=True)
assert b'变更申请已提交' in r.data, r.data[:200]
# 锁料检查：再次发起应被拒
r = c.post('/requests/new?type=modify&material_id=3669', data={'reason':'x','supplier':'yyy'})
assert b'已有待审批的申请' in r.data
# 待审批列表
r = c.get('/requests?all=1')
assert b'测试变更' in r.data or b'pending' in r.data.lower()
print('request flow: OK')
EOF
```

Expected: 输出 `request flow: OK`。

---

### Task 6: 物料界面改造（只读 + 申请入口）

**Files:**
- Modify: `/home/jayden/my-project/material-manager/templates/material_detail.html`
- Modify: `/home/jayden/my-project/material-manager/templates/materials.html`
- Modify: `/home/jayden/my-project/material-manager/routes/materials.py`（material_detail 传 plm/pending 标记；new_material、toggle_material_active、update_material 改为拒绝直写）

**Interfaces:**
- Consumes: `models.has_pending_request / get_plm_by_mpn`
- Produces: 详情页只读；操作入口跳转申请

- [ ] **Step 1: material_detail.html 只读化**

将两个 form（物料基本信息 + 采购管理）替换为只读表格 + 申请按钮：

```html
        <table class="table table-sm">
            <tr><th style="width:120px;">项目</th><td><span class="badge bg-primary">{{ material.project_name }}</span></td></tr>
            <tr><th>内部料号</th><td><code>{{ material.internal_pn or material.item_no }}</code></td></tr>
            <tr><th>名称</th><td>{{ material.part_number }}</td></tr>
            <tr><th>描述</th><td>{{ material.description or '' }}</td></tr>
            <tr><th>用量</th><td>{{ material.quantity or 0 }}</td></tr>
            <tr><th>单位</th><td>{{ material.unit or 'PCS' }}</td></tr>
            <tr><th>位号</th><td style="word-break: break-all; font-size: 0.85rem;">{{ material.reference or '' }}</td></tr>
            <tr><th>供应商</th><td>{{ material.supplier or '' }}</td></tr>
            {% if material.category %}<tr><th>分类</th><td>{{ material.category }}</td></tr>{% endif %}
            {% if material.symbol_name or material.footprint %}
            <tr><th>符号名</th><td>{{ material.symbol_name or '' }}</td></tr>
            <tr><th>封装名</th><td>{{ material.footprint or '' }}</td></tr>
            <tr><th>符号库</th><td>{{ material.symbol_lib or '' }}</td></tr>
            <tr><th>封装库</th><td>{{ material.footprint_lib or '' }}</td></tr>
            {% endif %}
            <tr><th>简称</th><td>{{ material.part or '' }}</td></tr>
        </table>
        <div class="d-grid gap-2">
            <a href="{{ url_for('requests.new_request', type='modify', material_id=material.id) }}" class="btn btn-outline-primary">
                <i class="bi bi-pencil"></i> 发起变更申请
            </a>
            {% if material.is_active %}
            <a href="{{ url_for('requests.new_request', type='obsolete', material_id=material.id) }}" class="btn btn-outline-danger">
                <i class="bi bi-x-circle"></i> 发起作废申请
            </a>
            {% else %}
            <a href="{{ url_for('requests.new_request', type='restore', material_id=material.id) }}" class="btn btn-outline-success">
                <i class="bi bi-arrow-counterclockwise"></i> 发起恢复申请
            </a>
            {% endif %}
            {% if has_pending %}
            <span class="badge bg-warning text-dark"><i class="bi bi-hourglass-split"></i> 该物料有待审批的申请</span>
            {% endif %}
        </div>
```

采购管理卡（原第二个 form）替换为只读列表：

```html
        <table class="table table-sm">
            <tr><th>采购状态</th><td><span class="status-badge status-{{ material.procurement_status }}">{{ material.procurement_status or '未采购' }}</span></td></tr>
            <tr><th>库存数量</th><td>{{ material.stock_qty or 0 }}</td></tr>
            <tr><th>单价</th><td>{{ material.unit_price or 0 }}</td></tr>
            <tr><th>总价</th><td>{{ material.total_price or 0 }}</td></tr>
            <tr><th>交期 (天)</th><td>{{ material.lead_time_days or 0 }}</td></tr>
            <tr><th>MOQ</th><td>{{ material.moq or 0 }}</td></tr>
            <tr><th>生命周期</th><td><span class="badge {{ 'bg-success' if material.lifecycle_status == '已发布' else 'bg-warning text-dark' if material.lifecycle_status == '工作中' else 'bg-secondary' }}">{{ material.lifecycle_status or '-' }}</span></td></tr>
            <tr><th>替代料</th><td>{{ material.alternative_parts or '-' }}</td></tr>
            <tr><th>备注</th><td style="white-space: pre-wrap;">{{ material.notes or '-' }}</td></tr>
            <tr><th>Datasheet</th><td>{% if material.datasheet_link %}<a href="{{ material.datasheet_link }}" target="_blank">{{ material.datasheet_link }}</a>{% else %}-{% endif %}</td></tr>
        </table>
```

删除原 `<form method="POST" action="{{ url_for('materials.update_material', ...) }}">` 两处及采购管理卡内 form 的替代料/备注/datasheet 输入框。（变更走申请入口。）

- [ ] **Step 2: material_detail 路由传 has_pending**

routes/materials.py `material_detail` 加：

```python
    has_pending = bool(material) and models.has_pending_request(material_id=material_id)
```

并在 render_template 参数中加 `has_pending=has_pending`。

- [ ] **Step 3: 直写路由改为重定向**

- `new_material`：POST 处理改为 `flash('新增物料需发起申请', 'warning'); return redirect(url_for('requests.new_request', type='new', project_id=request.form.get('project_id', type=int)))`；GET 保留原表单前加提示，或直接重定向到 `/requests/new?type=new`（推荐直接重定向，表单由申请页承担）。实现：GET 时 `return redirect(url_for('requests.new_request', type='new'))`。
- `update_material`：整个函数体改为 `flash('修改物料需发起变更申请', 'warning'); return redirect(url_for('requests.new_request', type='modify', material_id=material_id))`（保留入参校验：物料不存在时仍 flash 错误）。直接删掉字段收集逻辑（GUI 不再提交此表单）。
- `toggle_material_active`：改为 `flash('作废/恢复物料需发起申请', 'warning'); return redirect(url_for('requests.new_request', type='obsolete' if material.get('is_active', 1) else 'restore', material_id=material_id))`。

- [ ] **Step 4: materials.html 操作列改造**

现有「铅笔」按钮 + toggle 表单替换为：

```html
                    <td>
                        <div class="d-flex gap-1">
                            <a href="{{ url_for('materials.material_detail', material_id=m.id) }}" class="btn btn-sm btn-outline-primary" title="查看">
                                <i class="bi bi-eye"></i>
                            </a>
                            <a href="{{ url_for('requests.new_request', type='modify', material_id=m.id) }}" class="btn btn-sm btn-outline-secondary" title="发起变更申请">
                                <i class="bi bi-pencil"></i>
                            </a>
                        </div>
                    </td>
```

并删除原 toggle 表单块。顶部「新增物料」按钮改为：

```html
        <a href="{{ url_for('requests.new_request', type='new') }}" class="btn btn-success btn-sm">
            <i class="bi bi-plus-lg"></i> 新增物料申请
        </a>
```

名称列保留「已作废」badge。

- [ ] **Step 5: 验证**

```bash
cd /home/jayden/my-project/material-manager && python3 << 'EOF'
import os; os.environ['MATERIAL_PASSWORD']='debug'
from app import create_app
app = create_app()
c = app.test_client()
c.post('/login', data={'username':'admin','password':'admin123'})
r = c.get('/material/3669')
assert b'发起变更申请' in r.data          # 申请入口存在
assert b'update_material' not in r.data   # 直写表单已移除
assert b'save' not in r.data.lower() or b'发起' in r.data
# 直写路由被拦截
r = c.post('/material/3669/update', data={'description':'x'}, follow_redirects=True)
assert b'需发起变更申请' in r.data
print('material detail readonly: OK')
EOF
```

Expected: `material detail readonly: OK`。

---

### Task 7: Excel 模板批量导入新增申请

**Files:**
- Create: `/home/jayden/my-project/material-manager/routes/requests_import.py`（或并入 requests.py —— 并入 requests.py，新增路由）
- Modify: `/home/jayden/my-project/material-manager/templates/request_form.html`（加导入入口）或新建 `request_import.html`

**Interfaces:**
- Consumes: `openpyxl`；`models.create_material_request / has_pending_request / create_material`；命名规则 `naming_rules.CATEGORIES`
- Produces: 模板下载路由 + 上传解析路由

- [ ] **Step 1: 模板下载 + 上传路由（并入 requests.py）**

```python
import openpyxl
from openpyxl.utils import get_column_letter
import io

TEMPLATE_COLUMNS = ['分类', '名称', '描述', '供应商', '内部料号', '封装名', '符号名',
                    '符号库', '封装库', '数量', '单位', '位号', '简称', '备注/理由']


@requests_bp.route('/requests/template.xlsx')
@login_required
def download_template():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = '新增物料申请模板'
    ws.append(TEMPLATE_COLUMNS)
    ws.append(['Resistor', 'RES-10K-0402', '电阻 10K 1% 0402', 'YAGEO', '', '0402', '', '', '', 100, 'PCS', 'R1-R50', '10K 0402', '示例行 - 提交前删除'])
    for i, col in enumerate(TEMPLATE_COLUMNS, start=1):
        ws.column_dimensions[get_column_letter(i)].width = 18
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    from flask import send_file
    return send_file(buf, as_attachment=True, download_name='新增物料申请模板.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@requests_bp.route('/requests/import', methods=['GET', 'POST'])
@login_required
def import_requests():
    if request.method == 'GET':
        projects = models.get_projects()
        return render_template('request_import.html', projects=projects)

    if 'file' not in request.files:
        flash('请选择文件', 'error')
        return redirect(url_for('requests.import_requests'))

    file = request.files['file']
    if file.filename == '' or not (file.filename.endswith('.xlsx') or file.filename.endswith('.xls')):
        flash('请选择有效的 Excel 文件', 'error')
        return redirect(url_for('requests.import_requests'))

    project_id = request.form.get('project_id', type=int)
    if not project_id:
        flash('请选择项目', 'error')
        return redirect(url_for('requests.import_requests'))

    wb = openpyxl.load_workbook(file, data_only=True)
    ws = wb.active
    headers = [str(c).strip() for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))][:14]
    if not headers or headers[0] != '分类':
        flash('模板表头必须为: ' + ' | '.join(TEMPLATE_COLUMNS[:6]) + ' ...', 'error')
        return redirect(url_for('requests.import_requests'))

    ok, fail = 0, []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not any(c is not None and str(c).strip() for c in row):
            continue
        vals = [str(c).strip() if c is not None else '' for c in row[:14]]
        vals += [''] * (14 - len(vals))
        category, name = vals[0], vals[1]
        if not name:
            fail.append(('(空名称)', '名称必填'))
            continue
        if not category:
            fail.append((name, '分类必填'))
            continue
        if models.has_pending_request(project_id=project_id, part_number=name):
            fail.append((name, '该名称已有待审批的新增申请'))
            continue

        changes = {
            'part_number': name,
            'category': category,
            'description': vals[2], 'supplier': vals[3], 'internal_pn': vals[4],
            'footprint': vals[5], 'symbol_name': vals[6], 'symbol_lib': vals[7],
            'footprint_lib': vals[8],
            'quantity': int(float(vals[9])) if vals[9] else 1,
            'unit': vals[10] or 'PCS', 'reference': vals[11], 'part': vals[12],
        }
        changes = {k: v for k, v in changes.items() if v not in (None, '')}
        models.create_material_request(
            'new', session['user_id'], project_id=project_id,
            reason=vals[13] or 'Excel 批量导入', changes_json=changes)
        ok += 1

    wb.close()
    flash(f'导入完成: 成功 {ok} 行', 'success' if ok else 'warning')
    if fail:
        flash('失败行: ' + '; '.join(f'{n}({r})' for n, r in fail[:20]), 'error')
    return redirect(url_for('requests.import_requests'))
```

- [ ] **Step 2: request_import.html**

```html
{% extends "base.html" %}
{% block title %}批量导入新增物料申请 - 物料管理系统{% endblock %}
{% block content %}
<div class="d-flex justify-content-between align-items-center mb-4">
    <h4><i class="bi bi-file-earmark-excel"></i> 批量导入新增物料申请</h4>
    <a href="{{ url_for('requests.list_requests') }}" class="btn btn-outline-secondary"><i class="bi bi-arrow-left"></i> 返回</a>
</div>
<div class="row justify-content-center">
    <div class="col-md-7">
        <div class="card">
            <div class="card-header">上传说明</div>
            <div class="card-body">
                <ol class="mb-3">
                    <li>下载 <a href="{{ url_for('requests.download_template') }}" class="btn btn-sm btn-outline-success"><i class="bi bi-download"></i> 新增物料申请模板.xlsx</a></li>
                    <li>按模板列填写，每行 = 一条新增申请</li>
                    <li>上传后将逐行校验，合法行生成待审批申请</li>
                </ol>
                <form method="POST" enctype="multipart/form-data">
                    <div class="mb-3">
                        <label class="form-label">目标项目 <span class="text-danger">*</span></label>
                        <select class="form-select" name="project_id" required>
                            {% for p in projects %}<option value="{{ p.id }}">{{ p.name }}</option>{% endfor %}
                        </select>
                    </div>
                    <div class="mb-3">
                        <label class="form-label">Excel 文件 <span class="text-danger">*</span></label>
                        <input type="file" class="form-control" name="file" accept=".xlsx,.xls" required>
                    </div>
                    <button type="submit" class="btn btn-primary w-100"><i class="bi bi-upload"></i> 导入</button>
                </form>
            </div>
        </div>
    </div>
</div>
{% endblock %}
```

- [ ] **Step 3: 验证**

```bash
cd /home/jayden/my-project/material-manager && python3 << 'EOF'
import os; os.environ['MATERIAL_PASSWORD']='debug'
import io
import openpyxl
from app import create_app
app = create_app()
c = app.test_client()
c.post('/login', data={'username':'admin','password':'admin123'})
# 模板下载
r = c.get('/requests/template.xlsx'); assert r.status_code == 200
wb = openpyxl.load_workbook(io.BytesIO(r.data)); ws = wb.active
assert ws.cell(1,1).value == '分类'
# 构造导入文件
wb2 = openpyxl.Workbook(); ws2 = wb2.active
ws2.append(['分类','名称','描述','供应商','内部料号','封装名','符号名','符号库','封装库','数量','单位','位号','简称','备注/理由'])
ws2.append(['Resistor','BATCH-RES-X1','批量测试电阻','','','0402','','','',10,'PCS','R1','','批量'])
ws2.append(['Capacitor','BATCH-CAP-X1','','','','0603','','','',5,'PCS','','',''])
buf = io.BytesIO(); wb2.save(buf); buf.seek(0)
r = c.post('/requests/import', data={'project_id': 4, 'file': (buf, 'test.xlsx')}, content_type='multipart/form-data', follow_redirects=True)
assert b'成功 2' in r.data, r.data[:300]
# 详情页含申请内容
import models
reqs, _ = models.list_material_requests(user_id=1, status='pending')
assert any('BATCH-RES-X1' in str(rq['changes_json']) for rq in reqs)
print('import flow: OK')
EOF
```

Expected: 输出 `import flow: OK`。注意验证后需清理测试产生的 2 条申请（见 Task 9 收尾清理脚本，或手工删 `DELETE FROM material_request WHERE changes_json LIKE '%BATCH-%'`）。

---

### Task 8: 权限守卫（合并库类操作仅管理员）

**Files:**
- Modify: `/home/jayden/my-project/material-manager/routes/projects.py`
- Modify: `/home/jayden/my-project/material-manager/routes/plm.py`

**Interfaces:**
- Consumes: `routes.auth admin_required`

- [ ] **Step 1: projects.py 守卫**

在文件顶部 import 处追加 `from flask import abort` 和 `from routes.auth import login_required, admin_required`（admin_required 仅在需要时用；实际用函数内判断）：

```python
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, abort
from routes.auth import login_required
```

- `reimport_bom`：mode == 'overwrite' 或 'merge' 时需 admin。实现：函数开头读 mode，若不满足则 abort：

```python
@projects_bp.route('/project/<int:project_id>/reimport', methods=['POST'])
@login_required
def reimport_bom(project_id):
    mode = request.form.get('mode', 'skip')
    user = models.get_user(session['user_id']) if session.get('user_id') else None
    if mode in ('overwrite', 'merge') and (not user or user['role'] != 'admin'):
        abort(403)
    ...
```

- `upload_bom`：POST 分支读取 mode 后（约 line 363 `mode = request.form.get('mode', 'new')` 之后）加同样守卫：

```python
    user = models.get_user(session['user_id']) if session.get('user_id') else None
    if mode in ('overwrite', 'merge') and (not user or user['role'] != 'admin'):
        abort(403)
```

- [ ] **Step 2: plm.py 守卫**

`import_old_db`（plm.py line 59-61）加 `@admin_required` 装饰器：

```python
from routes.auth import login_required, admin_required
...
@plm_bp.route('/plm/import-old-db', methods=['POST'])
@login_required
@admin_required
def import_old_db():
```

（`plm_list` 的 `import_plm_to_db` 是只读初始化同步，保持 login 即可，不加 admin。）

同时：设计确认 plm 路由/页面不再暴露导航入口，但 `/plm/list`、`/plm/import-old-db` 仍可通过 URL 访问；`import_old_db` 用 admin 守卫兜底，其余只读查询保持 login 权限。

- [ ] **Step 3: 验证（test_client 双角色）**

```bash
cd /home/jayden/my-project/material-manager && python3 << 'EOF'
import os; os.environ['MATERIAL_PASSWORD']='debug'
from app import create_app
import models
app = create_app()
# 建普通用户
if not models.get_user_by_username('reviewer'):
    models.create_user('reviewer', 'reviewer123', 'user')
# 普通用户访问 reimport overwrite
c = app.test_client()
c.post('/login', data={'username':'reviewer','password':'reviewer123'})
r = c.post('/project/4/reimport', data={'mode':'overwrite'})
assert r.status_code == 403, r.status_code
# admin 正常
ca = app.test_client()
ca.post('/login', data={'username':'admin','password':'admin123'})
r = ca.post('/project/4/reimport', data={'mode':'skip'})
assert r.status_code == 302, r.status_code
print('admin guard: OK')
EOF
```

Expected: `admin guard: OK`。

---

### Task 9: 收尾 - 端到端验证 + 清理测试数据

**Files:**
- 无新增（运行验证脚本）

- [ ] **Step 1: 完整端到端流程 test_client 验证**

```bash
cd /home/jayden/my-project/material-manager && python3 << 'EOF'
import os; os.environ['MATERIAL_PASSWORD']='debug'
from app import create_app
import models
app = create_app()
c = app.test_client()

# 1. 登录
r = c.post('/login', data={'username':'admin','password':'admin123'}, follow_redirects=True)
assert b'登录成功' in r.data or b'\u767b\u5f55' in r.data

# 2. 新增申请
r = c.post('/requests/new?type=new', data={
    'project_id': 4, 'part_number': 'E2E-NEW-X1', 'category': 'Resistor',
    'description': '端到端', 'quantity': 2, 'unit': 'PCS'}, follow_redirects=True)
assert b'\u65b0\u589e\u7533\u8bf7\u5df2\u63d0\u4ea4' in r.data

# 3. 管理员审批通过 -> 自动建料
r = c.get('/requests?all=1')
req_id = models.list_material_requests(user_id=None, status='pending')[0][0]['id']
r = c.post(f'/requests/{req_id}/approve', follow_redirects=True)
assert b'\u5df2\u901a\u8fc7\u5e76\u751f\u6548' in r.data
m = models.get_material_by_part_number(4, 'E2E-NEW-X1')
assert m is not None and m['category'] == 'Resistor'

# 4. 变更申请 + 审批
c.post(f'/requests/new?type=modify&material_id={m["id"]}',
       data={'reason':'改描述', 'description':'端到端修改'})
req_id = models.list_material_requests(user_id=None, status='pending')[0][0]['id']
c.post(f'/requests/{req_id}/approve', follow_redirects=True)
m2 = models.get_material(m['id'])
assert m2['description'] == '端到端修改', m2['description']

# 5. 作废申请 + 审批
c.post(f'/requests/new?type=obsolete&material_id={m["id"]}', data={'reason':'测试作废'})
req_id = models.list_material_requests(user_id=None, status='pending')[0][0]['id']
c.post(f'/requests/{req_id}/approve', follow_redirects=True)
assert models.get_material(m['id'])['is_active'] == 0

# 6. 恢复申请 + 审批
c.post(f'/requests/new?type=restore&material_id={m["id"]}', data={'reason':'测试恢复'})
req_id = models.list_material_requests(user_id=None, status='pending')[0][0]['id']
c.post(f'/requests/{req_id}/approve', follow_redirects=True)
assert models.get_material(m['id'])['is_active'] == 1

# 7. 普通用户无权限
cu = app.test_client()
cu.post('/login', data={'username':'reviewer','password':'reviewer123'})
r = cu.post(f'/requests/{req_id}/approve')
assert r.status_code == 403, r.status_code

print('E2E: ALL PASS')
EOF
```

Expected: `E2E: ALL PASS`。

- [ ] **Step 2: 清理测试数据**

```bash
cd /home/jayden/my-project/material-manager && python3 -c "
import sqlite3
conn = sqlite3.connect('data/materials.db')
conn.execute(\"DELETE FROM material_request WHERE changes_json LIKE '%BATCH-%' OR changes_json LIKE '%E2E-%' OR reason LIKE '端到端' OR reason LIKE '测试%'\")
conn.execute(\"DELETE FROM material WHERE part_number IN ('BATCH-RES-X1','BATCH-CAP-X1','E2E-NEW-X1') OR description='端到端修改'\")
# 清除 reviewer 测试用户
conn.execute(\"DELETE FROM users WHERE username='reviewer'\")
conn.commit()
print('cleanup done')
conn.close()
"