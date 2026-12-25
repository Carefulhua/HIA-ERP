import os
import config
from app import create_app


def test_load_secret_key_persists_and_uses_600_permissions(tmp_path):
    secret_file = tmp_path / '.secret_key'
    key1 = config.load_secret_key(str(secret_file), '')
    key2 = config.load_secret_key(str(secret_file), '')
    assert key1 == key2 and len(key1) >= 32
    assert oct(secret_file.stat().st_mode & 0o777) == '0o600'


def test_env_secret_key_wins_without_creating_file(tmp_path):
    secret_file = tmp_path / '.secret_key'
    assert config.load_secret_key(str(secret_file), 'from-env') == 'from-env'
    assert not secret_file.exists()


def test_secret_key_survives_app_restart(tmp_path):
    db = str(tmp_path / 'm.db')
    secret_file = str(tmp_path / '.secret_key')
    kw = {'TESTING': True, 'DB_PATH': db, 'SECRET_KEY_FILE': secret_file, 'WTF_CSRF_ENABLED': False}
    app1 = create_app(kw)
    app2 = create_app(kw)
    assert app1.secret_key and app1.secret_key == app2.secret_key
    assert not hasattr(config.Config, 'MATERIAL_PASSWORD')


def test_create_app_serves_login(tmp_path):
    app = create_app({'TESTING': True, 'DB_PATH': str(tmp_path / 'app.db'),
                      'SECRET_KEY': 'test', 'WTF_CSRF_ENABLED': False})
    assert os.path.exists(tmp_path / 'app.db')
    assert app.test_client().get('/login').status_code == 200
