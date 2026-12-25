import models


def _audit_row(entity_type, action):
    conn = models.get_connection()
    row = conn.execute(
        'SELECT * FROM audit_log WHERE entity_type=? AND action=? ORDER BY id DESC LIMIT 1',
        (entity_type, action)).fetchone()
    conn.close()
    return row


def test_material_update_route_records_audit(client, login, make_user, make_part):
    make_user('boss', 'pw123456', 'admin')
    login('boss', 'pw123456')
    part_id = make_part('R-500')
    client.post(f'/material/{part_id}/update',
                data={'part_number': 'R-500', 'description': 'new desc'},
                follow_redirects=True)
    row = _audit_row('part', 'update')
    assert row and row['entity_id'] == part_id
    assert 'description' in row['detail_json']


def test_material_approve_route_records_audit(client, login, make_user, make_part):
    make_user('boss', 'pw123456', 'admin')
    login('boss', 'pw123456')
    part_id = make_part('R-501', approval_status='pending')
    client.post(f'/material/{part_id}/approve',
                data={'review_comment': 'ok'}, follow_redirects=True)
    row = _audit_row('part', 'approve')
    assert row and row['entity_id'] == part_id and 'ok' in row['detail_json']


def test_material_reject_route_records_audit(client, login, make_user, make_part):
    make_user('boss', 'pw123456', 'admin')
    login('boss', 'pw123456')
    part_id = make_part('R-502', approval_status='pending')
    client.post(f'/material/{part_id}/reject',
                data={'review_comment': 'bad part'}, follow_redirects=True)
    row = _audit_row('part', 'reject')
    assert row and row['entity_id'] == part_id and 'bad part' in row['detail_json']


def test_material_toggle_active_records_audit(client, login, make_user, make_part):
    make_user('boss', 'pw123456', 'admin')
    login('boss', 'pw123456')
    part_id = make_part('R-503')
    client.post(f'/material/{part_id}/toggle_active', follow_redirects=True)
    row = _audit_row('part', 'deactivate')
    assert row and row['entity_id'] == part_id
    client.post(f'/material/{part_id}/toggle_active', follow_redirects=True)
    row = _audit_row('part', 'activate')
    assert row and row['entity_id'] == part_id


def test_failed_reject_does_not_record_audit(client, login, make_user, make_part):
    make_user('boss', 'pw123456', 'admin')
    login('boss', 'pw123456')
    part_id = make_part('R-504', approval_status='pending')
    client.post(f'/material/{part_id}/reject',
                data={'review_comment': ''}, follow_redirects=True)
    row = _audit_row('part', 'reject')
    assert row is None
