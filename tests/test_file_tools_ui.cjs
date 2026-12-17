const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');
const test=require('node:test');
const replaceSource=readFileSync(join(__dirname,'../sitrain_app/static/file-replace.js'),'utf8');
const progressSource=readFileSync(join(__dirname,'../sitrain_app/static/file-progress.js'),'utf8');

function setup(){
  const elements=new Map(),calls=[];
  const el=id=>{
    if(!elements.has(id))elements.set(id,{innerHTML:'',textContent:'',value:'',checked:true,disabled:false,
      addEventListener(){},querySelectorAll:()=>[...elements.values()],close(){}});
    return elements.get(id);
  };
  const ctx=vm.createContext({$:el,esc:String,form(html){el('#dynamic-form').innerHTML=html},toast(){},
    activeFile:'one',activePage:3,activeFileDetail:{id:'one',status:'review',original_name:'Only this file.docx'},
    reviewDirty:false,reviewSaving:false,refreshAll:async()=>{},selectFile:async()=>{},
    api:async(url,options)=>{calls.push({url,body:JSON.parse(options.body)});return {match_count:2,paragraph_count:1,shown:1,preview_token:'x'.repeat(64),items:[{location:'正文第1段',count:2,before:'旧词旧词',after:'新词新词'}]}}});
  vm.runInContext(replaceSource,ctx);
  vm.runInContext(progressSource,ctx);
  return {ctx,el,calls,state:()=>vm.runInContext('fileReplaceDialog',ctx)};
}

test('replacement requires preview and an explicit separate confirmation for the selected file',async()=>{
  const ui=setup();ui.ctx.openFileReplace();
  assert.match(ui.el('#dynamic-form').innerHTML,/Only this file.docx/);
  await ui.ctx.applyFileReplace();assert.equal(ui.calls.length,0);
  ui.el('#file-replace-find').value='旧词';ui.el('#file-replace-with').value='新词';
  await ui.ctx.previewFileReplace();
  assert.equal(ui.calls.length,1);assert.equal(ui.calls[0].url,'/api/files/one/replace/preview');
  assert.match(ui.el('#file-replace-results').innerHTML,/命中 2 处/);
  await ui.ctx.applyFileReplace();
  assert.equal(ui.calls[1].url,'/api/files/one/replace/apply');
  assert.equal(ui.calls[1].body.preview_token,'x'.repeat(64));
});

test('changing search conditions invalidates the preview',async()=>{
  const ui=setup();ui.ctx.openFileReplace();ui.el('#file-replace-find').value='旧词';
  await ui.ctx.previewFileReplace();
  ui.el('#file-replace-find').value='其他词';ui.el('#file-replace-find').oninput();
  await ui.ctx.applyFileReplace();assert.equal(ui.calls.length,1);
  assert.equal(ui.el('#file-replace-confirm').disabled,true);
});

test('double clicks submit once and a stale response forces a new preview',async()=>{
  const ui=setup();ui.ctx.openFileReplace();ui.el('#file-replace-find').value='旧词';
  await ui.ctx.previewFileReplace();let release;
  ui.ctx.api=()=>new Promise(resolve=>{release=resolve});
  const first=ui.ctx.applyFileReplace();await ui.ctx.applyFileReplace();
  assert.equal(ui.state().busy,true);
  release({replaced:2});await first;
  ui.ctx.openFileReplace();ui.el('#file-replace-find').value='旧词';
  ui.ctx.api=async()=>({match_count:1,paragraph_count:1,shown:0,preview_token:'x',items:[]});
  await ui.ctx.previewFileReplace();
  ui.ctx.api=async()=>{const e=new Error('文件已变化');e.status=409;throw e};
  await ui.ctx.applyFileReplace();
  assert.equal(ui.state().preview,null);assert.match(ui.el('#file-replace-error').textContent,/文件已变化/);
});

test('unsaved edits prevent opening replacement',()=>{
  const ui=setup();ui.ctx.reviewDirty=true;ui.ctx.openFileReplace();assert.equal(ui.state(),null);
});

test('progress shows real estimates and holds estimates during rate-limit waits and rebuilds',()=>{
  const ui=setup();
  const html=ui.ctx.fileProgress({original_name:'book.docx',translation_progress:{percent:45,stage:'translating',done:4,total:10,eta_seconds:60}});
  assert.match(html,/45%/);assert.match(html,/4\/10 条/);assert.match(html,/1 分钟/);
  assert.match(ui.ctx.taskEta({status:'running',runtime:{stage:'waiting',wait_seconds:65,eta_seconds:1}}),/等待接口额度/);
  assert.doesNotMatch(ui.ctx.taskEta({status:'running',runtime:{stage:'building',eta_seconds:1}}),/预计/);
  assert.match(ui.ctx.taskEta({status:'queued'}),/排队中/);
});
