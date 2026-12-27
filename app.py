from flask import Flask, redirect, url_for, render_template, session
from flask_wtf.csrf import CSRFProtect
from config import Config, load_secret_key
import os


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)
    if not app.config.get('SECRET_KEY'):
        app.config['SECRET_KEY'] = load_secret_key(app.config.get('SECRET_KEY_FILE'))

    CSRFProtect(app)

    # Keep model layer pointed at the active database
    Config.DB_PATH = app.config['DB_PATH']

    # Ensure data directory exists
    os.makedirs(os.path.dirname(Config.DB_PATH), exist_ok=True)

    # Register blueprints
    from routes.auth import auth_bp
    app.register_blueprint(auth_bp)

    from routes.projects import projects_bp
    app.register_blueprint(projects_bp)

    from routes.materials import materials_bp
    app.register_blueprint(materials_bp)

    from routes.products import products_bp
    app.register_blueprint(products_bp)

    from routes.customers import customers_bp
    app.register_blueprint(customers_bp)

    from routes.orders import orders_bp
    app.register_blueprint(orders_bp)

    from routes.planning import planning_bp
    app.register_blueprint(planning_bp)

    from routes.outsourcing import outsourcing_bp
    app.register_blueprint(outsourcing_bp)

    from routes.shipments import shipments_bp
    app.register_blueprint(shipments_bp)

    from routes.statements import statements_bp
    app.register_blueprint(statements_bp)

    from routes.reports import reports_bp
    app.register_blueprint(reports_bp)

    from routes.dashboard import dashboard_bp
    app.register_blueprint(dashboard_bp)

    from routes.export import export_bp
    app.register_blueprint(export_bp)

    from routes.suppliers import suppliers_bp
    app.register_blueprint(suppliers_bp)

    from routes.purchase_orders import po_bp
    app.register_blueprint(po_bp)

    from routes.inventory import inventory_bp
    app.register_blueprint(inventory_bp)

    from routes.plm import plm_bp
    app.register_blueprint(plm_bp)

    from routes.documents import docs_bp
    app.register_blueprint(docs_bp)

    from routes.users import users_bp
    app.register_blueprint(users_bp)

    from routes.changes import changes_bp
    app.register_blueprint(changes_bp)

    from routes.pn import pn_bp
    app.register_blueprint(pn_bp)

    # Init database
    import models
    models.init_db()
    models.sync_lifecycle_from_plm()

    @app.route('/')
    def index():
        return redirect(url_for('dashboard.index'))

    @app.errorhandler(403)
    def forbidden(e):
        return render_template('403.html'), 403

    # Inject projects into all templates for navigation
    @app.context_processor
    def inject_globals():
        from models import get_projects
        try:
            projects = get_projects()
        except Exception:
            projects = []
        current_user = None
        try:
            from models import get_user
            current_user = get_user(session.get('user_id')) if session.get('user_id') else None
        except Exception:
            current_user = None
        from routes.export import BOM_EXPORT_FIELDS
        bom_field_labels = dict(BOM_EXPORT_FIELDS)
        return dict(projects=projects, current_user=current_user,
                    bom_field_labels=bom_field_labels)

    return app


if __name__ == '__main__':
    app = create_app()
    app.run(debug=Config.DEBUG, host='0.0.0.0', port=5000)
