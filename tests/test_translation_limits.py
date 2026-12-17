import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sitrain_app import db, main, pipeline, providers, storage
from sitrain_app.provider_limits import ProviderLimiter, estimate_request, shared_limiter


class Clock:
    def __init__(self): self.now=0
    def clock(self): return self.now
    def sleep(self,seconds): self.now+=seconds


def test_weighted_window_blocks_combined_tokens_and_applies_shared_cooldown():
    clock=Clock();limit=ProviderLimiter(60,600,clock=clock.clock,sleep=clock.sleep)
    limit.wait(100);assert clock.now==0
    limit.wait(450);assert clock.now==10
    limit.wait(100);assert clock.now==60
    limit.pause(65);limit.wait(1);assert clock.now==125
    assert shared_limiter({'model':'same','base_url':'same','config':{'tpm':12345}}) is shared_limiter({'model':'same','base_url':'same','name':'other file','config':{'tpm':12345}})


def test_actual_usage_releases_output_reservation_and_context_is_counted():
    clock=Clock();limit=ProviderLimiter(0,600,clock=clock.clock,sleep=clock.sleep)
    receipt=limit.wait(300);limit.settle(receipt,10);limit.wait(50)
    assert clock.now==1
    with pytest.raises(ValueError):limit.wait(601)
    body={'messages':[{'role':'user','content':'Motor'}],'max_tokens':256}
    baseline=estimate_request(body)
    body['translation_options']={'terms':[{'source':'Motor','target':'电机'}]*50,'tm_list':[{'source':'Start the motor','target':'启动电机'}]*50}
    assert estimate_request(body)>baseline+500


class Response:
    def __init__(self,status,body,headers=None):
        self.status_code=status;self.body=body;self.headers=headers or {};self.text=json.dumps(body)
    def json(self):return self.body


def result(text='译文'):
    return Response(200,{'choices':[{'message':{'content':text},'finish_reason':'stop'}],'usage':{'total_tokens':30}})


def config(**kwargs):
    return {'id':'qwen-mt','name':'Qwen','protocol':'qwen_mt','model':'qwen-mt-plus','base_url':'https://example.test/v1','api_key':'fake-test-secret','config':{'rpm':0,'tpm':0,'retries':1,**kwargs}}


@pytest.mark.parametrize('after,expected',[(None,65),('120',120)])
def test_429_retries_observe_cooldown_and_retry_after(monkeypatch,after,expected):
    clock=Clock();limit=ProviderLimiter(0,0,clock=clock.clock,sleep=clock.sleep)
    monkeypatch.setattr(providers,'shared_limiter',lambda *_:limit)
    calls=[]
    def post(*args,**kwargs):
        calls.append(clock.now)
        if len(calls)==1:return Response(429,{'error':{'code':'insufficient_quota','message':'You exceeded your current quota'}},{'Retry-After':after} if after else {})
        return result()
    monkeypatch.setattr(providers.requests,'post',post)
    notices=[]
    assert providers._choice_text(providers._post(config(),{'messages':[{'role':'user','content':'Hello'}]},on_wait=notices.append))=='译文'
    assert calls==[0,expected]
    assert notices


@pytest.mark.parametrize('status,code',[(401,'invalid_api_key'),(429,'BudgetLimitExceeded'),(403,'Arrearage')])
def test_persistent_account_errors_are_not_repeated(monkeypatch,status,code):
    calls=[]
    def post(*args,**kwargs):
        calls.append(1);return Response(status,{'error':{'code':code,'message':'fake-test-secret'}})
    monkeypatch.setattr(providers.requests,'post',post)
    monkeypatch.setattr(providers,'shared_limiter',lambda *_:ProviderLimiter(0,0))
    with pytest.raises(providers.ProviderError) as exc:providers._post(config(retries=3),{})
    assert len(calls)==1 and 'fake-test-secret' not in str(exc.value)


def test_long_retry_after_stops_without_early_retry_or_endless_wait(monkeypatch):
    clock=Clock();limit=ProviderLimiter(0,0,clock=clock.clock,sleep=clock.sleep)
    monkeypatch.setattr(providers,'shared_limiter',lambda *_:limit)
    calls=[]
    monkeypatch.setattr(providers.requests,'post',lambda *a,**kw:(calls.append(clock.now) or Response(429,{'error':{'code':'insufficient_quota'}},{'Retry-After':'3600'})))
    with pytest.raises(providers.ProviderError,match='等待时间超过'):providers._post(config(),{})
    assert calls==[0] and clock.now==0


def test_terminal_failure_stops_unsent_units(monkeypatch):
    calls=[]
    monkeypatch.setattr(providers,'shared_limiter',lambda *_:ProviderLimiter(0,0))
    monkeypatch.setattr(providers.requests,'post',lambda *a,**kw:(calls.append(1) or Response(401,{'error':{'code':'invalid_api_key'}})))
    req=providers.TranslationRequest([(str(i),'Text') for i in range(12)],'English','Chinese',[],[])
    with pytest.raises(providers.ProviderError,match='401'):providers.translate_qwen(config(concurrency=1),req,lambda *_:None)
    assert calls==[1]


@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setattr(db,'DB_PATH',tmp_path/'test.db')
    monkeypatch.setattr(storage,'STORAGE_ROOT',tmp_path/'storage')
    monkeypatch.setattr(pipeline,'refresh_machine_version',lambda *_:None)
    monkeypatch.setattr(providers,'shared_limiter',lambda *_:ProviderLimiter(0,0))
    with TestClient(main.app) as c:
        yield c,tmp_path


def seed_file(client,root):
    project=client.post('/api/projects',json={'name':'恢复测试'}).json()['id']
    chapter=client.post(f'/api/projects/{project}/chapters',json={'name':'章节'}).json()['id']
    now=db.utcnow()
    db.execute("INSERT INTO files(id,project_id,chapter_id,original_name,extension,kind,mode,status,created_at,updated_at) VALUES('failed',?,?,'word.txt','.txt','text','chapter','failed',?,?)",(project,chapter,now,now))
    source=root/'source.txt';source.write_text('Part A\nPart B',encoding='utf-8');pipeline.add_version('failed','original',source,{})
    return project,chapter


def test_completed_requests_checkpoint_survives_failure_and_restart(client,monkeypatch):
    c,root=client;seed_file(c,root)
    calls=[]
    def post(*args,**kwargs):
        text=kwargs['json']['messages'][0]['content'];calls.append(text)
        if text=='Part B':return Response(503,{'error':{'message':'temporary unavailable'}})
        return result('部件甲')
    monkeypatch.setattr(providers.requests,'post',post)
    req=providers.TranslationRequest([('a','Part A'),('b','Part B')],'English','Chinese',[],[],cache_file_id='failed')
    with pytest.raises(providers.ProviderError):providers.translate_qwen(config(retries=0,concurrency=1),req,lambda *_:None)
    assert calls==['Part A','Part B']
    assert db.scalar('SELECT COUNT(*) FROM translation_checkpoints')==1
    db.init_db()
    calls.clear()
    monkeypatch.setattr(providers.requests,'post',lambda *a,**kw:(calls.append(kw['json']['messages'][0]['content']) or result('部件乙')))
    assert providers.translate_qwen(config(retries=0,concurrency=1),req,lambda *_:None)=={'a':'部件甲','b':'部件乙'}
    assert calls==['Part B']


def test_failed_chapter_retries_only_missing_units_and_preserves_human_edits(client,monkeypatch):
    c,root=client;project,chapter=seed_file(c,root);now=db.utcnow()
    db.execute("INSERT INTO translation_units(id,file_id,stable_key,source_text,status,updated_at) VALUES('new','failed','1','Part A','pending_translation',?)",(now,))
    db.execute("INSERT INTO translation_units(id,file_id,stable_key,source_text,human_text,machine_text,status,revision,updated_at) VALUES('human','failed','2','Part B','老师确认的文字','旧机翻','confirmed',9,?)",(now,))
    db.execute("INSERT INTO translation_units(id,file_id,stable_key,source_text,machine_text,status,revision,updated_at) VALUES('existing','failed','3','Part C','已有机翻','pending_review',3,?)",(now,))
    db.execute("INSERT INTO tasks(id,file_id,task_type,status,idempotency_key,created_at,updated_at) VALUES('retry-task','failed','translate','failed','translate:failed:9:default',?,?)",(now,now))
    db.execute("UPDATE providers SET protocol='qwen_mt',api_key='fake',config_json=? WHERE id='qwen-mt'",(json.dumps(config(retries=0,concurrency=1)['config']),))
    # Published sibling must not get a new task or lose its published version.
    db.execute("INSERT INTO files(id,project_id,chapter_id,original_name,extension,kind,mode,status,created_at,updated_at) VALUES('sibling',?,?,'ppt.txt','.txt','text','chapter','published',?,?)",(project,chapter,now,now))
    sibling=pipeline.add_version('sibling','published',root/'source.txt',{})
    before=db.rows("SELECT * FROM translation_units WHERE id IN ('human','existing') ORDER BY id")
    calls=[]
    monkeypatch.setattr(providers.requests,'post',lambda *a,**kw:(calls.append(kw['json']['messages'][0]['content']) or result('部件甲')))
    monkeypatch.setattr(pipeline,'schedule_translation',lambda tid:pipeline.run_translation(tid))
    endpoint=f'/api/chapters/{chapter}/retry-translation'
    response=c.post(endpoint)
    assert response.status_code==200,response.text
    assert response.json()['retried']==1 and calls==['Part A']
    assert db.row("SELECT status FROM files WHERE id='failed'")['status']=='review'
    assert db.rows("SELECT * FROM translation_units WHERE id IN ('human','existing') ORDER BY id")==before
    assert db.row("SELECT status FROM tasks WHERE id='retry-task'")['status']=='completed'
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE file_id='sibling'")==0
    assert db.row('SELECT id FROM file_versions WHERE id=?',(sibling,))
    assert c.post(endpoint).json()['retried']==0 and calls==['Part A']


def test_truncated_output_is_retried_with_larger_limit_and_never_checkpointed(client,monkeypatch):
    c,root=client;seed_file(c,root);calls=[]
    def post(*a,**kw):
        cap=kw['json']['max_tokens'];calls.append(cap)
        if cap<8192:return Response(200,{'choices':[{'message':{'content':'截断的部分'},'finish_reason':'length'}]})
        return result('完整译文')
    monkeypatch.setattr(providers.requests,'post',post)
    req=providers.TranslationRequest([('a','Part A')],'English','Chinese',[],[],cache_file_id='failed')
    assert providers.translate_qwen(config(retries=0),req,lambda *_:None)=={'a':'完整译文'}
    assert len(calls)==2 and calls[-1]==8192
    assert db.rows('SELECT translated_text FROM translation_checkpoints')==[{'translated_text':'完整译文'}]
    calls.clear()
    assert providers.translate_qwen(config(retries=0),req,lambda *_:None)=={'a':'完整译文'}
    assert calls==[]


def test_old_settings_gain_token_budget_without_changing_explicit_user_limits(client):
    c,_=client
    db.execute("UPDATE providers SET config_json=? WHERE id='qwen-mt'",(json.dumps({'rpm':60,'concurrency':2}),))
    db.init_db()
    cfg=db.row("SELECT config_json FROM providers WHERE id='qwen-mt'")['config']
    assert cfg=={'rpm':60,'concurrency':2,'tpm':18000}
    cfg['tpm']=4500
    db.execute("UPDATE providers SET config_json=? WHERE id='qwen-mt'",(json.dumps(cfg),))
    db.init_db()
    assert db.row("SELECT config_json FROM providers WHERE id='qwen-mt'")['config']['tpm']==4500


def test_admin_can_save_valid_limits_but_invalid_budget_is_rejected(client):
    c,_=client
    body={'name':'Qwen','protocol':'qwen_mt','base_url':'https://example.test/v1','model':'qwen-mt-plus','api_key':'fake-credential','is_default':True,'config':{'rpm':30,'tpm':6000,'concurrency':2}}
    assert c.put('/api/providers/qwen-mt',json=body).status_code==200
    assert next(p for p in c.get('/api/providers').json()['providers'] if p['id']=='qwen-mt')['config']['tpm']==6000
    body['config']['tpm']=0
    assert c.put('/api/providers/qwen-mt',json=body).status_code==422
    assert db.row("SELECT config_json FROM providers WHERE id='qwen-mt'")['config']['tpm']==6000
