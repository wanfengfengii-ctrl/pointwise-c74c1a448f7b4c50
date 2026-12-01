from app.editing.proof import get_proof
from app.editing.revisions import freeze_revision
from app.programming.availability import check_source_set
from app.programming.dependencies import record_revision_sources
from app.programming.schedule import set_current_revision
from app.recordings.storage import BusinessError, require_identifier, source_transaction, transaction


def publish(public, source, programme, proof_id):
    require_identifier(programme, 'invalid_programme')
    require_identifier(proof_id, 'invalid_proof_id')
    # Use the same source ordering as admission while committing the current pointer.
    with source_transaction(source) as assets:
        with transaction(public) as db:
            proof = get_proof(db, proof_id)
            if proof is None:
                raise BusinessError(404, 'unknown_proof')
            source_ids = sorted({clip['source_id'] for clip in proof['provenance']})
            if check_source_set(assets, source_ids) != 'available':
                raise BusinessError(409, 'source_unavailable')
            edition = freeze_revision(db, proof)
            record_revision_sources(db, edition['revision_id'], edition['provenance'])
            set_current_revision(db, programme, edition['revision_id'])
    return {'programme': programme, **edition}
