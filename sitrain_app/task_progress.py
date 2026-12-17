"""Durable progress estimates, excluding queue time and provider cooldowns."""
import re
import time

from . import db


def start(task_id):
    db.execute("INSERT OR REPLACE INTO task_progress(task_id,started_at,sampled_at) VALUES(?,?,?)",
               (task_id, db.utcnow(), time.time()))


def sample(task_id, *, done=None, total=None, stage='translating', waiting=0):
    now = time.time()
    with db.connect() as conn:
        row = conn.execute('SELECT * FROM task_progress WHERE task_id=?', (task_id,)).fetchone()
        if not row:
            return
        paused = max(0, min(now, row['waiting_until']) - row['sampled_at'])
        active = row['active_seconds'] + max(0, now - row['sampled_at'] - paused)
        conn.execute('UPDATE task_progress SET sampled_at=?,active_seconds=?,done=?,total=?,stage=?,waiting_until=? WHERE task_id=?',
                     (now, active, row['done'] if done is None else done, row['total'] if total is None else total,
                      stage, now + waiting if waiting else 0, task_id))


def wait(task_id, message):
    match = re.search(r'(\d+)\s*秒', message)
    sample(task_id, stage='waiting', waiting=int(match[1]) if match else 5)


def describe(task):
    row = db.row('SELECT * FROM task_progress WHERE task_id=?', (task['id'],))
    percent = max(0, min(100, round(float(task.get('progress') or 0) * 100)))
    result = {'percent': percent, 'stage': 'queued' if task['status'] == 'queued' else 'preparing',
              'done': 0, 'total': 0, 'eta_seconds': None, 'detail': task.get('detail') or ''}
    if not row or task['status'] == 'queued':
        return result
    result.update(stage=row['stage'], done=row['done'], total=row['total'], started_at=row['started_at'])
    if row['stage'] == 'waiting':
        result['wait_seconds'] = max(0, round(row['waiting_until'] - time.time()))
    elif row['stage'] == 'translating' and 0 < row['done'] < row['total'] and row['active_seconds'] >= 2:
        result['eta_seconds'] = round(row['active_seconds'] / row['done'] * (row['total'] - row['done']))
    if task['status'] == 'completed':
        result.update(percent=100, stage='completed', eta_seconds=0)
    return result


def for_file(file_id):
    task = db.row("SELECT * FROM tasks WHERE file_id=? AND task_type='translate' AND status IN ('queued','running') ORDER BY updated_at DESC LIMIT 1", (file_id,))
    return describe(task) if task else None
