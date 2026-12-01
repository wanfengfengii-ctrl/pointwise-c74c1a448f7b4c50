from app.archive.receipts import get_first_receipt, store_first_receipt
from app.listening.entitlement import reconcile_source_obligation
from app.programming.availability import apply_source_removal
from app.recordings.clearance import list_source_obligations, settle_open_obligation
from app.recordings.storage import (
    BusinessError, delete_payload, get_source, payload_exists, require_identifier,
    set_source_state, source_transaction, transaction,
)


def initialize_withdrawal_schema(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS withdrawals (
            request_id TEXT PRIMARY KEY,
            source_id TEXT NOT NULL UNIQUE REFERENCES sources(source_id),
            state TEXT NOT NULL CHECK (state IN ('pending', 'cleared'))
        )
    ''')


def _get_withdrawal(db, request_id):
    return db.execute('SELECT * FROM withdrawals WHERE request_id = ?', (request_id,)).fetchone()


def read_withdrawal_status(source, request_id):
    with source_transaction(source, write=False) as db:
        row = _get_withdrawal(db, request_id)
        if row is None:
            return None
        return dict(row) | {'payload_present': payload_exists(db, row['source_id'])}


def _pending(request_id):
    return 202, {'status': 'pending', 'request_id': request_id}


def withdraw(public, source, request_id, source_id, checkpoint):
    require_identifier(request_id, 'invalid_request_id')
    require_identifier(source_id, 'invalid_source_id')
    with source_transaction(source) as db:
        existing = _get_withdrawal(db, request_id)
        if existing is not None:
            if existing['source_id'] != source_id:
                raise BusinessError(409, 'request_mismatch')
        else:
            instance = get_source(db, source_id)
            if instance is None:
                raise BusinessError(404, 'unknown_source')
            if instance['state'] != 'available':
                raise BusinessError(409, 'withdrawal_conflict')
            set_source_state(db, source_id, 'available', 'withdrawing')
            db.execute("INSERT INTO withdrawals VALUES (?, ?, 'pending')", (request_id, source_id))

    if existing is None and checkpoint('after_withdraw_reserve', request_id):
        return _pending(request_id)
    return reconcile_withdrawal(public, source, request_id, checkpoint)


def reconcile_withdrawal(public, source, request_id, checkpoint):
    with source_transaction(source, write=False) as db:
        withdrawal = _get_withdrawal(db, request_id)
        if withdrawal is None:
            raise BusinessError(404, 'unknown_request')
        source_id = withdrawal['source_id']
        obligations = list_source_obligations(db, source_id)

    for obligation in obligations:
        open_id = obligation['request_id']
        if not reconcile_source_obligation(public, source, open_id, obligation['revision_id'], checkpoint):
            return _pending(request_id)
        with source_transaction(source) as db:
            settle_open_obligation(db, open_id, source_id)

    newly_cleared = False
    with source_transaction(source) as db:
        if _get_withdrawal(db, request_id)['state'] == 'pending':
            if list_source_obligations(db, source_id):
                return _pending(request_id)
            if not delete_payload(db, source_id):
                return _pending(request_id)
            set_source_state(db, source_id, 'withdrawing', 'cleared')
            db.execute("UPDATE withdrawals SET state = 'cleared' WHERE request_id = ?", (request_id,))
            newly_cleared = True

    if newly_cleared and checkpoint('after_source_clear', request_id):
        return _pending(request_id)
    confirmed = read_withdrawal_status(source, request_id)
    if confirmed['state'] != 'cleared' or confirmed['payload_present']:
        return _pending(request_id)

    with transaction(public) as db:
        receipt = get_first_receipt(db, 'withdraw', request_id)
        if receipt is None:
            apply_source_removal(db, source_id)
            receipt = {'kind': 'withdraw', 'request_id': request_id, 'source_id': source_id, 'cleared': True}
            store_first_receipt(db, 'withdraw', request_id, receipt)
    return 200, {'status': 'withdrawn', 'receipt': receipt}
