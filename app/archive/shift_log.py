import json


def initialize_shift_schema(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS closed_sessions (
            session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
            handover TEXT NOT NULL
        )
    ''')


def append_closed_session(db, session_id, handover):
    db.execute('INSERT INTO closed_sessions VALUES (?, ?)', (session_id, json.dumps(handover)))


def get_closed_session(db, session_id):
    row = db.execute('SELECT handover FROM closed_sessions WHERE session_id = ?', (session_id,)).fetchone()
    return json.loads(row['handover']) if row is not None else None
