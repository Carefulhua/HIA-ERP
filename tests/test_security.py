import re
from pathlib import Path
import models
from app import create_app


def _csrf(html):
    m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', html)
    assert m, 'csrf_token input not found'
    return m.group(1)


def test_post_without_csrf_is_rejected(tmp_path):
    app = create_app({'TESTING': True, 'DB_PATH': str(tmp_path / 'c.db'),
                      'SECRET_KEY': 'k', 'WTF_CSRF_ENABLED': True})
    resp = app.test_client().post('/login', data={'username': 'x', 'password': 'y'})
    assert resp.status_code == 400


def test_login_with_csrf_succeeds(tmp_path):
    app = create_app({'TESTING': True, 'DB_PATH': str(tmp_path / 'c2.db'),
                      'SECRET_KEY': 'k', 'WTF_CSRF_ENABLED': True})
    models.create_user('tester', 'secret123', 'admin')
    client = app.test_client()
    token = _csrf(client.get('/login').get_data(as_text=True))
    resp = client.post('/login', data={'username': 'tester', 'password': 'secret123',
                                       'csrf_token': token})
    assert resp.status_code == 302
    assert client.get('/materials').status_code == 200


def test_every_post_form_template_has_csrf_token():
    for path in Path('templates').glob('*.html'):
        html = path.read_text(encoding='utf-8')
        forms = re.findall(r'<form\b[^>]*method=["\']post["\'][^>]*>(.*?)</form>',
                           html, re.S | re.I)
        for form in forms:
            assert 'csrf_token' in form, f'{path} has a POST form without csrf_token'


def test_initial_admin_password_is_random_and_printed(tmp_path, capsys):
    app = create_app({'TESTING': True, 'DB_PATH': str(tmp_path / 'a.db'),
                      'SECRET_KEY': 'k', 'WTF_CSRF_ENABLED': False})
    out = capsys.readouterr().out
    m = re.search(r'初始密码：(\S+?)（', out)
    assert m, out
    client = app.test_client()
    bad = client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    assert bad.status_code == 200
    good = client.post('/login', data={'username': 'admin', 'password': m.group(1)})
    assert good.status_code == 302


def test_gunicorn_and_no_compose_password():
    assert 'gunicorn' in Path('requirements.txt').read_text()
    assert 'Flask-WTF' in Path('requirements.txt').read_text()
    assert 'gunicorn' in Path('Dockerfile').read_text()
    assert 'MATERIAL_PASSWORD' not in Path('docker-compose.yml').read_text()
