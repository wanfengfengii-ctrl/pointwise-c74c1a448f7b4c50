from app.listening.entitlement import read_fixed_bytes
from app.listening.sessions import get_session
from app.recordings.storage import BusinessError, require_identifier, transaction


def read_range(public, source, session_id, start, end):
    require_identifier(session_id, 'invalid_session_id')
    with transaction(public, write=False) as db:
        session = get_session(db, session_id)
    if session is None:
        raise BusinessError(404, 'unknown_session')
    if session['closed']:
        raise BusinessError(409, 'session_closed')
    total = session['total']
    if type(start) is not int or type(end) is not int or not 0 <= start <= end <= total:
        raise BusinessError(400, 'invalid_range')
    content = read_fixed_bytes(public, source, session)
    return {'session_id': session_id, 'start': start, 'end': end, 'audio_b64': content[start:end], 'total': total}
