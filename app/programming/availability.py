from app.programming.dependencies import find_revisions_by_source, list_revision_sources
from app.programming.schedule import disable_current_revisions
from app.recordings.storage import get_source, payload_exists


def check_source_set(source_db, source_ids):
    pending = False
    for source_id in source_ids:
        source = get_source(source_db, source_id)
        if source is None or source['state'] == 'cleared':
            return 'unavailable'
        if source['state'] == 'withdrawing' or not payload_exists(source_db, source_id):
            pending = True
    return 'pending' if pending else 'available'


def resolve_listing_availability(public_db, source_db, listing):
    if not listing['enabled']:
        return 'unavailable'
    return check_source_set(source_db, list_revision_sources(public_db, listing['revision_id']))


def apply_source_removal(db, source_id):
    disable_current_revisions(db, find_revisions_by_source(db, source_id))
