from app.editing.assembly import assemble_held_preview
from app.editing.drafts import validate_draft
from app.listening.sessions import get_open_request, get_session, set_independent_content
from app.recordings.clearance import read_open_decision
from app.recordings.storage import BusinessError, source_transaction, transaction


def _read_content(public, source, session):
    if session['closed']:
        raise BusinessError(409, 'session_closed')
    if session['content'] is not None:
        return session['content'], True

    request_id = session['request_id']
    with source_transaction(source, write=False) as assets:
        # Establish the source snapshot before checking public content again. If public
        # still has no copy, this snapshot precedes any later release of its holds.
        decision = read_open_decision(assets, request_id)
        with transaction(public, write=False) as db:
            latest = get_session(db, session['session_id'])
        if latest['closed']:
            raise BusinessError(409, 'session_closed')
        if latest['content'] is not None:
            return latest['content'], True
        if decision is None or decision['outcome'] != 'approved' or decision['revision_id'] != latest['revision_id']:
            raise RuntimeError('fixed session lacks its recorded source decision')
        content = assemble_held_preview(assets, request_id, validate_draft(latest['provenance']))
    if len(content) != session['total']:
        raise RuntimeError('fixed preview does not match the recorded length')
    return content, False


def read_fixed_bytes(public, source, session):
    content, _ = _read_content(public, source, session)
    return content


def handoff_content(public, source, session, checkpoint):
    try:
        content, independent = _read_content(public, source, session)
    except BusinessError as exc:
        if exc.code == 'session_closed':
            return True
        raise
    if independent:
        return True

    request_id = session['request_id']
    if checkpoint('before_content_commit', request_id):
        return False
    with transaction(public) as db:
        written = set_independent_content(db, session['session_id'], content)
    if written and checkpoint('after_content_commit', request_id):
        return False
    return True


def reconcile_source_obligation(public, source, request_id, revision_id, checkpoint):
    with transaction(public, write=False) as db:
        request = get_open_request(db, request_id)
        if request is None or request['status'] != 'opened' or request['revision_id'] != revision_id:
            return False
        session = get_session(db, request['session_id'])
    return handoff_content(public, source, session, checkpoint)
