import os
import secrets

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BOM_DIR = os.path.join(BASE_DIR, '..', 'BOM Master')
NAMING_RULES_PATH = os.path.join(BOM_DIR, '物料命名规则.xlsx')


def load_secret_key(secret_file: str | None = None, env_key: str | None = None) -> str:
    if env_key is None:
        env_key = os.environ.get('SECRET_KEY')
    if env_key:
        return env_key
    path = secret_file or os.path.join(BASE_DIR, 'data', '.secret_key')
    if os.path.exists(path):
        with open(path, 'r', encoding='utf-8') as f:
            key = f.read().strip()
        if key:
            return key
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    key = secrets.token_hex(32)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(key)
    os.chmod(path, 0o600)
    return key


class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY')
    SECRET_KEY_FILE = os.path.join(BASE_DIR, 'data', '.secret_key')
    DB_PATH = os.path.join(BASE_DIR, 'data', 'materials.db')
    BOM_FILES = {
        'MEC': os.path.join(BOM_DIR, 'MEC_MB_B2_20260413_2355_贴片BOM (1).xlsx'),
        'Thor': os.path.join(BOM_DIR, 'Thor BOM 20260522-贴片BOM_update.xlsx'),
        'AICM': os.path.join(BOM_DIR, 'AICM-BOM 20260817_updated-V6.xlsx'),
    }
    DEBUG = os.environ.get('FLASK_DEBUG', 'False').lower() == 'true'
