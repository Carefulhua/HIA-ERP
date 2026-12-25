from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from routes.auth import login_required, admin_required
import models

users_bp = Blueprint('users', __name__)


@users_bp.route('/my/requests')
@login_required
def my_requests():
    """个人中心：当前登录用户提交的取号/建料记录（含审批状态与意见）。"""
    page = request.args.get('page', 1, type=int)
    materials, total = models.list_my_materials(session['user_id'], page=page)
    total_pages = (total + 19) // 20
    return render_template(
        'my_requests.html', materials=materials, total=total,
        page=page, total_pages=total_pages)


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
        elif role not in ('admin', 'approver', 'user'):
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


@users_bp.route('/users/<int:user_id>/role', methods=['POST'])
@login_required
@admin_required
def user_change_role(user_id):
    user = models.get_user(user_id)
    if not user:
        flash('用户不存在', 'error')
    elif user['id'] == 1:
        flash('不能修改预置管理员的角色', 'error')
    else:
        role = request.form.get('role', '')
        if models.update_user_role(user_id, role):
            flash(f'用户 {user["username"]} 角色已更新为 {role}', 'success')
        else:
            flash('无效角色', 'error')
    return redirect(url_for('users.user_list'))
