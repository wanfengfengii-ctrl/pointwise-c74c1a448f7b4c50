from app.archive.provenance import get_provenance
from app.archive.receipts import get_first_receipt
from app.archive.shift_log import get_closed_session
from app.listening.sessions import get_open_request
from app.recordings.storage import BusinessError, require_identifier, transaction
from app.recordings.withdrawals import read_withdrawal_status


def _open_result(db, request_id):
    request = get_open_request(db, request_id)
    if request is None:
        return None
    if request['status'] == 'pending':
        return 202, {'status': 'pending', 'request_id': request_id}
    if request['status'] == 'rejected':
        return 200, {'status': 'rejected', 'request_id': request_id, 'error': request['error']}
    result = {
        'status': 'opened',
        'receipt': get_first_receipt(db, 'open', request_id),
        'provenance': get_provenance(db, request_id)['provenance'],
    }
    handover = get_closed_session(db, request['session_id'])
    if handover is not None:
        result['handover'] = handover
    return 200, result


def _withdrawal_result(source, request_id, receipt):
    if receipt is not None:
        return 200, {'status': 'withdrawn', 'receipt': receipt}
    if read_withdrawal_status(source, request_id) is not None:
        return 202, {'status': 'pending', 'request_id': request_id}
    return None


def lookup(public, source, request_id, kind=None):
    require_identifier(request_id, 'invalid_request_id')
    if kind not in (None, 'open', 'withdraw'):
        raise BusinessError(400, 'invalid_kind')
    with transaction(public, write=False) as db:
        opened = _open_result(db, request_id) if kind in (None, 'open') else None
        withdrawal_receipt = get_first_receipt(db, 'withdraw', request_id) if kind in (None, 'withdraw') else None
    withdrawn = _withdrawal_result(source, request_id, withdrawal_receipt) if kind in (None, 'withdraw') else None
    if opened is not None and withdrawn is not None:
        raise BusinessError(409, 'ambiguous_request')
    result = opened if opened is not None else withdrawn
    if result is None:
        raise BusinessError(404, 'unknown_request')
    return result
