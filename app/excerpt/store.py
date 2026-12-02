"""摘样签出台账：请求号绑定、同号同参复领、闭听后拒新签。"""

import json
from uuid import uuid4

from app.excerpt.protocol import MAX_EXCERPT_BYTES, build_package
from app.listening.entitlement import read_fixed_bytes
from app.listening.sessions import get_session
from app.recordings.storage import BusinessError, require_identifier, transaction


def initialize_excerpt_schema(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS excerpt_issues (
            request_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            revision_id TEXT NOT NULL,
            start INTEGER NOT NULL,
            end INTEGER NOT NULL,
            excerpt_id TEXT NOT NULL UNIQUE,
            response TEXT NOT NULL
        )
    ''')
    db.execute('''
        CREATE INDEX IF NOT EXISTS excerpt_issues_session_order
        ON excerpt_issues(session_id)
    ''')


def list_session_excerpts(db, session_id):
    """按签出顺序返回闭听清单所需的摘样号与原区间，每次签出一条。"""
    rows = db.execute(
        'SELECT excerpt_id, start, end FROM excerpt_issues '
        'WHERE session_id = ? ORDER BY rowid',
        (session_id,),
    ).fetchall()
    return [
        {'excerpt_id': row['excerpt_id'], 'start': row['start'], 'end': row['end']}
        for row in rows
    ]


def _stored_response(row):
    return json.loads(row['response'])


def _valid_window_shape(start, end):
    return (
        type(start) is int and type(end) is int
        and 0 <= start < end
        and end - start <= MAX_EXCERPT_BYTES
    )


def issue_excerpt(public, source, key, request_id, session_id, start, end,
                  checkpoint=None):
    require_identifier(request_id, 'invalid_request_id')
    require_identifier(session_id, 'invalid_session_id')
    if not _valid_window_shape(start, end):
        raise BusinessError(400, 'invalid_range')

    # 同号同参一律复领原响应（含原包），即使听程已闭听或服务重启。
    with transaction(public) as db:
        existing = db.execute(
            'SELECT response, session_id, start, end FROM excerpt_issues '
            'WHERE request_id = ?',
            (request_id,),
        ).fetchone()
        if existing is not None:
            if (existing['session_id'] != session_id
                    or existing['start'] != start or existing['end'] != end):
                raise BusinessError(409, 'request_mismatch')
            return _stored_response(existing)

    with transaction(public, write=False) as db:
        session = get_session(db, session_id)
    if session is None:
        raise BusinessError(404, 'unknown_session')
    if session['closed']:
        raise BusinessError(409, 'session_closed')
    total = session['total']
    if start > total or end > total:
        raise BusinessError(400, 'invalid_range')

    # 与 /range 同一条固定试听字节路径，保证摘样字节就是在办听程原音。
    audition = read_fixed_bytes(public, source, session)
    if len(audition) != total:
        raise RuntimeError('fixed audition length does not match session total')
    window_audio = audition[start:end]

    # 闭听竞态屏障：闸门在字节备好、落账之前；闭听先提交则下方落账复检拒签。
    if checkpoint is not None:
        checkpoint('before_excerpt_commit', request_id)

    excerpt_id = uuid4().hex
    package = build_package(
        key=key,
        excerpt_id=excerpt_id,
        request_id=request_id,
        revision_id=session['revision_id'],
        start=start,
        end=end,
        audio=window_audio,
        clips=session['provenance'],
    )
    response = {
        'excerpt_id': excerpt_id,
        'revision_id': session['revision_id'],
        'start': start,
        'end': end,
        'package': package,
    }

    with transaction(public) as db:
        raced = db.execute(
            'SELECT response, session_id, start, end FROM excerpt_issues '
            'WHERE request_id = ?',
            (request_id,),
        ).fetchone()
        if raced is not None:
            if (raced['session_id'] != session_id
                    or raced['start'] != start or raced['end'] != end):
                raise BusinessError(409, 'request_mismatch')
            return _stored_response(raced)
        current = db.execute(
            'SELECT closed FROM sessions WHERE session_id = ?',
            (session_id,),
        ).fetchone()
        if current is None:
            raise BusinessError(404, 'unknown_session')
        if current['closed']:
            raise BusinessError(409, 'session_closed')
        db.execute(
            'INSERT INTO excerpt_issues '
            '(request_id, session_id, revision_id, start, end, excerpt_id, response) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (
                request_id, session_id, session['revision_id'],
                start, end, excerpt_id,
                json.dumps(response, separators=(',', ':')),
            ),
        )
    return response
