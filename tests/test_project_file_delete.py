import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from docx import Document
from pptx import Presentation

from sitrain_app import db, main, pipeline, storage, sync
from sitrain_app.review_versions import current_version


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path/'db.sqlite')
    monkeypatch.setattr(storage, 'STORAGE_ROOT', tmp_path/'storage')
    with TestClient(main.app) as client:
        project = client.post('/api/projects', json={'name':'教材项目'}).json()['id']
        chapter = client.post(f'/api/projects/{project}/chapters', json={'name':'控制面板'}).json()['id']
        now = db.utcnow()
        for fid, extension, kind in [('word','.docx','word'),('ppt','.pptx','powerpoint')]:
            path = tmp_path/(fid+extension)
            if kind == 'word':
                doc=Document();doc.add_paragraph('Original');doc.save(path)
            else:
                deck=Presentation();deck.slides.add_slide(deck.slide_layouts[6]);deck.save(path)
            db.execute("INSERT INTO files(id,project_id,chapter_id,original_name,extension,kind,mode,status,preflight_json,created_at,updated_at) VALUES(?,?,?,?,?,?,'chapter','published',?,?,?)", (fid,project,chapter,path.name,extension,kind,json.dumps({'pages':1,'images':1}),now,now))
            pipeline.add_version(fid,'original',path,{'immutable':True})
            pipeline.add_version(fid,'published',path,{})
            db.execute("INSERT INTO translation_units(id,file_id,stable_key,source_text,human_text,status,revision,updated_at) VALUES(?,?,?,'Original','老师确认的译文','confirmed',7,?)", (fid+'-unit',fid,'1',now))
        monkeypatch.setattr(sync,'_visual_mappings',lambda *_:[('word/media/image1.emf',1,.2,False,[{'slide_number':1}])])
        yield client,project,chapter,tmp_path


def test_delete_one_file_hides_only_it_and_keeps_original_and_review(setup):
    client,pid,cid,root=setup
    original=(root/'word.docx').read_bytes()
    snapshot=db.rows("SELECT * FROM translation_units ORDER BY id")
    version=db.row("SELECT id FROM file_versions WHERE file_id='word' AND version_type='published'")['id']
    url=f'/api/projects/{pid}/files/word'
    assert client.delete(url).status_code==200
    assert client.delete(url).status_code==200
    project=client.get(f'/api/projects/{pid}').json()
    assert [f['id'] for f in project['chapters'][0]['files']]==['ppt']
    assert project['deleted_file_count']==1
    assert [f['id'] for f in client.get('/api/dashboard').json()['files']]==['ppt']
    assert client.get('/api/dashboard').json()['counts']['published']==1
    assert db.rows("SELECT * FROM translation_units ORDER BY id")==snapshot
    assert (root/'word.docx').read_bytes()==original
    assert len(db.rows("SELECT * FROM file_versions WHERE file_id='word'"))==2
    for path,method,body in [('/api/files/word','get',None),('/api/files/word/units','get',None),
                             ('/api/files/word/publish','post',None),('/api/files/word/translate','post',None),
                             ('/api/units/word-unit','patch',{'human_text':'stale','revision':7}),
                             (f'/api/versions/{version}/download','get',None)]:
        response=getattr(client,method)(path,**({'json':body} if body else {}))
        assert response.status_code==410,(path,response.text)
    package=client.get(f'/api/chapters/{cid}/package')
    assert package.status_code==200
    import io
    with zipfile.ZipFile(io.BytesIO(package.content)) as z:
        assert not any(n.endswith('.docx') for n in z.namelist())
        assert any(n.endswith('.pptx') for n in z.namelist())
    db.init_db()  # Persistence across service restart.
    assert client.get(f'/api/projects/{pid}/deleted-files').json()['files'][0]['id']=='word'
    assert client.post(url+'/restore').status_code==200
    assert client.post(url+'/restore').status_code==200
    assert client.get('/api/files/word').status_code==200
    assert db.row("SELECT * FROM translation_units WHERE id='word-unit'")['revision']==7
    assert client.get(f'/api/projects/{pid}').json()['deleted_file_count']==0


@pytest.mark.parametrize('state',['preflight','queued','running'])
def test_busy_file_cannot_be_deleted(setup,state):
    client,pid,_,_=setup
    if state=='preflight': db.execute("UPDATE files SET status='preflight' WHERE id='word'")
    else:
        now=db.utcnow()
        db.execute("INSERT INTO tasks(id,file_id,task_type,status,idempotency_key,created_at,updated_at) VALUES('busy','word','translate',?,'busy',?,?)",(state,now,now))
    assert client.delete(f'/api/projects/{pid}/files/word').status_code==409
    assert db.scalar("SELECT COUNT(*) FROM file_trash")==0


def test_delete_is_scoped_to_project_and_duplicate_restore_is_reported(setup):
    client,pid,cid,root=setup
    other=client.post('/api/projects',json={'name':'其他项目'}).json()['id']
    assert client.delete(f'/api/projects/{other}/files/word').status_code==404
    url=f'/api/projects/{pid}/files/word'
    client.delete(url)
    now=db.utcnow()
    db.execute("INSERT INTO files(id,project_id,chapter_id,original_name,extension,kind,mode,status,created_at,updated_at) VALUES('replacement',?,?,'word.docx','.docx','word','chapter','ready',?,?)",(pid,cid,now,now))
    assert client.post(url+'/restore').status_code==409
    assert db.row("SELECT status FROM files WHERE id='word'")['status']=='deleted'


def test_paired_mapping_progress_restores_and_other_word_remains_deliverable(setup):
    client,pid,cid,root=setup
    mapping=sync.create_mappings(cid)[0]
    sync.save_mapping_decision(mapping['id'],1,False)
    ppt_v=sync._latest('ppt','published')['id']
    word_v=sync._latest('word','published')['id']
    candidate=pipeline.add_version('word','sync_review',root/'word.docx',{'ppt_sync':True,'sync_review':True,'ppt_version':ppt_v,'word_base_version':word_v,'mapping_signature':sync.mapping_signature(db.rows("SELECT * FROM ppt_word_mappings"))})
    client.delete(f'/api/projects/{pid}/files/ppt')
    assert current_version('word')['id']==word_v
    assert 'sync_review' not in client.get('/api/files/word').json()
    assert client.get(f'/api/chapters/{cid}/package').status_code==200
    assert db.scalar("SELECT COUNT(*) FROM ppt_word_mappings")==0
    # Removing both and restoring in the opposite order preserves the saved pair.
    client.delete(f'/api/projects/{pid}/files/word')
    client.post(f'/api/projects/{pid}/files/ppt/restore')
    client.post(f'/api/projects/{pid}/files/word/restore')
    pending=client.get(f'/api/chapters/{cid}/sync/pending?limit=1').json()
    assert pending['progress']['initial_pending']==pending['progress']['completed']==1
    assert pending['progress']['remaining']==0
    assert db.row("SELECT * FROM ppt_word_mappings")['id']==mapping['id']
    assert current_version('word')['id']==candidate


def test_deleted_empty_chapter_does_not_stall_following_translation(setup,monkeypatch):
    client,pid,cid,_=setup
    client.delete(f'/api/projects/{pid}/files/word')
    client.delete(f'/api/projects/{pid}/files/ppt')
    later=client.post(f'/api/projects/{pid}/chapters',json={'name':'后续章节'}).json()['id']
    now=db.utcnow()
    db.execute("INSERT INTO files(id,project_id,chapter_id,original_name,extension,kind,mode,status,created_at,updated_at) VALUES('later',?,?,'next.txt','.txt','text','chapter','ready',?,?)",(pid,later,now,now))
    db.execute("UPDATE projects SET workflow_status='translating' WHERE id=?",(pid,))
    submitted=[]
    monkeypatch.setattr(pipeline,'schedule_translation',lambda task:submitted.append(task))
    pipeline.schedule_project_translation(pid)
    assert len(submitted)==1
    assert db.row("SELECT file_id FROM tasks WHERE id=?",(submitted[0],))['file_id']=='later'


def test_restore_after_structure_removed_old_chapter(setup):
    client,pid,cid,_=setup
    client.delete(f'/api/projects/{pid}/files/word')
    db.execute("UPDATE files SET chapter_id=NULL WHERE id='ppt'")
    db.execute("DELETE FROM chapters WHERE id=?",(cid,))
    result=client.post(f'/api/projects/{pid}/files/word/restore')
    assert result.status_code==200,result.text
    chapter=db.row("SELECT * FROM chapters WHERE id=(SELECT chapter_id FROM files WHERE id='word')")
    assert chapter['project_id']==pid and chapter['name']=='控制面板'


def test_reimport_removed_file_creates_new_task_and_keeps_recoverable_old_edits(setup,monkeypatch):
    client,pid,_,root=setup
    client.delete(f'/api/projects/{pid}/files/word')
    monkeypatch.setattr(main,'prepare_file',lambda fid:db.execute("UPDATE files SET status='ready' WHERE id=?",(fid,)))
    response=client.post(f'/api/projects/{pid}/package-import',files={'word_files':('word.docx',(root/'word.docx').read_bytes(),'application/vnd.openxmlformats-officedocument.wordprocessingml.document')})
    assert response.status_code==200,response.text
    result=response.json()
    assert len(result['files'])==1 and result['files'][0]['id']!='word'
    assert result['skipped_files']==[]
    assert db.row("SELECT * FROM translation_units WHERE id='word-unit'")['revision']==7
    assert client.post(f'/api/projects/{pid}/files/word/restore').status_code==409
