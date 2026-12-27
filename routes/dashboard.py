from flask import Blueprint, render_template, jsonify
from routes.auth import login_required
import models
from config import Config

dashboard_bp = Blueprint('dashboard', __name__)


@dashboard_bp.route('/dashboard')
@login_required
def index():
    """Dashboard page with stats and charts"""
    stats = models.get_dashboard_stats()
    projects = models.get_projects()
    ops = models.get_operations_dashboard()
    return render_template(
        'dashboard.html',
        stats=stats,
        projects=projects,
        ops=ops,
        procurement_status_list=models.PROCUREMENT_STATUS,
    )


@dashboard_bp.route('/api/dashboard/stats')
@login_required
def api_stats():
    """API endpoint returning dashboard stats as JSON"""
    stats = models.get_dashboard_stats()
    return jsonify(stats)
