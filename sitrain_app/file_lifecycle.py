"""Recoverable removal of one project file; no filesystem deletion."""
from __future__ import annotations

import json
from contextlib import contextmanager

from fastapi import HTTPException

from . import db
from .pipeline import _project_queue_lock, schedule_project_translation
from .review_versions import serialized


@contextmanager
def _sync_idle():
    from .sync import _mapping_lock
    if not _mapping_lock.acquire(blocking=False):
        raise HTTPException(409, "正在处理图片对应或生成同步 Word，请完成后再删除或恢复文件")
    try:
        yield
    finally:
        _mapping_lock.release()


def _owned_file(conn, project_id, file_id):
    row = conn.execute("SELECT * FROM files WHERE id=? AND project_id=?", (file_id, project_id)).fetchone()
    if row is None:
        raise HTTPException(404, "文件不存在或不属于此教材项目")
    return dict(row)


@serialized
def trash_file(project_id: str, file_id: str) -> dict:
    with _sync_idle(), _project_queue_lock, db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        file = _owned_file(conn, project_id, file_id)
        if file["status"] == "deleted":
            return {"id": file_id, "deleted": True}
        busy = conn.execute("SELECT id FROM tasks WHERE file_id=? AND status IN ('queued','running') LIMIT 1", (file_id,)).fetchone()
        if file["status"] == "preflight" or busy:
            raise HTTPException(409, "此文件正在整理、排队或翻译，请等待当前处理完成后再删除")
        chapter = conn.execute("SELECT name,position FROM chapters WHERE id=?", (file["chapter_id"],)).fetchone()
        mappings = [dict(row) for row in conn.execute("SELECT * FROM ppt_word_mappings WHERE word_file_id=? OR ppt_file_id=?", (file_id, file_id))]
        batches = [dict(row) for row in conn.execute("SELECT * FROM mapping_batches WHERE word_file_id=? OR ppt_file_id=?", (file_id, file_id))]
        related = json.dumps({"mappings": mappings, "batches": batches}, ensure_ascii=False)
        now = db.utcnow()
        conn.execute("INSERT OR REPLACE INTO file_trash VALUES(?,?,?,?,?,?)", (file_id, file["status"], chapter["name"] if chapter else "恢复的教材", chapter["position"] if chapter else 0, related, now))
        conn.execute("DELETE FROM ppt_word_mappings WHERE word_file_id=? OR ppt_file_id=?", (file_id, file_id))
        conn.execute("DELETE FROM mapping_batches WHERE word_file_id=? OR ppt_file_id=?", (file_id, file_id))
        conn.execute("UPDATE files SET status='deleted',updated_at=? WHERE id=?", (now, file_id))
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now, project_id))
    schedule_project_translation(project_id)
    return {"id": file_id, "deleted": True}


def _restore_mappings(conn, related):
    # Restore decisions only when the same two files remain the selected pair.
    # A newly uploaded replacement must never inherit a previous file's mapping.
    for batch in related.get("batches", []):
        files = [dict(row) for row in conn.execute("SELECT * FROM files WHERE chapter_id=? AND status<>'deleted' ORDER BY created_at,id", (batch["chapter_id"],))]
        word = next((f for f in files if f["kind"] == "word"), None)
        ppt = next((f for f in files if f["kind"] == "powerpoint"), None)
        if not word or not ppt or word["id"] != batch["word_file_id"] or ppt["id"] != batch["ppt_file_id"]:
            continue
        if conn.execute("SELECT id FROM ppt_word_mappings WHERE chapter_id=? LIMIT 1", (batch["chapter_id"],)).fetchone():
            continue
        conn.execute("INSERT OR IGNORE INTO mapping_batches VALUES(?,?,?,?,?,?)", tuple(batch[k] for k in ("chapter_id", "ppt_file_id", "word_file_id", "source_signature", "initial_pending", "created_at")))
        for mapping in related.get("mappings", []):
            if mapping["chapter_id"] == batch["chapter_id"]:
                keys = ("id", "chapter_id", "ppt_file_id", "word_file_id", "slide_number", "media_part", "confidence", "confirmed", "candidates_json", "decision", "updated_at")
                conn.execute("INSERT OR IGNORE INTO ppt_word_mappings VALUES(?,?,?,?,?,?,?,?,?,?,?)", tuple(mapping[k] for k in keys))


@serialized
def restore_file(project_id: str, file_id: str) -> dict:
    with _sync_idle(), _project_queue_lock, db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        file = _owned_file(conn, project_id, file_id)
        if file["status"] != "deleted":
            return {"id": file_id, "restored": True}
        trash = conn.execute("SELECT * FROM file_trash WHERE file_id=?", (file_id,)).fetchone()
        if trash is None:
            raise HTTPException(409, "未找到可恢复记录")
        duplicate = conn.execute("SELECT id FROM files WHERE project_id=? AND original_name=? AND status<>'deleted' LIMIT 1", (project_id, file["original_name"])).fetchone()
        if duplicate:
            raise HTTPException(409, "项目中已有同名文件，请先核对并删除不需要的版本，再恢复旧文件")
        chapter = conn.execute("SELECT id FROM chapters WHERE id=? AND project_id=?", (file["chapter_id"], project_id)).fetchone()
        now = db.utcnow()
        chapter_id = file["chapter_id"]
        if chapter is None:
            chapter_id = db.new_id()
            position = conn.execute("SELECT COALESCE(MAX(position),-1)+1 FROM chapters WHERE project_id=?", (project_id,)).fetchone()[0]
            conn.execute("INSERT INTO chapters VALUES(?,?,?,?,?,?)", (chapter_id, project_id, trash["chapter_name"], position, now, now))
        conn.execute("UPDATE files SET chapter_id=?,status=?,updated_at=? WHERE id=?", (chapter_id, trash["previous_status"], now, file_id))
        snapshots = conn.execute("SELECT t.related_json FROM file_trash t JOIN files f ON f.id=t.file_id WHERE f.project_id=? AND f.status<>'deleted'", (project_id,)).fetchall()
        for snapshot in snapshots:
            _restore_mappings(conn, json.loads(snapshot["related_json"]))
        # Ready files restored into a completed project need a visible Start action.
        conn.execute("UPDATE projects SET updated_at=?,workflow_status=CASE WHEN workflow_status='completed' AND ?='ready' THEN 'waiting_start' ELSE workflow_status END WHERE id=?", (now, trash["previous_status"], project_id))
    schedule_project_translation(project_id)
    return {"id": file_id, "restored": True}
