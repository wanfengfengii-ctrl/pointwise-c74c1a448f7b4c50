from app.archive.provenance import seal_provenance
from app.archive.receipts import get_first_receipt, store_first_receipt
from app.editing.revisions import get_revision
from app.listening.sessions import activate_session, get_open_request, reject_open_request, reserve_request
from app.programming.dependencies import list_revision_sources
from app.programming.schedule import find_current_by_revision
from app.recordings.clearance import decide_open
from app.recordings.storage import BusinessError, require_identifier, transaction


def _pending(request_id):
    return 202, {'status': 'pending', 'request_id': request_id}


def _recorded_outcome(db, request):
    if request['status'] == 'opened':
        receipt = get_first_receipt(db, 'open', request['request_id'])
        return 200, {'status': 'opened', 'receipt': receipt}
    if request['status'] == 'rejected':
        raise BusinessError(request['error_status'], request['error'])
    return None


def open_listening(public, source, request_id, revision_id, checkpoint):
    require_identifier(request_id, 'invalid_request_id')
    require_identifier(revision_id, 'invalid_revision_id')
    with transaction(public) as db:
        request = reserve_request(db, request_id, revision_id)
        if request['revision_id'] != revision_id:
            raise BusinessError(409, 'request_mismatch')
    return reconcile_open(public, source, request_id, checkpoint)


def _is_current(public, revision_id):
    with transaction(public, write=False) as db:
        listing = find_current_by_revision(db, revision_id)
        return listing is not None and bool(listing['enabled'])


def reconcile_open(public, source, request_id, checkpoint):
    with transaction(public, write=False) as db:
        request = get_open_request(db, request_id)
        if request is None:
            raise BusinessError(404, 'unknown_request')
        recorded = _recorded_outcome(db, request)
        if recorded is not None:
            return recorded
        revision_id = request['revision_id']
        edition = get_revision(db, revision_id)
        source_ids = list_revision_sources(db, revision_id)

    if checkpoint('before_open_decision', request_id):
        return _pending(request_id)
    if edition is None:
        outcome, error, status = 'rejected', 'unknown_revision', 404
    else:
        outcome, error = decide_open(source, request_id, revision_id, source_ids, lambda: _is_current(public, revision_id))
        status = 409
    if outcome == 'pending' or checkpoint('after_open_decision', request_id):
        return _pending(request_id)

    with transaction(public) as db:
        current = get_open_request(db, request_id)
        recorded = _recorded_outcome(db, current)
        if recorded is not None:
            return recorded
        if outcome == 'rejected':
            reject_open_request(db, request_id, status, error)
        else:
            session_id = activate_session(db, request_id)
            receipt = {
                'kind': 'open', 'request_id': request_id, 'session_id': session_id,
                'revision_id': revision_id, 'total': edition['total'],
            }
            seal_provenance(db, request_id, revision_id, edition['provenance'])
            store_first_receipt(db, 'open', request_id, receipt)
    if outcome == 'rejected':
        raise BusinessError(status, error)
    return 200, {'status': 'opened', 'receipt': receipt}
