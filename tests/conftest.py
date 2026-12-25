import pytest
from app import create_app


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
