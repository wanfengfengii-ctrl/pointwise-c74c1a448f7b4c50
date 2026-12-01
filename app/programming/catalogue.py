from app.editing.revisions import get_revision
from app.programming.availability import resolve_listing_availability
from app.programming.schedule import get_current_listing, list_current_listings
from app.recordings.storage import BusinessError, require_identifier, source_transaction, transaction


def _item(db, listing):
    edition = get_revision(db, listing['revision_id'])
    return {'programme': listing['programme'], 'revision_id': edition['revision_id'], 'total': edition['total']}


def catalogue(public, source, programme=None):
    if programme is not None:
        require_identifier(programme, 'invalid_programme')
    with source_transaction(source, write=False) as assets:
        with transaction(public, write=False) as db:
            if programme is not None:
                listing = get_current_listing(db, programme)
                if listing is None:
                    raise BusinessError(404, 'unknown_programme')
                if resolve_listing_availability(db, assets, listing) != 'available':
                    raise BusinessError(404, 'programme_unavailable')
                return {'item': _item(db, listing)}
            return {'items': [
                _item(db, listing) for listing in list_current_listings(db)
                if resolve_listing_availability(db, assets, listing) == 'available'
            ]}
