from flask import Blueprint, render_template
from routes.auth import login_required

reports_bp = Blueprint('reports', __name__)


@reports_bp.route('/reports')
@login_required
def index():
    return render_template('reports.html')
