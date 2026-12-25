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


def can_approve(user):
    """是否具备取号审批权：admin 或 approver 角色"""
    return user is not None and user.get('is_active') and user.get('role') in ('admin', 'approver')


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
