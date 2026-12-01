from app.recordings.slices import read_held_slice, read_slice


def assemble_preview(db, clips):
    return b''.join(read_slice(db, clip) for clip in clips)


def assemble_held_preview(db, request_id, clips):
    return b''.join(read_held_slice(db, request_id, clip) for clip in clips)
