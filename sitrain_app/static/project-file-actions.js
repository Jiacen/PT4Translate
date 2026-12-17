let projectFileMutation = false;
$('#form-dialog').addEventListener('cancel', event => { if (projectFileMutation) event.preventDefault(); });
function lockProjectFileControls() {
  const controls = [...$('#dynamic-form').querySelectorAll('button')].map(button => [button, button.disabled]);
  controls.forEach(([button]) => { button.disabled = true; });
  return () => controls.forEach(([button, disabled]) => { if (button.isConnected) button.disabled = disabled; });
}

function projectFileRow(file) {
  const busy = file.status === 'preflight' || state.tasks.some(task => task.file_id === file.id && ['queued','running'].includes(task.status));
  return `<div class="project-file-row">${fileRow(file)}<button type="button" class="danger project-file-delete" onclick="requestProjectFileDelete('${file.id}')" title="${busy ? '正在处理，完成后可删除' : '单独删除此教材文件'}" ${busy ? 'disabled' : ''}>删除</button></div>`;
}

function requestProjectFileDelete(fileId) {
  const file = activeProject?.chapters.flatMap(chapter => chapter.files).find(item => item.id === fileId);
  if (!file || projectFileMutation) return;
  form(`<div class="dialog-head"><h2>删除单个教材文件</h2><button type="button" onclick="$('#form-dialog').close()">×</button></div><p>请确认要删除的文件：</p><p class="project-file-name"><strong>${esc(file.original_name)}</strong></p><p class="notice">只移除这一份文件，同章其他文件会保留。原文件、译文和校对记录暂存在“已删除文件”中，可恢复。</p><p>如该文件参与 Word/PPT 图片同步，对应关系会暂时停用。</p><p id="project-file-error" class="project-file-error" role="alert"></p><div class="project-file-dialog-actions"><button type="button" onclick="$('#form-dialog').close()">取消</button><button type="button" class="danger" id="project-file-confirm" onclick="deleteProjectFile('${activeProject.id}','${fileId}')">删除此文件</button></div>`);
}

function clearRemovedFileReview(fileId) {
  if (activeFile !== fileId) return;
  activeFile = null; activeFileDetail = null; activePage = 1;
  if (typeof reviewRequest !== 'undefined') { reviewRequest++; reviewData = null; reviewSelection = null; wordReviewUnits = []; wordSelectedUnitId = null; }
  $('#review-toolbar').innerHTML = '<div><h3>文件已删除</h3><small>可在教材项目的“已删除文件”中恢复。</small></div>';
  $('#preview').innerHTML = '<div class="preview-empty"><b>请选择其他文件</b></div>';
  $('#slide-list').innerHTML = '<span class="empty">选择文件后显示页面</span>';
}

async function deleteProjectFile(projectId, fileId) {
  if (projectFileMutation) return;
  projectFileMutation = true;
  const unlock = lockProjectFileControls();
  const button = $('#project-file-confirm');
  if (button) { button.disabled = true; button.textContent = '正在删除…'; }
  try {
    await api(`/api/projects/${projectId}/files/${fileId}`, {method:'DELETE'});
    clearRemovedFileReview(fileId);
    $('#form-dialog').close();
    await refreshAll();
    if (activeProject?.id === projectId) await openProject(projectId);
    toast('文件已删除，可在“已删除文件”中恢复');
  } catch (error) {
    $('#project-file-error').textContent = error.message;
    if (button) { button.disabled = false; button.textContent = '删除此文件'; }
  } finally { projectFileMutation = false; unlock(); }
}

async function showDeletedProjectFiles(projectId) {
  try {
    const data = await api(`/api/projects/${projectId}/deleted-files`);
    form(`<div class="dialog-head"><h2>已删除文件（${data.files.length}）</h2><button type="button" onclick="$('#form-dialog').close()">×</button></div><p class="notice">恢复后保留原来的译文、校对和版本记录。</p><div class="project-trash-list">${data.files.map(file => `<article><div><b>${esc(file.original_name)}</b><small>${esc(file.chapter_name)} · ${esc(new Date(file.deleted_at).toLocaleString())}</small></div><button type="button" onclick="restoreProjectFile('${projectId}','${file.id}',this)">恢复</button></article>`).join('') || '<p class="empty">暂无已删除文件</p>'}</div><p id="project-file-error" class="project-file-error" role="alert"></p>`);
  } catch (error) { toast(error.message,true); }
}

async function restoreProjectFile(projectId, fileId, button) {
  if (projectFileMutation) return;
  projectFileMutation = true;
  const unlock = lockProjectFileControls();
  button.disabled = true; button.textContent = '正在恢复…';
  try {
    await api(`/api/projects/${projectId}/files/${fileId}/restore`, {method:'POST'});
    await refreshAll();
    if (activeProject?.id === projectId) await openProject(projectId);
    await showDeletedProjectFiles(projectId);
    toast('文件已恢复，原有翻译和校对记录已保留');
  } catch (error) {
    $('#project-file-error').textContent = error.message;
    button.disabled = false; button.textContent = '恢复';
  } finally { projectFileMutation = false; unlock(); }
}
