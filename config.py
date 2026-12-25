import os
import secrets

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BOM_DIR = os.path.join(BASE_DIR, '..', 'BOM Master')
NAMING_RULES_PATH = os.path.join(BOM_DIR, '物料命名规则.xlsx')


class Config:
    SECRET_KEY = secrets.token_hex(32)
    MATERIAL_PASSWORD = os.environ.get('MATERIAL_PASSWORD')
    if not MATERIAL_PASSWORD:
        raise RuntimeError('MATERIAL_PASSWORD environment variable is required')
    DB_PATH = os.path.join(BASE_DIR, 'data', 'materials.db')
    BOM_FILES = {
        'MEC': os.path.join(BOM_DIR, 'MEC_MB_B2_20260413_2355_贴片BOM (1).xlsx'),
        'Thor': os.path.join(BOM_DIR, 'Thor BOM 20260522-贴片BOM_update.xlsx'),
        'AICM': os.path.join(BOM_DIR, 'AICM-BOM 20260817_updated-V6.xlsx'),
    }
    DEBUG = os.environ.get('FLASK_DEBUG', 'False').lower() == 'true'
