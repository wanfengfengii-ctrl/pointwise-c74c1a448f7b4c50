from app.archive.provenance import get_provenance
from app.archive.receipts import get_first_receipt
from app.archive.shift_log import append_closed_session, get_closed_session
from app.excerpt.store import list_session_excerpts
from app.listening.sessions import finish_session, get_session
from app.recordings.storage import BusinessError, require_identifier, transaction


def close_listening(public, session_id):
    require_identifier(session_id, 'invalid_session_id')
    with transaction(public) as db:
        session = get_session(db, session_id)
        if session is None:
            raise BusinessError(404, 'unknown_session')
        if session['closed']:
            handover = get_closed_session(db, session_id)
        else:
            request_id = session['request_id']
            handover = {
                'session_id': session_id,
                'revision_id': session['revision_id'],
                'receipt': get_first_receipt(db, 'open', request_id),
                'provenance': get_provenance(db, request_id)['provenance'],
            }
            # 办理过摘样的闭听件才附 excerpts；普通听程与旧闭听件保持原样。
            excerpts = list_session_excerpts(db, session_id)
            if excerpts:
                handover['excerpts'] = excerpts
            finish_session(db, session_id)
            append_closed_session(db, session_id, handover)
    return {'status': 'closed', 'handover': handover}
