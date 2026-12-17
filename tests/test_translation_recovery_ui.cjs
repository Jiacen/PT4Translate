const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm');
const {readFileSync}=require('node:fs'),{join}=require('node:path');
const source=readFileSync(join(__dirname,'../sitrain_app/static/translation-recovery.js'),'utf8');
function setup(){
  let html='',closed=0;const calls=[],elements=new Map();
  const element=id=>{if(!elements.has(id))elements.set(id,{disabled:false,isConnected:true,textContent:'',querySelectorAll:()=>[],addEventListener(){},close(){closed++;}});return elements.get(id);};
  const ctx=vm.createContext({$:element,esc:String,form:text=>{html=text;},toast(){},refreshAll:async()=>{},openProject:async()=>{},activeProject:{id:'p',chapters:[{id:'c',files:[{original_name:'教材.docx',status:'failed',error:'HTTP 429 insufficient_quota'}]}]},api:async(url,options)=>{calls.push({url,options});return {retried:1};}});
  vm.runInContext(source,ctx);return {ctx,calls,elements,html:()=>html,closed:()=>closed};
}
test('legacy 429 receives a readable message and one retry action',()=>{
  const ui=setup();ui.ctx.showChapterProblem('c');
  assert.match(ui.html(),/Token 用量上限/);assert.match(ui.html(),/仅重试本章失败文件/);assert.match(ui.html(),/教材.docx/);
  assert.equal(ui.calls.length,0);
});
test('repeat clicks retry a chapter only once',async()=>{
  const ui=setup();let release;const response=new Promise(resolve=>{release=resolve;});
  ui.ctx.api=async(url,options)=>{ui.calls.push({url,options});return response;};
  const one=ui.ctx.retryChapterTranslation('c');await ui.ctx.retryChapterTranslation('c');
  assert.equal(ui.calls.length,1);assert.equal(ui.calls[0].url,'/api/chapters/c/retry-translation');
  release({retried:1});await one;assert.equal(ui.closed(),1);
});
test('failure keeps the dialog open and shows its reason',async()=>{
  const ui=setup();ui.ctx.api=async()=>{throw Error('此文件解析失败');};
  await ui.ctx.retryChapterTranslation('c');assert.equal(ui.closed(),0);
  assert.match(ui.elements.get('#chapter-retry-error').textContent,/解析失败/);
});
test('budget errors are distinguished and token controls are offered for Qwen',()=>{
  const ui=setup();assert.match(ui.ctx.translationFailureMessage('HTTP 429 BudgetLimitExceeded'),/预算或计费/);
  assert.match(ui.ctx.providerSpeedSettings({protocol:'qwen_mt',config:{}}),/data-k="tpm"[^>]*18000/);
  assert.equal(ui.ctx.providerSpeedSettings({protocol:'mock'}),'');
});
