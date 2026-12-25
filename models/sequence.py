from datetime import date


def next_document_number(conn, seq_type: str, prefix: str) -> str:
    """Increment the per-type/per-day sequence inside the caller's transaction."""
    today = date.today().strftime('%Y%m%d')
    name = f'{seq_type}:{today}'
    row = conn.execute('SELECT value FROM sequence WHERE name = ?', (name,)).fetchone()
    if row is None:
        value = 1
        conn.execute('INSERT INTO sequence (name, value) VALUES (?, ?)', (name, value))
    else:
        value = row[0] + 1
        conn.execute('UPDATE sequence SET value = ? WHERE name = ?', (value, name))
    return f'{prefix}-{today}-{value:03d}'
