import io
import json
import zipfile
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation

from sitrain_app import db, main, storage, sync
from sitrain_app.pipeline import add_version


def picture(size, color='blue'):
    stream = io.BytesIO()
    Image.new('RGB', size, color).save(stream, 'PNG')
    return stream.getvalue()


@pytest.fixture
def paired_file(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'db.sqlite')
    monkeypatch.setattr(storage, 'STORAGE_ROOT', tmp_path / 'storage')
    with TestClient(main.app) as client:
        now = db.utcnow()
        db.execute("INSERT INTO projects(id,name,workflow_status,created_at,updated_at) VALUES('p','Delivery','completed',?,?)", (now, now))
        db.execute("INSERT INTO chapters(id,project_id,name,created_at,updated_at) VALUES('c','p','Chapter',?,?)", (now, now))
        deck = Presentation(); deck.slides.add_slide(deck.slide_layouts[6])
        ppt = tmp_path / 'slides.pptx'; deck.save(ppt)
        def seed(size=None, corrupt=False, unknown=False):
            word = tmp_path / 'word.docx'
            doc = Document(); doc.add_paragraph('Reviewed text')
            if size: doc.add_picture(io.BytesIO(picture(size)))
            doc.save(word)
            if corrupt or unknown:
                with zipfile.ZipFile(word) as package:
                    members = [(info, package.read(info.filename)) for info in package.infolist()]
                with zipfile.ZipFile(word, 'w') as package:
                    for info, content in members:
                        package.writestr(info, b'not an image' if corrupt and info.filename == 'word/media/image1.png' else content)
                    if unknown: package.writestr('word/media/image99.svg', b'<svg/>')
            for fid, path, kind in [('ppt', ppt, 'powerpoint'), ('word', word, 'word')]:
                db.execute("""INSERT INTO files(id,project_id,chapter_id,original_name,extension,kind,mode,status,preflight_json,created_at,updated_at)
                              VALUES(?,'p','c',?,?,?,'chapter','published',?,?,?)""",
                           (fid, path.name, path.suffix, kind, json.dumps({'images': int(bool(size or unknown)), 'pages': 1}), now, now))
                add_version(fid, 'original', path)
                add_version(fid, 'published', path)
            return word
        yield client, seed, tmp_path


@pytest.mark.parametrize('size', [None, (1600, 100), (64, 64)])
def test_no_slide_candidates_allow_chapter_and_project_delivery(paired_file, monkeypatch, size):
    client, seed, _ = paired_file
    word = seed(size)
    original = word.read_bytes()
    def no_render(*_): raise AssertionError('Decoration-only mapping must not invoke Office')
    monkeypatch.setattr(sync, 'render_preview', no_render)
    assert sync._word_slide_media(word) == []
    assert client.get('/api/projects/p').json()['teacher_status']['code'] == 'download'
    for url in ('/api/chapters/c/package', '/api/projects/p/package'):
        result = client.get(url)
        assert result.status_code == 200, result.text
        with zipfile.ZipFile(io.BytesIO(result.content)) as package:
            assert any(name.endswith('.docx') for name in package.namelist())
            assert any(name.endswith('.pptx') for name in package.namelist())
    assert client.post('/api/chapters/c/sync/map').json() == {'mappings': [], 'no_sync_required': True}
    assert client.post('/api/chapters/c/sync/apply').status_code == 409
    assert word.read_bytes() == original


def test_slide_shaped_png_stays_pending_until_explicitly_resolved(paired_file, monkeypatch):
    client, seed, tmp_path = paired_file
    word = seed((960, 540))
    original = word.read_bytes()
    reference = tmp_path / 'slide.png'; reference.write_bytes(picture((960, 540)))
    monkeypatch.setattr(sync, 'render_preview', lambda *_: reference)
    assert client.get('/api/chapters/c/package').status_code == 409
    response = client.post('/api/chapters/c/sync/map')
    assert response.status_code == 200, response.text
    mappings = response.json()['mappings']
    assert len(mappings) == 1 and not mappings[0]['confirmed']
    assert not response.json()['no_sync_required']
    assert client.get('/api/chapters/c/package').status_code == 409
    assert client.post('/api/mappings/' + mappings[0]['id'] + '/decision', json={'keep_original': True}).status_code == 200
    monkeypatch.setattr(sync, '_changed_word_pages', lambda *_: [])
    def no_export(*_): raise AssertionError('Keep original must not export a slide')
    monkeypatch.setattr(sync, '_export_replacements', no_export)
    assert client.post('/api/chapters/c/sync/apply').status_code == 200
    assert client.post('/api/files/word/sync-review/confirm').status_code == 200
    assert client.get('/api/chapters/c/package').status_code == 200
    assert word.read_bytes() == original


def test_unreadable_media_is_not_mistaken_for_no_candidates(paired_file):
    client, seed, _ = paired_file
    seed((960, 540), corrupt=True)
    assert client.get('/api/chapters/c/package').status_code == 409
    result = client.post('/api/chapters/c/sync/map')
    assert result.status_code == 409 and '无法读取' in result.text


def test_unknown_media_remains_a_candidate(paired_file, monkeypatch):
    client, seed, tmp_path = paired_file
    word = seed(unknown=True)
    reference = tmp_path / 'slide.png'; reference.write_bytes(picture((960, 540)))
    monkeypatch.setattr(sync, 'render_preview', lambda *_: reference)
    assert sync._word_slide_media(word) == ['word/media/image99.svg']
    assert client.get('/api/chapters/c/package').status_code == 409
    result = client.post('/api/chapters/c/sync/map')
    assert result.status_code == 200 and len(result.json()['mappings']) == 1
    assert not result.json()['mappings'][0]['confirmed']
