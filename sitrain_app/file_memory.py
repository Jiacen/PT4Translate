"""Confirmed wording is reusable only within its originating file."""
from . import db
from .terminology import normalize


def remember(file_id, source, target, unit_id, conn=None):
    if conn is None:
        with db.connect() as connection:
            return remember(file_id, source, target, unit_id, connection)
    conn.execute("""INSERT INTO file_translation_memory VALUES(?,?,?,?,?,?)
                    ON CONFLICT(file_id,source_norm) DO UPDATE SET source=excluded.source,
                    target=excluded.target,origin_unit_id=excluded.origin_unit_id,approved_at=excluded.approved_at""",
                 (file_id, normalize(source), source, target, unit_id, db.utcnow()))


def for_file(file_id):
    legacy = db.rows("""SELECT m.* FROM translation_memory m JOIN translation_units u ON u.id=m.origin_unit_id
                        WHERE u.file_id=? ORDER BY m.approved_at""", (file_id,))
    current = db.rows('SELECT * FROM file_translation_memory WHERE file_id=? ORDER BY approved_at', (file_id,))
    merged = {entry['source_norm']: entry for entry in legacy + current}
    return list(merged.values())[-100:]
