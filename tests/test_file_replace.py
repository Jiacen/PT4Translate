import io
import json
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.shared import Inches as WordInches
from fastapi.testclient import TestClient
from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.util import Inches, Pt

from sitrain_app import db, main, pipeline, storage, file_memory
from sitrain_app.documents import extract_units
from sitrain_app.review_versions import current_version, preview_source


@pytest.fixture(params=['word', 'powerpoint'])
def office_file(request, tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'db.sqlite')
    monkeypatch.setattr(storage, 'STORAGE_ROOT', tmp_path / 'storage')
    monkeypatch.setattr(pipeline, 'prepare_preview_cache', lambda *_: None)
    import requests
    monkeypatch.setattr(requests, 'post', lambda *_a, **_kw: pytest.fail('Unexpected cloud request'))
    kind = request.param
    suffix = '.docx' if kind == 'word' else '.pptx'
    with TestClient(main.app) as client:
        now = db.utcnow()
        db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES('p','Project',?,?)", (now, now))
        db.execute("INSERT INTO chapters(id,project_id,name,created_at,updated_at) VALUES('c','p','Chapter',?,?)", (now, now))
        source = storage.file_dir('active') / ('lesson' + suffix)
        picture = io.BytesIO()
        Image.new('RGB', (160, 90), 'blue').save(picture, 'PNG')
        if kind == 'word':
            document = Document()
            p = document.add_paragraph()
            p.add_run('Motor ').bold = True
            p.add_run('drive / Motor drive').italic = True
            document.add_table(rows=1, cols=1).cell(0, 0).text = 'Motor drive'
            document.sections[0].header.paragraphs[0].text = 'Motor drive'
            document.sections[0].footer.paragraphs[0].text = 'Motor drive'
            document.add_paragraph('POWER ON')
            document.add_picture(io.BytesIO(picture.getvalue()), width=WordInches(2))
            document.save(source)
        else:
            deck = Presentation()
            for _ in range(2):
                slide = deck.slides.add_slide(deck.slide_layouts[6])
                p = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(7), Inches(1)).text_frame.paragraphs[0]
                run = p.add_run(); run.text = 'Motor '; run.font.bold = True; run.font.size = Pt(22)
                run = p.add_run(); run.text = 'drive / Motor drive'; run.font.italic = True
            slide = deck.slides[0]
            slide.shapes.add_picture(io.BytesIO(picture.getvalue()), Inches(1), Inches(3), Inches(2), Inches(1))
            slide.shapes.add_table(1, 1, Inches(1), Inches(5), Inches(3), Inches(1)).table.cell(0, 0).text = 'Motor drive'
            slide.shapes.add_group_shape().shapes.add_textbox(Inches(5), Inches(2), Inches(2), Inches(1)).text = 'Motor drive'
            slide.shapes.add_textbox(Inches(5), Inches(5), Inches(2), Inches(1)).text = 'POWER ON'
            slide.notes_slide.notes_text_frame.text = 'Motor drive'
            deck.save(source)
        source_json, units = extract_units(source, storage.file_dir('active') / 'extract')
        for fid in ('active', 'other'):
            db.execute("""INSERT INTO files(id,project_id,chapter_id,original_name,extension,kind,mode,status,source_language,
                          target_language,preflight_json,created_at,updated_at) VALUES(?,'p','c',?,?,?,'chapter','review','English','Chinese',?,?,?)""",
                       (fid, fid + suffix, suffix, kind, json.dumps({'source_json': str(source_json), 'pages': 0, 'images': 0}), now, now))
            pipeline.add_version(fid, 'original', source)
            for unit in units:
                db.execute("""INSERT INTO translation_units(id,file_id,stable_key,page,object_ref,unit_type,source_text,machine_text,
                              status,source_payload_json,updated_at) VALUES(?,?,?,?,?,?,?,?,'confirmed',?,?)""",
                           (fid + unit['stable_key'], fid, unit['stable_key'], unit['page'], unit['object_ref'], unit['unit_type'],
                            unit['source_text'], unit['source_text'].replace('Motor drive', '错误译法'), json.dumps(unit['source_payload']), now))
            pipeline.refresh_machine_version(fid)
        yield client, kind, source


def body(**extra):
    return {'find_text': '错误译法', 'replace_text': '正确译法', 'case_sensitive': True, **extra}


def preview(client, **extra):
    response = client.post('/api/files/active/replace/preview', json=body(**extra))
    assert response.status_code == 200, response.text
    return response.json()


def test_replace_preserves_format_media_history_and_only_changes_current_file(office_file):
    client, kind, source = office_file
    original = source.read_bytes()
    other = db.rows("SELECT * FROM translation_units WHERE file_id='other'")
    other_versions = db.rows("SELECT * FROM file_versions WHERE file_id='other'")
    plan = preview(client)
    assert plan['match_count'] >= 5
    assert all('错误译法' in item['before'] and '正确译法' in item['after'] for item in plan['items'])
    before_version = current_version('active')
    before = Path(before_version['path']).read_bytes()
    response = client.post('/api/files/active/replace/apply', json=body(preview_token=plan['preview_token']))
    assert response.status_code == 200, response.text
    assert response.json()['replaced'] == plan['match_count']
    after_version = current_version('active')
    assert after_version['id'] != before_version['id']
    with zipfile.ZipFile(io.BytesIO(before)) as old, zipfile.ZipFile(after_version['path']) as new:
        assert old.namelist() == new.namelist()
        for name in old.namelist():
            if not name.endswith('.xml') or name.endswith('.rels') or '/media/' in name:
                assert old.read(name) == new.read(name), name
        part = 'word/document.xml' if kind == 'word' else 'ppt/slides/slide1.xml'
        a, b = etree.fromstring(old.read(part)), etree.fromstring(new.read(part))
        assert '错误译法' not in ''.join(b.xpath('//*[local-name()="t"]/text()'))
        assert '正确译法' in ''.join(b.xpath('//*[local-name()="t"]/text()'))
        # Run formatting, paragraph/list properties, shapes and relationships survive.
        for root in (a, b):
            for node in root.xpath('//*[local-name()="t"]'):
                node.text = ''
                node.attrib.pop('{http://www.w3.org/XML/1998/namespace}space', None)
        assert etree.tostring(a) == etree.tostring(b)
    assert source.read_bytes() == original
    assert Path(before_version['path']).read_bytes() == before
    assert db.rows("SELECT * FROM translation_units WHERE file_id='other'") == other
    assert db.rows("SELECT * FROM file_versions WHERE file_id='other'") == other_versions
    assert db.scalar('SELECT COUNT(*) FROM file_translation_memory') == 0
    assert db.scalar('SELECT COUNT(*) FROM glossary_terms') == 0
    assert client.post('/api/files/active/replace/apply', json=body(preview_token=plan['preview_token'])).status_code == 409
    exported = client.post('/api/files/active/publish')
    assert exported.status_code == 200, exported.text
    data = client.get('/api/versions/' + exported.json()['version_id'] + '/download').content
    with zipfile.ZipFile(io.BytesIO(data)) as result:
        part = 'word/document.xml' if kind == 'word' else 'ppt/slides/slide1.xml'
        assert '正确译法' in ''.join(etree.fromstring(result.read(part)).xpath('//*[local-name()="t"]/text()'))
    assert db.rows("SELECT * FROM translation_units WHERE file_id='other'") == other


def test_preview_token_checks_file_identity_revisions_and_explicit_confirmation(office_file):
    client, _, _ = office_file
    assert client.post('/api/files/active/replace/apply', json=body()).status_code == 422
    plan = preview(client)
    assert client.post('/api/files/other/replace/apply', json=body(preview_token=plan['preview_token'])).status_code == 409
    db.execute("UPDATE translation_units SET revision=revision+1 WHERE file_id='active'")
    assert client.post('/api/files/active/replace/apply', json=body(preview_token=plan['preview_token'])).status_code == 409
    assert client.post('/api/files/active/replace/preview', json=body(find_text='错误.*')).json()['match_count'] == 0
    assert client.post('/api/files/active/replace/preview', json=body(find_text='错误\n译法')).status_code == 422
    assert client.post('/api/files/active/replace/preview', json=body(find_text='错误译法', replace_text='错误译法')).status_code == 422
    db.execute("UPDATE files SET status='published' WHERE id='active'")
    assert client.post('/api/files/active/replace/preview', json=body()).status_code == 409


def test_literal_replacement_and_case_insensitive_matching(office_file):
    client, _, _ = office_file
    assert preview(client, find_text='power', replace_text='启用')['match_count'] == 0
    plan = preview(client, find_text='power', replace_text=r'启用\1$', case_sensitive=False)
    assert plan['match_count'] == 1
    result = client.post('/api/files/active/replace/apply', json=body(find_text='power', replace_text=r'启用\1$', case_sensitive=False, preview_token=plan['preview_token']))
    assert result.status_code == 200, result.text
    assert preview(client, find_text=r'启用\1$', replace_text='已启用')['match_count'] == 1


def test_legacy_confirmation_memory_never_reaches_paired_file(office_file):
    _, _, _ = office_file
    unit = db.row("SELECT * FROM translation_units WHERE file_id='active' LIMIT 1")
    file_memory.remember('active', unit['source_text'], '当前文件专用', unit['id'])
    assert any(row['target'] == '当前文件专用' for row in file_memory.for_file('active'))
    assert file_memory.for_file('other') == []


def test_word_preview_uses_latest_immutable_revision(office_file):
    client, kind, _ = office_file
    if kind != 'word':
        return
    plan = preview(client)
    response = client.post('/api/files/active/replace/apply', json=body(preview_token=plan['preview_token']))
    assert response.status_code == 200
    version = current_version('active')
    source, cache = preview_source(version, 1)
    assert source == Path(version['path']) and cache.name == version['id']


def test_preview_is_read_only_with_zero_hits_cancel_and_existing_review_history(office_file):
    client, _, _ = office_file
    find, replace = '错误译法', '正确译法'
    for _ in range(2):
        versions = db.rows("SELECT * FROM file_versions WHERE file_id='active' ORDER BY id")
        file = db.row("SELECT * FROM files WHERE id='active'")
        units = db.rows("SELECT * FROM translation_units WHERE file_id='active' ORDER BY id")
        current = current_version('active')
        before_bytes = Path(current['path']).read_bytes()
        zero = preview(client, find_text='NONEXISTENT_7BAE2026', replace_text='不存在')
        assert zero['match_count'] == 0
        plan = preview(client, find_text=find, replace_text=replace)
        again = preview(client, find_text=find, replace_text=replace)
        assert plan['match_count'] > 0 and plan['preview_token'] == again['preview_token']
        assert plan['version_id'] == current['id'] == current_version('active')['id']
        assert db.rows("SELECT * FROM file_versions WHERE file_id='active' ORDER BY id") == versions
        assert db.row("SELECT * FROM files WHERE id='active'") == file
        assert db.rows("SELECT * FROM translation_units WHERE file_id='active' ORDER BY id") == units
        assert Path(current['path']).read_bytes() == before_bytes
        applied = client.post('/api/files/active/replace/apply', json=body(find_text=find, replace_text=replace, preview_token=plan['preview_token']))
        assert applied.status_code == 200, applied.text
        assert db.scalar("SELECT COUNT(*) FROM file_versions WHERE file_id='active'") == len(versions) + 1
        find, replace = replace, '最终译法'


def test_word_read_only_preview_includes_saved_text_before_background_refresh(office_file, monkeypatch):
    client, kind, _ = office_file
    if kind != 'word':
        return
    monkeypatch.setattr(main, 'refresh_machine_version', lambda *_: None)
    unit = db.row("SELECT * FROM translation_units WHERE file_id='active' AND source_text LIKE 'Motor drive /%'")
    saved = client.patch('/api/units/' + unit['id'], json={'revision': unit['revision'], 'human_text': '刚保存的新词', 'status': 'modified'})
    assert saved.status_code == 200, saved.text
    before = db.rows("SELECT * FROM file_versions WHERE file_id='active' ORDER BY id")
    plan = preview(client, find_text='刚保存的新词', replace_text='替换后的新词')
    assert plan['match_count'] == 1
    assert db.rows("SELECT * FROM file_versions WHERE file_id='active' ORDER BY id") == before
    applied = client.post('/api/files/active/replace/apply', json=body(find_text='刚保存的新词', replace_text='替换后的新词', preview_token=plan['preview_token']))
    assert applied.status_code == 200, applied.text
    with zipfile.ZipFile(current_version('active')['path']) as package:
        text = ''.join(etree.fromstring(package.read('word/document.xml')).xpath('//*[local-name()="t"]/text()'))
        assert '替换后的新词' in text
