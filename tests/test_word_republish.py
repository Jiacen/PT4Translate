import io
import json
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.shared import Inches, Pt
from fastapi.testclient import TestClient
from lxml import etree
from PIL import Image
from pptx import Presentation

from sitrain_app import db, main, pipeline, storage, sync
from sitrain_app.documents import extract_units
from sitrain_app.review_versions import current_version


def png(color):
    data = io.BytesIO()
    Image.new('RGB', (160, 90), color).save(data, format='PNG')
    return data.getvalue()


def contents(path):
    with zipfile.ZipFile(path) as package:
        root = etree.fromstring(package.read('word/document.xml'))
        return ''.join(root.xpath('//*[local-name()="t"]/text()')), package.read('word/media/image1.png')


@pytest.fixture
def word_client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'db.sqlite')
    monkeypatch.setattr(storage, 'STORAGE_ROOT', tmp_path / 'storage')
    monkeypatch.setattr(pipeline, 'prepare_preview_cache', lambda *_: None)
    with TestClient(main.app) as client:
        original = storage.file_dir('word') / 'original' / 'lesson.docx'
        original.parent.mkdir(parents=True, exist_ok=True)
        document = Document()
        run = document.add_paragraph().add_run('Start motor')
        run.bold = True
        run.font.size = Pt(18)
        document.add_paragraph('Safety stop')
        document.add_table(rows=1, cols=1).cell(0, 0).text = 'Parameter'
        document.add_picture(io.BytesIO(png('blue')), width=Inches(2))
        document.save(original)
        source_json, units = extract_units(original, storage.file_dir('word') / 'extract')
        now = db.utcnow()
        preflight = json.dumps({'source_json': str(source_json), 'pages': 1, 'images': 1})
        db.execute("""INSERT INTO files(id,original_name,extension,kind,mode,status,source_language,target_language,
                      preflight_json,created_at,updated_at) VALUES('word','lesson.docx','.docx','word','standalone',
                      'review','English','Chinese',?,?,?)""", (preflight, now, now))
        for unit in units:
            translated = {'Start motor': '启动电机', 'Safety stop': '安全停机', 'Parameter': '参数'}.get(unit['source_text'], unit['source_text'])
            db.execute("""INSERT INTO translation_units(id,file_id,stable_key,page,object_ref,unit_type,source_text,
                          machine_text,status,source_payload_json,updated_at) VALUES(?,'word',?,?,?,?,?,?,'confirmed',?,?)""",
                       ('u' + unit['stable_key'], unit['stable_key'], unit['page'], unit['object_ref'], unit['unit_type'],
                        unit['source_text'], translated, json.dumps(unit['source_payload']), now))
        pipeline.add_version('word', 'original', original)
        pipeline.refresh_machine_version('word')
        yield client, original, tmp_path


def publish(client):
    response = client.post('/api/files/word/publish')
    assert response.status_code == 200, response.text
    return db.row('SELECT * FROM file_versions WHERE id=?', (response.json()['version_id'],))


def patch(client, text, status='confirmed'):
    unit = db.row("SELECT * FROM translation_units WHERE file_id='word' AND source_text='Start motor'")
    response = client.patch('/api/units/' + unit['id'], json={'revision': unit['revision'], 'human_text': text, 'status': status})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize('mode', ['standalone', 'chapter'])
def test_word_reopen_edit_publish_repeatedly_preserves_all_previous_versions(word_client, mode):
    client, original, _ = word_client
    if mode == 'chapter':
        project = client.post('/api/projects', json={'name': 'Only Word'}).json()
        chapter = client.post(f"/api/projects/{project['id']}/chapters", json={'name': 'Lesson'}).json()
        db.execute("UPDATE files SET mode='chapter',project_id=?,chapter_id=? WHERE id='word'", (project['id'], chapter['id']))
    original_bytes = original.read_bytes()
    first = publish(client)
    saved = [(first['id'], Path(first['path']).read_bytes())]
    unit = db.row("SELECT * FROM translation_units WHERE file_id='word' AND source_text='Start motor'")
    blocked = client.patch('/api/units/' + unit['id'], json={'revision': unit['revision'], 'human_text': 'Unsaved', 'status': 'modified'})
    assert blocked.status_code == 409 and '继续校对' in blocked.text
    assert db.row('SELECT * FROM translation_units WHERE id=?', (unit['id'],))['revision'] == unit['revision']
    for number in (1, 2):
        opened = client.post('/api/files/word/reopen-review')
        assert opened.status_code == 200, opened.text
        assert current_version('word')['metadata']['word_text_review']
        count = db.scalar("SELECT COUNT(*) FROM file_versions WHERE file_id='word' AND version_type='review'")
        assert client.post('/api/files/word/reopen-review').json() == opened.json()
        assert db.scalar("SELECT COUNT(*) FROM file_versions WHERE file_id='word' AND version_type='review'") == count
        target = f'老师第{number}次修订：启动电机'
        patch(client, target, 'modified')
        assert target in contents(current_version('word')['path'])[0]
        patch(client, target)
        assert db.scalar("SELECT target FROM file_translation_memory WHERE file_id='word' AND source='Start motor'") == target
        version = publish(client)
        assert version['id'] not in {identifier for identifier, _ in saved}
        assert current_version('word')['id'] == version['id']
        assert target in contents(version['path'])[0]
        assert contents(version['path'])[1] == png('blue')
        assert Document(version['path']).paragraphs[0].runs[0].bold
        assert Document(version['path']).paragraphs[0].runs[0].font.size == Pt(18)
        saved.append((version['id'], Path(version['path']).read_bytes()))
        db.init_db()
        for identifier, data in saved:
            assert client.get(f'/api/versions/{identifier}/download').content == data
    assert original.read_bytes() == original_bytes


def test_publish_includes_saved_word_even_before_preview_refresh(word_client, monkeypatch):
    client, _, _ = word_client
    publish(client)
    assert client.post('/api/files/word/reopen-review').status_code == 200
    # Simulate the preview task not having run when the teacher clicks Publish.
    monkeypatch.setattr(main, 'refresh_machine_version', lambda *_: None)
    patch(client, '发布必须包含最新修改')
    assert '发布必须包含最新修改' not in contents(current_version('word')['path'])[0]
    version = publish(client)
    assert '发布必须包含最新修改' in contents(version['path'])[0]


def test_reopen_retains_text_saved_while_published_by_older_versions(word_client):
    client, _, _ = word_client
    old = publish(client)
    old_bytes = Path(old['path']).read_bytes()
    db.execute("UPDATE translation_units SET human_text='旧版已保存的新修改',status='modified',revision=revision+1 WHERE source_text='Start motor'")
    assert client.post('/api/files/word/reopen-review').status_code == 200
    assert '旧版已保存的新修改' in contents(current_version('word')['path'])[0]
    assert Path(old['path']).read_bytes() == old_bytes


def synchronized_word(word_client, confirmed=True):
    client, original, tmp_path = word_client
    project = client.post('/api/projects', json={'name': 'Paired'}).json()
    chapter = client.post(f"/api/projects/{project['id']}/chapters", json={'name': 'Lesson'}).json()
    cid = chapter['id']
    db.execute("UPDATE files SET mode='chapter',project_id=?,chapter_id=? WHERE id='word'", (project['id'], cid))
    now = db.utcnow()
    deck = Presentation()
    deck.slides.add_slide(deck.slide_layouts[6])
    ppt = tmp_path / 'lesson.pptx'
    deck.save(ppt)
    db.execute("""INSERT INTO files(id,project_id,chapter_id,original_name,extension,kind,mode,status,created_at,updated_at)
                  VALUES('ppt',?,?,'lesson.pptx','.pptx','powerpoint','chapter','published',?,?)""", (project['id'], cid, now, now))
    pipeline.add_version('ppt', 'original', ppt)
    ppt_id = pipeline.add_version('ppt', 'published', ppt)
    baseline = publish(client)
    db.execute("""INSERT INTO ppt_word_mappings(id,chapter_id,ppt_file_id,word_file_id,slide_number,media_part,
                  confidence,confirmed,decision,updated_at) VALUES('m',?,'ppt','word',1,'word/media/image1.png',1,1,'manual',?)""", (cid, now))
    mappings = db.rows('SELECT * FROM ppt_word_mappings WHERE chapter_id=?', (cid,))
    synced = tmp_path / 'synced.docx'
    with zipfile.ZipFile(baseline['path']) as before, zipfile.ZipFile(synced, 'w') as after:
        for info in before.infolist():
            after.writestr(info, png('red') if info.filename == 'word/media/image1.png' else before.read(info.filename))
    version_id = pipeline.add_version('word', 'sync_review', synced, {'ppt_sync': True, 'ppt_version': ppt_id,
                'word_base_version': baseline['id'], 'mapping_signature': sync.mapping_signature(mappings),
                'sync_review_confirmed': confirmed, 'changed_pages': [1]})
    return client, cid, synced, version_id, mappings


def test_synced_images_and_mapping_decisions_survive_edit_republish_and_resync(word_client, monkeypatch):
    client, cid, synced, old_id, mappings = synchronized_word(word_client)
    old_bytes = synced.read_bytes()
    assert current_version('word')['id'] == old_id
    assert client.post('/api/files/word/reopen-review').status_code == 200
    assert 'sync_review' not in client.get('/api/files/word').json()
    assert contents(current_version('word')['path'])[1] == png('red')
    patch(client, '同步图片后的正文修订')
    new = publish(client)
    assert contents(new['path'])[1] == png('red')
    assert '同步图片后的正文修订' in contents(new['path'])[0]
    assert current_version('word')['id'] == new['id']
    assert client.post('/api/files/word/sync-review/confirm').status_code == 409
    assert client.get(f'/api/chapters/{cid}/package').status_code == 409
    monkeypatch.setattr(sync, '_export_replacements', lambda *_: {'word/media/image1.png': png('green')})
    monkeypatch.setattr(sync, '_changed_word_pages', lambda *_: [1])
    applied = client.post(f'/api/chapters/{cid}/sync/apply')
    assert applied.status_code == 200, applied.text
    new_sync = db.row('SELECT * FROM file_versions WHERE id=?', (applied.json()['version_id'],))
    assert new_sync['metadata']['word_base_version'] == new['id']
    assert contents(new_sync['path'])[1] == png('green')
    assert '同步图片后的正文修订' in contents(new_sync['path'])[0]
    assert client.post('/api/files/word/reopen-review').status_code == 409  # Check the new synchronization first.
    assert client.post('/api/files/word/sync-review/confirm').status_code == 200
    assert current_version('word')['id'] == new_sync['id']
    package = client.get(f'/api/chapters/{cid}/package')
    assert package.status_code == 200, package.text
    with zipfile.ZipFile(io.BytesIO(package.content)) as delivered:
        word_name = next(name for name in delivered.namelist() if name.endswith('.docx'))
        assert delivered.read(word_name) == Path(new_sync['path']).read_bytes()
    assert db.rows('SELECT * FROM ppt_word_mappings WHERE chapter_id=?', (cid,)) == mappings
    assert synced.read_bytes() == old_bytes
    assert client.get(f'/api/versions/{old_id}/download').content == old_bytes
    # A subsequent edit supersedes only that particular synchronized version.
    assert client.post('/api/files/word/reopen-review').status_code == 200
    assert contents(current_version('word')['path'])[1] == png('green')


def test_unconfirmed_sync_and_active_jobs_cannot_be_reopened(word_client):
    client, _, _, _, _ = synchronized_word(word_client, confirmed=False)
    count = db.scalar("SELECT COUNT(*) FROM file_versions WHERE version_type='review'")
    assert client.post('/api/files/word/reopen-review').status_code == 409
    assert db.scalar("SELECT COUNT(*) FROM file_versions WHERE version_type='review'") == count
    assert db.scalar("SELECT status FROM files WHERE id='word'") == 'published'
    assert client.post('/api/files/word/sync-review/confirm').status_code == 200
    now = db.utcnow()
    db.execute("INSERT INTO tasks(id,file_id,task_type,status,idempotency_key,created_at,updated_at) VALUES('busy','word','sync','running','busy',?,?)", (now, now))
    assert client.post('/api/files/word/reopen-review').status_code == 409
