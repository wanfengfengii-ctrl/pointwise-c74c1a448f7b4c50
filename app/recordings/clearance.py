from app.recordings.storage import get_source, payload_exists, source_transaction


def initialize_clearance_schema(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS open_decisions (
            request_id TEXT PRIMARY KEY,
            revision_id TEXT NOT NULL,
            outcome TEXT NOT NULL CHECK (outcome IN ('approved', 'rejected')),
            error TEXT
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS open_holds (
            request_id TEXT NOT NULL REFERENCES open_decisions(request_id),
            source_id TEXT NOT NULL REFERENCES sources(source_id),
            settled INTEGER NOT NULL DEFAULT 0 CHECK (settled IN (0, 1)),
            PRIMARY KEY (request_id, source_id)
        )
    ''')
    db.execute('CREATE INDEX IF NOT EXISTS open_holds_by_source ON open_holds(source_id, settled, request_id)')


def read_open_decision(db, request_id):
    return db.execute('SELECT * FROM open_decisions WHERE request_id = ?', (request_id,)).fetchone()


def decide_open(source, request_id, revision_id, source_ids, is_current):
    with source_transaction(source) as db:
        existing = read_open_decision(db, request_id)
        if existing is not None:
            if existing['revision_id'] != revision_id:
                raise RuntimeError('source decision bound to a different revision')
            return existing['outcome'], existing['error']

        error = None
        instances = [get_source(db, source_id) for source_id in source_ids]
        if not is_current():
            error = 'revision_unavailable'
        elif any(row is None or row['state'] == 'cleared' for row in instances):
            error = 'source_unavailable'
        elif any(row['state'] == 'withdrawing' for row in instances):
            return 'pending', None
        elif not all(payload_exists(db, source_id) for source_id in source_ids):
            return 'pending', None

        outcome = 'approved' if error is None else 'rejected'
        db.execute(
            'INSERT INTO open_decisions VALUES (?, ?, ?, ?)',
            (request_id, revision_id, outcome, error),
        )
        if outcome == 'approved':
            db.executemany(
                'INSERT INTO open_holds(request_id, source_id) VALUES (?, ?)',
                ((request_id, source_id) for source_id in source_ids),
            )
        return outcome, error


def list_source_obligations(db, source_id):
    return db.execute('''
        SELECT h.request_id, d.revision_id
        FROM open_holds AS h JOIN open_decisions AS d USING (request_id)
        WHERE h.source_id = ? AND h.settled = 0
        ORDER BY h.request_id
    ''', (source_id,)).fetchall()


def settle_open_obligation(db, request_id, source_id):
    db.execute(
        'UPDATE open_holds SET settled = 1 WHERE request_id = ? AND source_id = ?',
        (request_id, source_id),
    )


def has_source_hold(db, request_id, source_id):
    return db.execute('''
        SELECT 1 FROM open_holds WHERE request_id = ? AND source_id = ? AND settled = 0
    ''', (request_id, source_id)).fetchone() is not None
