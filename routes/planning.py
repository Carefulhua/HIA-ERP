from flask import Blueprint, render_template

import models
from routes.auth import login_required

planning_bp = Blueprint('planning', __name__)


@planning_bp.route('/planning')
@login_required
def planning():
    orders = models.get_sales_orders(status='已确认')
    views = []
    for order in orders:
        view = models.get_sales_order_view(order['id'])
        if view:
            views.append(view)
    return render_template(
        'planning.html',
        views=views,
        shortages=models.get_shortages(),
    )
