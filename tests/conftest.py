import pytest
from app import create_app
import models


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
