"""物料取号：取号 = 新增物料，取号按钮跳转建料页，提交建料后走审批。

流程：建料提交(approval_status=pending 待审批) → 审批通过(approved) 生效；
驳回(rejected) 物料作废(is_active=0)。审批动作复用 materials 的
approve_material / reject_material 路由，本页为审批中心：展示待审批物料。
"""
from flask import Blueprint, render_template, request, session
from routes.auth import login_required, can_approve
import models

pn_bp = Blueprint('pn', __name__)


@pn_bp.route('/pn')
@login_required
def pn_page():
    page = request.args.get('page', 1, type=int)
    user = models.get_user(session['user_id'])
    is_admin = user and user['role'] == 'admin'
    is_approver = can_approve(user)

    if is_approver:
        pending, total = models.list_pending_materials(page=page)
        total_pages = (total + 19) // 20
    else:
        pending, total = [], 0
        total_pages = 0

    return render_template(
        'pn_allocation.html', allocations=pending, total=total,
        page=page, total_pages=total_pages,
        is_admin=is_admin, is_approver=is_approver)