# 物料申请流程 + 用户角色体系 设计文档

日期：2026-08-18
状态：待用户审阅

## 1. 背景与目标

物料管理系统当前允许任何登录用户直接新增/修改/作废物料，无审批追溯。本设计引入：

1. **删除 MEC/Thor/TestUpload 三个项目的 BOM 数据**（项目 + 关联物料、采购单、BOM 版本/变更记录），主档 `plm_part` 保留。
2. **用户/角色体系**：仅管理员可创建用户、可审批全部申请；普通用户只能发起申请。
3. **物料申请流程**：新增、变更、作废、恢复均需发起申请，管理员审批通过后自动生效。物料详情页只读，不再直接编辑。
4. **批量导入**：新增物料较多时，可通过 Excel 模板批量生成申请。
5. **权限守卫**：合并库类操作（bom_sync / master_sync / old_db_import / BOM 覆盖或合并导入）仅管理员可执行。

非目标（保持现状）：采购订单、供应商管理、库存变动的增删改不走申请流程；邮箱注册为下阶段需求（仅预留 email 字段）。

## 2. 数据删除

执行一次性脚本删除：

| 数据 | 范围 |
|---|---|
| project | id IN (1, 2, 3)（MEC/Thor/TestUpload） |
| material | 上述项目的全部物料（482 条，FK CASCADE 连带 material_document / inventory_log） |
| purchase_order / purchase_order_item | project_id IN (1, 2) 的采购单（4 张） |
| bom_version / bom_change | 上述项目的版本/变更记录 |

执行前备份数据库为 `backup_before_delete_projects_<ts>.db`。删除后仅剩 AICM(id=4) 项目 269 条物料。

## 3. 数据模型

### 3.1 `users` 表（新建）

```sql
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',      -- 'admin' | 'user'
    is_active INTEGER DEFAULT 1,
    email TEXT DEFAULT '',                   -- 下阶段邮箱注册预留
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
```

- 首次启动 `init_db()` 时若无任何用户，自动创建预置管理员 `admin` / `admin123`（werkzeug `generate_password_hash`）。
- 登录改为用户名 + 密码（`check_password_hash`），`session['user_id']` / `session['role']` 存会话。
- `login_required` 改为真实校验（未登录跳转 /login）；新增 `admin_required`（非 admin 返回 403 或跳转）。

### 3.2 `material_request` 表（新建）

```sql
CREATE TABLE IF NOT EXISTS material_request (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_type TEXT NOT NULL,              -- 'new' | 'modify' | 'obsolete' | 'restore'
    material_id INTEGER,                     -- modify/obsolete/restore 时必填；new 为 NULL
    project_id INTEGER,                      -- new 时必填
    reason TEXT DEFAULT '',                  -- 申请理由
    changes_json TEXT DEFAULT '{}',          -- 变更内容（见 3.3）
    status TEXT NOT NULL DEFAULT 'pending',  -- 'pending' | 'approved' | 'rejected'
    requested_by INTEGER NOT NULL,           -- users.id
    reviewed_by INTEGER,                     -- users.id
    review_comment TEXT DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    reviewed_at TIMESTAMP,
    FOREIGN KEY (material_id) REFERENCES material(id),
    FOREIGN KEY (project_id) REFERENCES project(id),
    FOREIGN KEY (requested_by) REFERENCES users(id),
    FOREIGN KEY (reviewed_by) REFERENCES users(id)
)
```

### 3.3 `changes_json` 结构

- **new**：完整物料字段 dict（item_no/quantity/reference/part_number/supplier/description/part/unit/category/internal_pn/supplier_pn/symbol_name/footprint/symbol_lib/footprint_lib）
- **modify**：`{"field_name": {"old": ..., "new": ...}, ...}`，支持基本信息 + 采购字段全字段
- **obsolete / restore**：`{}`（无额外字段）

## 4. 路由与页面

### 4.1 认证与用户管理（新 `routes/users.py`）

| 路由 | 方法 | 权限 | 功能 |
|---|---|---|---|
| `/login` `/logout` | GET/POST | 公开 | 用户名+密码登录 |
| `/users` | GET | admin | 用户列表（含启用/停用状态） |
| `/users/create` | GET/POST | admin | 创建用户（用户名/密码/角色/邮箱选填） |
| `/users/<id>/reset-password` | POST | admin | 重置密码 |
| `/users/<id>/toggle-active` | POST | admin | 停用/启用用户 |

### 4.2 物料申请（新 `routes/requests.py`）

| 路由 | 方法 | 权限 | 功能 |
|---|---|---|---|
| `/requests` | GET | 登录 | 申请列表：普通用户看自己，admin 看全部（按状态筛选） |
| `/requests/new` | GET/POST | 登录 | 发起申请（new/modify/obsolete/restore 由表单类型决定） |
| `/requests/import` | GET/POST | 登录 | Excel 模板下载 + 批量导入新增申请 |
| `/requests/<id>` | GET | 登录 | 申请详情（含审批意见、变更前后值） |
| `/requests/<id>/edit` | GET/POST | 申请人 | 驳回后修改重新提交（仅 pending 中且为本人可编辑） |
| `/requests/<id>/approve` | POST | admin | 审批通过：自动应用变更到物料 |
| `/requests/<id>/reject` | POST | admin | 审批驳回（填意见） |

**锁料规则**：
- modify/obsolete/restore：该 material_id 已有 status='pending' 的申请时，拒绝再次发起。
- new：同 project_id + 同 part_number 已有 status='pending' 的申请时，拒绝再次发起（防止重复申请）。
- 驳回（status='rejected'）后锁即释放：申请人可编辑该申请重新提交（重新进入 pending 重新上锁），也可另发起新申请。状态为 pending 时保持锁定。

**审批通过自动生效**：
- new：`models.create_material(project_id, fields)`，申请记录 material_id 回填
- modify：`models.update_material(material_id, new_values)`
- obsolete：`models.set_material_active(material_id, 0)`
- restore：`models.set_material_active(material_id, 1)`

### 4.3 物料入口改造

- `material_detail`：**移除所有表单**，改为只读表格 + 「发起变更申请 / 发起作废申请 / 发起恢复申请」按钮（admin 同样走申请，不直接改）
- `material_new`：改为跳转 `/requests/new?type=new`（新增申请表单，含项目选择）
- `toggle_material_active`：改为跳转 `/requests/new?type=obsolete|restore`
- 物料列表/详情页显示「申请中」状态标记（该料有 pending 申请时）

### 4.4 权限守卫（合并库操作）

| 位置 | 改动 |
|---|---|
| `routes/projects.py` | `reimport_bom`（overwrite/merge 模式）、`upload_bom` 的 overwrite/merge 模式 → `admin_required` |
| `routes/plm.py` | `import_old_db` → `admin_required` |
| `bom_sync.py` / `master_sync.py` / `old_db_import.py` | 命令行脚本，main 入口提示需管理员身份（脚本本身作为管理工具保留，由管理员在服务端执行） |

## 5. Excel 模板导入

- **模板下载**：`/requests/import` 提供「新料申请模板.xlsx」下载（列头与新增申请表单字段一致，含示例行）
- **模板列**（第 1 行表头）：`分类 | 名称(part_number) | 描述 | 供应商 | 内部料号 | 封装名 | 符号名 | 符号库 | 封装库 | 数量 | 单位 | 位号 | 简称 | 备注/理由`
- **导入校验**：逐行校验必填（名称必填、分类必填），分类不在命名规则中则行级报错（该行跳过并记录原因），合法行批量创建 pending 新增申请
- **结果反馈**：成功 N 行 / 失败 M 行（附逐行错误原因），跳转申请列表

## 6. 界面清单

| 模板 | 改动 |
|---|---|
| `login.html` | 用户名+密码输入框 |
| `base.html` | 导航显示当前用户 + 角色；新增「我的申请」入口；admin 额外显示「用户管理」「全部申请」 |
| `material_detail.html` | 只读展示 + 申请按钮 + 申请中标记 |
| `materials.html` | 显示申请中标记 |
| `request_list.html`（新） | 申请列表（类型/状态/时间/申请人筛选） |
| `request_form.html`（新） | 申请表单（按类型动态渲染字段） |
| `request_detail.html`（新） | 申请详情 + 审批操作区（admin） |
| `user_manage.html`（新） | 用户列表 + 创建/重置/停用 |

## 7. 验收标准

1. 删除脚本执行后项目仅剩 AICM，主档 plm_part 数据完好，备份文件存在。
2. admin/admin123 可登录；创建普通用户后可登录；普通用户访问 `/users` 被拒。
3. 普通用户无法直接修改物料（详情页只读、无编辑表单），只能发起申请。
4. 发起 modify 申请后该料锁定（再发起被拒）；admin 通过后字段生效且申请记录状态为 approved。
5. 作废/恢复走申请流程，通过后 is_active 正确翻转。
6. Excel 模板导入：合法行生成申请，非法行有行级错误提示。
7. 普通用户访问 reimport/upload merge/plm import 被拒；admin 可执行。
8. 历史数据（无申请记录）直接只读，无追溯，可接受。

## 8. 风险与回滚

- **数据删除不可逆**：执行前备份 `backup_before_delete_projects_<ts>.db`；如误删可从此备份恢复。
- **现有登录方式变更**：`MATERIAL_PASSWORD` 环境变量登录失效，改为用户名密码；需同步告知使用方。
- **申请流程上线后**：原直接编辑路由 `/material/<id>/update`、`/material/new`、`/material/<id>/toggle_active` 保留但重定向/禁用，确保旧链接不产生越权写。
