const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const app = readFileSync(join(__dirname, '../sitrain_app/static/app.js'), 'utf8');
const review = readFileSync(join(__dirname, '../sitrain_app/static/review.js'), 'utf8');

function setup(detail) {
  const elements = new Map();
  const element = key => {
    if (!elements.has(key)) elements.set(key, {innerHTML: ''});
    return elements.get(key);
  };
  const ctx = vm.createContext({activeFile:'word', activePage:1, activeFileDetail:detail, $:element,
    esc:String, selectFile(){}, showReviewPage(){}, switchView(){}, currentReviewZoom:()=>1, showPreview(){},
    window:{addEventListener(){}}, document:{}});
  vm.runInContext(app.split('\n').find(line=>line.startsWith('function renderReviewWorkspace()')), ctx);
  vm.runInContext(review, ctx);
  vm.runInContext("wordReviewUnits=[{id:'u',source_text:'Start motor',human_text:'启动电机',status:'confirmed'}];wordSelectedUnitId='u';", ctx);
  return {ctx, element};
}

test('published Word has Continue Review, read-only text, and no misleading Save button',()=>{
  const ui=setup({kind:'word',status:'published',original_name:'lesson.docx'});
  ui.ctx.renderReviewWorkspace(); ui.ctx.renderWordReviewPanel();
  assert.match(ui.element('#review-toolbar').innerHTML,/continueReview\(\)/);
  assert.doesNotMatch(ui.element('#review-toolbar').innerHTML,/doPublish\(/);
  assert.match(ui.element('#word-review-panel').innerHTML,/已发布 · 只读/);
  assert.doesNotMatch(ui.element('#word-review-panel').innerHTML,/textarea|word-unit-save|word-unit-confirm/);
});

test('reopened Word restores editable text and the chapter publish action',()=>{
  const ui=setup({kind:'word',status:'review',mode:'chapter',original_name:'lesson.docx'});
  ui.ctx.renderReviewWorkspace(); ui.ctx.renderWordReviewPanel();
  assert.match(ui.element('#review-toolbar').innerHTML,/确认并纳入章节交付/);
  assert.match(ui.element('#word-review-panel').innerHTML,/word-unit-save/);
  assert.match(ui.element('#word-review-panel').innerHTML,/word-file-replace/);
  assert.doesNotMatch(ui.element('#word-review-panel').innerHTML,/写入翻译记忆/);
});

test('pending Word synchronization remains read-only and must be confirmed first',()=>{
  const ui=setup({kind:'word',status:'published',sync_review:{sync_review_confirmed:false},original_name:'lesson.docx'});
  ui.ctx.renderReviewWorkspace(); ui.ctx.renderWordReviewPanel();
  assert.match(ui.element('#review-toolbar').innerHTML,/确认同步后 Word 交付/);
  assert.doesNotMatch(ui.element('#review-toolbar').innerHTML,/continueReview\(\)/);
  assert.match(ui.element('#word-review-panel').innerHTML,/同步后 Word 校验/);
});

test('published PPT keeps its existing Continue Review action',()=>{
  const ui=setup({kind:'powerpoint',status:'published',original_name:'lesson.pptx'});
  ui.ctx.renderReviewWorkspace();
  assert.match(ui.element('#review-toolbar').innerHTML,/continueReview\(\)/);
});

test('PPT text objects offer file replacement without the old memory or same-source buttons',async()=>{
  const ui=setup({kind:'powerpoint',status:'review',original_name:'lesson.pptx'});
  ui.ctx.api=async()=>({trusted:false,source:'',target:''});
  ui.ctx.object={id:'multi-paragraph'};
  vm.runInContext("reviewData={fileId:'ppt',page:1};reviewSelection=object;",ui.ctx);
  await ui.ctx.loadReviewAssist(ui.ctx.object);
  const html=ui.element('#ppt-review-assist').innerHTML;
  assert.match(html,/查找并替换（仅当前文件）/);
  assert.match(html,/加入全局术语库/);
  assert.doesNotMatch(html,/翻译记忆|应用到本文件的同源文本/);
});
