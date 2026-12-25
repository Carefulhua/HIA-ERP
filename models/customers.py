"""客户主档模型：查询、创建与更新。"""

import sqlite3
from typing import Any

from .db import get_connection, transaction

_SQLITE_INT_MIN = -(2 ** 63)
_SQLITE_INT_MAX = 2 ** 63 - 1

__all__ = [
    'get_customers',
    'get_customer',
    'create_customer',
    'update_customer',
]


def _out_of_range_int(value: Any) -> bool:
    """True only for Python ints outside SQLite's signed 64-bit range."""
    return isinstance(value, int) and not (
        _SQLITE_INT_MIN <= value <= _SQLITE_INT_MAX
    )


def _clean_name(name: Any) -> str:
    clean = (name or '').strip()
    if not clean:
        raise ValueError('客户名称不能为空')
    return clean


def get_customers(search: str = '', active_only: bool = False) -> list[dict[str, Any]]:
    """客户列表（id 倒序），支持名称/联系人/电话/邮箱模糊搜索与仅启用过滤。"""
    conditions: list[str] = []
    params: list[Any] = []
    if active_only:
        conditions.append('is_active = 1')
    search_text = (search or '').strip()
    if search_text:
        like = f'%{search_text}%'
        conditions.append(
            "(name LIKE ? OR COALESCE(contact_person, '') LIKE ? "
            "OR COALESCE(phone, '') LIKE ? OR COALESCE(email, '') LIKE ?)"
        )
        params.extend([like, like, like, like])
    where_sql = (' WHERE ' + ' AND '.join(conditions)) if conditions else ''
    conn = get_connection()
    try:
        rows = conn.execute(
            f'SELECT * FROM customer{where_sql} ORDER BY id DESC',
            params,
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def get_customer(customer_id: int) -> dict[str, Any] | None:
    """按 id 取客户；不存在或 id 超出 SQLite 64 位范围返回 None。"""
    if _out_of_range_int(customer_id):
        return None
    conn = get_connection()
    try:
        row = conn.execute(
            'SELECT * FROM customer WHERE id = ?', (customer_id,)
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def create_customer(name: str, contact_person: str = '', phone: str = '',
                    email: str = '', address: str = '',
                    payment_terms: str = '', notes: str = '') -> int:
    """新建客户，返回新客户 id；名称必填且不可重名。"""
    clean_name = _clean_name(name)
    try:
        with transaction() as conn:
            duplicate = conn.execute(
                'SELECT 1 FROM customer WHERE name = ?', (clean_name,)
            ).fetchone()
            if duplicate:
                raise ValueError('客户名称已存在')
            cursor = conn.execute('''
                INSERT INTO customer (
                    name, contact_person, phone, email, address,
                    payment_terms, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (
                clean_name, contact_person or '', phone or '', email or '',
                address or '', payment_terms or '', notes or '',
            ))
            return int(cursor.lastrowid)
    except sqlite3.IntegrityError as exc:
        raise ValueError('客户名称已存在') from exc


def update_customer(customer_id: int, name: str, contact_person: str = '',
                    phone: str = '', email: str = '', address: str = '',
                    payment_terms: str = '', notes: str = '') -> None:
    """更新客户资料；客户不存在或 id 越界报错，重名报错。"""
    if _out_of_range_int(customer_id):
        raise ValueError('客户不存在')
    clean_name = _clean_name(name)
    try:
        with transaction() as conn:
            existing = conn.execute(
                'SELECT id FROM customer WHERE id = ?', (customer_id,)
            ).fetchone()
            if not existing:
                raise ValueError('客户不存在')
            duplicate = conn.execute(
                'SELECT 1 FROM customer WHERE name = ? AND id != ?',
                (clean_name, customer_id),
            ).fetchone()
            if duplicate:
                raise ValueError('客户名称已存在')
            conn.execute('''
                UPDATE customer
                SET name = ?, contact_person = ?, phone = ?, email = ?,
                    address = ?, payment_terms = ?, notes = ?
                WHERE id = ?
            ''', (
                clean_name, contact_person or '', phone or '', email or '',
                address or '', payment_terms or '', notes or '', customer_id,
            ))
    except sqlite3.IntegrityError as exc:
        raise ValueError('客户名称已存在') from exc
