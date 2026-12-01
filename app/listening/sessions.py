import json
from uuid import uuid4


def initialize_session_schema(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS open_requests (
            request_id TEXT PRIMARY KEY,
            revision_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('pending', 'opened', 'rejected')),
            error_status INTEGER,
            error TEXT
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS sessions (
            session_id TEXT PRIMARY KEY,
            request_id TEXT NOT NULL UNIQUE REFERENCES open_requests(request_id),
            closed INTEGER NOT NULL DEFAULT 0 CHECK (closed IN (0, 1)),
            content BLOB
        )
    ''')


def get_open_request(db, request_id):
    return db.execute('''
        SELECT r.*, s.session_id FROM open_requests AS r LEFT JOIN sessions AS s USING (request_id)
        WHERE r.request_id = ?
    ''', (request_id,)).fetchone()


def reserve_request(db, request_id, revision_id):
    db.execute('''
        INSERT INTO open_requests(request_id, revision_id, status) VALUES (?, ?, 'pending')
        ON CONFLICT(request_id) DO NOTHING
    ''', (request_id, revision_id))
    return get_open_request(db, request_id)


def activate_session(db, request_id):
    changed = db.execute("UPDATE open_requests SET status = 'opened' WHERE request_id = ? AND status = 'pending'", (request_id,))
    if changed.rowcount != 1:
        raise RuntimeError('opening a request that is no longer pending')
    session_id = uuid4().hex
    db.execute('INSERT INTO sessions(session_id, request_id) VALUES (?, ?)', (session_id, request_id))
    return session_id


def get_session(db, session_id):
    row = db.execute('''
        SELECT s.*, r.revision_id, e.total, e.provenance FROM sessions AS s
        JOIN open_requests AS r USING (request_id) JOIN revisions AS e USING (revision_id)
        WHERE s.session_id = ?
    ''', (session_id,)).fetchone()
    if row is None:
        return None
    return dict(row) | {'provenance': json.loads(row['provenance'])}


def set_independent_content(db, session_id, content):
    session = get_session(db, session_id)
    if session is None or len(content) != session['total']:
        raise RuntimeError('content does not match the fixed session length')
    if session['closed']:
        return False
    if session['content'] is not None:
        if session['content'] != content:
            raise RuntimeError('attempted to replace fixed session content')
        return False
    db.execute('UPDATE sessions SET content = ? WHERE session_id = ?', (content, session_id))
    return True


def reject_open_request(db, request_id, error_status, error):
    db.execute('''
        UPDATE open_requests SET status = 'rejected', error_status = ?, error = ?
        WHERE request_id = ? AND status = 'pending'
    ''', (error_status, error, request_id))


def finish_session(db, session_id):
    db.execute('UPDATE sessions SET closed = 1, content = NULL WHERE session_id = ?', (session_id,))
