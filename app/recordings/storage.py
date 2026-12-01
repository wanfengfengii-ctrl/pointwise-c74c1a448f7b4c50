import sqlite3
from contextlib import closing, contextmanager


class BusinessError(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status
        self.code = code


def require_identifier(value, code):
    if not isinstance(value, str) or not 1 <= len(value) <= 128 or value.strip() != value:
        raise BusinessError(400, code)
    try:
        value.encode('utf-8')
    except UnicodeEncodeError as exc:
        raise BusinessError(400, code) from exc
    return value


@contextmanager
def transaction(path, *, write=True):
    with closing(sqlite3.connect(path, timeout=10, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        with db:
            yield db


def source_transaction(path, *, write=True):
    return transaction(path, write=write)


def initialize_source_schema(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS sources (
            source_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            length INTEGER NOT NULL CHECK (length > 0),
            state TEXT NOT NULL CHECK (state IN ('available', 'withdrawing', 'cleared'))
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS source_payloads (
            source_id TEXT PRIMARY KEY REFERENCES sources(source_id),
            payload BLOB NOT NULL
        )
    ''')


def insert_source(db, source_id, title, audio):
    db.execute(
        "INSERT INTO sources VALUES (?, ?, ?, 'available')",
        (source_id, title, len(audio)),
    )
    db.execute('INSERT INTO source_payloads VALUES (?, ?)', (source_id, audio))


def get_source(db, source_id):
    return db.execute('SELECT * FROM sources WHERE source_id = ?', (source_id,)).fetchone()


def read_payload(db, source_id):
    row = db.execute('SELECT payload FROM source_payloads WHERE source_id = ?', (source_id,)).fetchone()
    return row['payload'] if row is not None else None


def payload_exists(db, source_id):
    return db.execute('SELECT 1 FROM source_payloads WHERE source_id = ?', (source_id,)).fetchone() is not None


def delete_payload(db, source_id):
    return db.execute('DELETE FROM source_payloads WHERE source_id = ?', (source_id,)).rowcount == 1


def set_source_state(db, source_id, old_state, new_state):
    result = db.execute(
        'UPDATE sources SET state = ? WHERE source_id = ? AND state = ?',
        (new_state, source_id, old_state),
    )
    if result.rowcount != 1:
        raise RuntimeError('unexpected source state')


def source_status(path, source_id):
    require_identifier(source_id, 'invalid_source_id')
    with source_transaction(path, write=False) as db:
        source = get_source(db, source_id)
        if source is None:
            raise BusinessError(404, 'unknown_source')
        return dict(source) | {'payload_present': payload_exists(db, source_id)}
