import json


def initialize_provenance_schema(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS provenance (
            request_id TEXT PRIMARY KEY REFERENCES open_requests(request_id),
            revision_id TEXT NOT NULL REFERENCES revisions(revision_id),
            clips TEXT NOT NULL
        )
    ''')


def seal_provenance(db, request_id, revision_id, clips):
    db.execute('INSERT INTO provenance VALUES (?, ?, ?)', (request_id, revision_id, json.dumps(clips)))


def get_provenance(db, request_id):
    row = db.execute('SELECT * FROM provenance WHERE request_id = ?', (request_id,)).fetchone()
    return {'revision_id': row['revision_id'], 'provenance': json.loads(row['clips'])} if row is not None else None
