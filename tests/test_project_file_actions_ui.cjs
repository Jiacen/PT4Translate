const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const source=readFileSync(join(__dirname,'../sitrain_app/static/project-file-actions.js'),'utf8');
function setup(){
  const controls=new Map(),calls=[];let html='',closed=0;
  const element=id=>{if(!controls.has(id))controls.set(id,{disabled:false,isConnected:true,textContent:'',innerHTML:'',addEventListener(){},querySelectorAll:()=>[],close(){closed++;}});return controls.get(id);};
  const ctx=vm.createContext({$:element,esc:String,toast(){},form:text=>{html=text;},state:{tasks:[]},
    activeFile:null,activeFileDetail:null,activePage:1,activeProject:{id:'project',chapters:[{files:[{id:'one',original_name:'chapter.docx'}]}]},
    fileRow:f=>'<div>'+f.original_name+'</div>',refreshAll:async()=>{},openProject:async()=>{},
    api:async(url,options)=>{calls.push({url,options});return {files:[]};}});
  vm.runInContext(source,ctx);
  return {ctx,controls,calls,html:()=>html,closed:()=>closed};
}
test('file removal requires an explicit filename confirmation before sending a request',()=>{
  const ui=setup();ui.ctx.requestProjectFileDelete('one');
  assert.match(ui.html(),/chapter.docx/);assert.match(ui.html(),/删除此文件/);
  assert.equal(ui.calls.length,0);
});
test('double clicks send one delete and success removes the active file view',async()=>{
  const ui=setup();let release;const response=new Promise(resolve=>{release=resolve;});
  ui.ctx.activeFile='one';
  ui.ctx.api=async(url,options)=>{ui.calls.push({url,options});return response;};
  const first=ui.ctx.deleteProjectFile('project','one');
  await ui.ctx.deleteProjectFile('project','one');assert.equal(ui.calls.length,1);
  assert.equal(ui.calls[0].options.method,'DELETE');release({});await first;
  assert.equal(ui.ctx.activeFile,null);assert.equal(ui.closed(),1);
});
test('a rejected delete keeps the dialog open and enables deliberate retry',async()=>{
  const ui=setup();ui.ctx.api=async()=>{throw new Error('文件正在翻译');};
  await ui.ctx.deleteProjectFile('project','one');
  assert.equal(ui.closed(),0);assert.equal(ui.controls.get('#project-file-confirm').disabled,false);
  assert.match(ui.controls.get('#project-file-error').textContent,/正在翻译/);
});
test('queued files show a disabled delete control',()=>{
  const ui=setup();ui.ctx.state.tasks=[{file_id:'one',status:'queued'}];
  assert.match(ui.ctx.projectFileRow({id:'one',original_name:'chapter.docx'}),/disabled/);
});
