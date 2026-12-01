import json
from uuid import uuid4


def initialize_revision_schema(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS revisions (
            revision_id TEXT PRIMARY KEY,
            proof_id TEXT NOT NULL REFERENCES proofs(proof_id),
            provenance TEXT NOT NULL,
            total INTEGER NOT NULL CHECK (total > 0)
        )
    ''')


def freeze_revision(db, proof):
    revision_id = uuid4().hex
    db.execute('INSERT INTO revisions VALUES (?, ?, ?, ?)', (
        revision_id, proof['proof_id'], json.dumps(proof['provenance']), proof['total'],
    ))
    return {'revision_id': revision_id, 'total': proof['total'], 'provenance': proof['provenance']}


def get_revision(db, revision_id):
    row = db.execute('SELECT * FROM revisions WHERE revision_id = ?', (revision_id,)).fetchone()
    if row is None:
        return None
    return dict(row) | {'provenance': json.loads(row['provenance'])}
