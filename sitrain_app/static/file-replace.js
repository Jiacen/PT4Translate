let fileReplaceDialog=null;
$('#form-dialog').addEventListener('cancel',event=>{if(fileReplaceDialog?.busy)event.preventDefault()});

function openFileReplace(){
  if(!activeFile||!activeFileDetail)return;
  if(activeFileDetail.status!=='review')return toast('请先点击“继续校对”',true);
  if(reviewDirty||reviewSaving)return toast('请先保存当前修改，再执行查找替换',true);
  fileReplaceDialog={fileId:activeFile,page:activePage,busy:false,preview:null};
  form(`<div class="dialog-head"><h2>查找并替换（仅当前文件）</h2><button type="button" onclick="$('#form-dialog').close()">×</button></div><p class="notice">只修改 <b>${esc(activeFileDetail.original_name)}</b> 中的可编辑文字。图片中的文字和图表数据不参与本次替换。请先预览，再确认替换。</p><div class="form-grid"><label>查找内容<input id="file-replace-find" maxlength="1000" placeholder="例如：变频器"></label><label>替换为<input id="file-replace-with" maxlength="2000" placeholder="填写当前文档采用的译法"></label></div><label class="file-replace-case"><input type="checkbox" id="file-replace-case" checked> 区分大小写</label><button type="button" id="file-replace-preview" onclick="previewFileReplace()">预览命中位置与数量</button><p id="file-replace-error" role="alert"></p><div id="file-replace-results" aria-live="polite"></div><button type="button" id="file-replace-confirm" class="primary full" onclick="applyFileReplace()" disabled>确认替换，仅修改当前文件</button>`);
  for(const id of ['#file-replace-find','#file-replace-with','#file-replace-case'])$(id).oninput=()=>{
    if(fileReplaceDialog?.busy)return;
    fileReplaceDialog.preview=null;
    $('#file-replace-confirm').disabled=true;
    $('#file-replace-results').innerHTML='查找条件已变化，请重新预览。';
  };
}

function fileReplaceControls(busy){
  for(const el of $('#dynamic-form').querySelectorAll('button,input'))el.disabled=busy;
  $('#file-replace-confirm').disabled=busy||!fileReplaceDialog?.preview?.match_count;
}

function fileReplaceSnippet(text,find,caseSensitive,anchor=null){
  const where=anchor??(caseSensitive?text.indexOf(find):text.toLowerCase().indexOf(find.toLowerCase()));
  const start=Math.max(0,where-80),end=Math.min(text.length,Math.max(240,where+find.length+100));
  return esc((start?'…':'')+text.slice(start,end)+(end<text.length?'…':''));
}

async function previewFileReplace(){
  const state=fileReplaceDialog;
  if(!state||state.busy)return;
  const body={find_text:$('#file-replace-find').value,replace_text:$('#file-replace-with').value,case_sensitive:$('#file-replace-case').checked};
  if(!body.find_text)return $('#file-replace-error').textContent='请填写要查找的词或短语。';
  state.busy=true;state.preview=null;fileReplaceControls(true);$('#file-replace-error').textContent='';
  $('#file-replace-results').textContent='正在查找当前文件…';
  try{
    const result=await api(`/api/files/${state.fileId}/replace/preview`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    state.preview={...result,body};
    $('#file-replace-results').innerHTML=`<p><b>命中 ${result.match_count} 处，涉及 ${result.paragraph_count} 个段落。</b>${result.paragraph_count>result.shown?`下方显示前 ${result.shown} 段。`:''}</p><div class="file-replace-results">${result.items.map(item=>`<article><b>${esc(item.location)} · ${item.count} 处</b><div class="file-replace-compare"><div><small>修改前</small><p>${fileReplaceSnippet(item.before,body.find_text,body.case_sensitive)}</p></div><div><small>修改后</small><p>${fileReplaceSnippet(item.after,body.replace_text,body.case_sensitive,body.case_sensitive?item.before.indexOf(body.find_text):item.before.toLowerCase().indexOf(body.find_text.toLowerCase()))}</p></div></div></article>`).join('')}</div>`;
  }catch(error){$('#file-replace-error').textContent=error.message;$('#file-replace-results').innerHTML=''}
  finally{state.busy=false;fileReplaceControls(false)}
}

async function applyFileReplace(){
  const state=fileReplaceDialog;
  if(!state||state.busy||!state.preview?.match_count)return;
  state.busy=true;fileReplaceControls(true);$('#file-replace-error').textContent='';
  try{
    const result=await api(`/api/files/${state.fileId}/replace/apply`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...state.preview.body,preview_token:state.preview.preview_token})});
    $('#form-dialog').close();fileReplaceDialog=null;
    toast(`已在当前文件替换 ${result.replaced} 处；保存为新的校对版本，请检查后发布`);
    await refreshAll();await selectFile(state.fileId,state.page);
  }catch(error){
    $('#file-replace-error').textContent=error.message;
    if(error.status===409)state.preview=null;
  }finally{state.busy=false;if(fileReplaceDialog===state)fileReplaceControls(false)}
}
