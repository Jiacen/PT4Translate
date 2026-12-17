import json

from fastapi.testclient import TestClient

from sitrain_app import db, main, storage, task_progress, pipeline


def test_eta_excludes_queue_and_rate_limit_wait_and_project_files_show_progress(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'db.sqlite')
    monkeypatch.setattr(storage, 'STORAGE_ROOT', tmp_path / 'storage')
    clock = [1000.]
    monkeypatch.setattr(task_progress.time, 'time', lambda: clock[0])
    with TestClient(main.app) as client:
        now = db.utcnow()
        db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES('p','Test',?,?)", (now, now))
        db.execute("INSERT INTO chapters(id,project_id,name,created_at,updated_at) VALUES('c','p','Test',?,?)", (now, now))
        db.execute("INSERT INTO files(id,project_id,chapter_id,original_name,extension,kind,mode,status,created_at,updated_at) VALUES('f','p','c','file.docx','.docx','word','chapter','ready',?,?)", (now, now))
        db.execute("INSERT INTO tasks(id,file_id,task_type,status,idempotency_key,created_at,updated_at) VALUES('t','f','translate','running','t','2000-01-01',?)", (now,))
        task_progress.start('t')
        clock[0] += 10
        task_progress.sample('t', done=2, total=10)
        task = db.row("SELECT * FROM tasks WHERE id='t'")
        assert task_progress.describe(task)['eta_seconds'] == 40
        task_progress.wait('t', '接口暂时受限，等待约 65 秒后自动重试')
        clock[0] += 65
        task_progress.sample('t', done=4, total=10)
        assert task_progress.describe(task)['eta_seconds'] == 15
        task_progress.wait('t', '正在按接口额度排队，约 20 秒后继续')
        assert task_progress.describe(task)['wait_seconds'] == 20
        detail = client.get('/api/projects/p').json()
        assert detail['chapters'][0]['files'][0]['translation_progress']['stage'] == 'waiting'
        assert client.get('/api/dashboard').json()['tasks'][0]['runtime']['stage'] == 'waiting'
        task_progress.sample('t', stage='building')
        assert task_progress.describe(task)['eta_seconds'] is None
        task['status'] = 'queued'
        assert task_progress.describe(task)['eta_seconds'] is None


def test_translation_task_stays_running_until_complete_file_is_ready(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'db.sqlite')
    monkeypatch.setattr(storage, 'STORAGE_ROOT', tmp_path / 'storage')
    with TestClient(main.app):
        now = db.utcnow()
        source = storage.file_dir('f') / 'input.txt'
        source.write_text('Motor\n', encoding='utf-8')
        db.execute("INSERT INTO files(id,original_name,extension,kind,mode,status,preflight_json,created_at,updated_at) VALUES('f','input.txt','.txt','text','standalone','ready','{}',?,?)", (now, now))
        pipeline.add_version('f', 'original', source)
        db.execute("INSERT INTO translation_units(id,file_id,stable_key,source_text,source_payload_json,updated_at) VALUES('u','f','1','Motor',?,?)", (json.dumps({'line': 0}), now))
        db.execute("INSERT INTO tasks(id,file_id,task_type,status,idempotency_key,created_at,updated_at) VALUES('t','f','translate','queued','t',?,?)", (now, now))
        db.execute("UPDATE providers SET protocol='mock' WHERE is_default=1")
        original = pipeline.refresh_machine_version
        def building(file_id):
            assert db.scalar("SELECT status FROM tasks WHERE id='t'") == 'running'
            assert db.scalar("SELECT status FROM files WHERE id='f'") == 'building'
            assert task_progress.describe(db.row("SELECT * FROM tasks WHERE id='t'"))['stage'] == 'building'
            return original(file_id)
        monkeypatch.setattr(pipeline, 'refresh_machine_version', building)
        pipeline.run_translation('t')
        assert db.scalar("SELECT status FROM tasks WHERE id='t'") == 'completed'
        assert db.scalar("SELECT status FROM files WHERE id='f'") == 'review'
        assert db.scalar("SELECT COUNT(*) FROM file_versions WHERE file_id='f' AND version_type='machine'") == 1
