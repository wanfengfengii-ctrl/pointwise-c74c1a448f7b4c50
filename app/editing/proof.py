import json
from uuid import uuid4

from app.editing.assembly import assemble_preview
from app.editing.drafts import validate_draft
from app.recordings.storage import source_transaction, transaction


def initialize_proof_schema(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS proofs (
            proof_id TEXT PRIMARY KEY,
            provenance TEXT NOT NULL,
            total INTEGER NOT NULL CHECK (total > 0)
        )
    ''')


def proof(public, source, clips):
    ordered = validate_draft(clips)
    with source_transaction(source, write=False) as db:
        audio = assemble_preview(db, ordered)
    provenance = [clip.as_dict() for clip in ordered]
    proof_id = uuid4().hex
    with transaction(public) as db:
        db.execute('INSERT INTO proofs VALUES (?, ?, ?)', (proof_id, json.dumps(provenance), len(audio)))
    return {'proof_id': proof_id, 'audio_b64': audio, 'total': len(audio), 'provenance': provenance}


def get_proof(db, proof_id):
    row = db.execute('SELECT * FROM proofs WHERE proof_id = ?', (proof_id,)).fetchone()
    if row is None:
        return None
    return dict(row) | {'provenance': json.loads(row['provenance'])}
