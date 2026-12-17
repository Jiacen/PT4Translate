function progressDuration(seconds){
  if(seconds<60)return `${Math.max(1,Math.ceil(seconds))} 秒`;
  if(seconds<3600)return `${Math.ceil(seconds/60)} 分钟`;
  return `${(seconds/3600).toFixed(1)} 小时`;
}
function taskEta(task){
  const p=task.runtime||{};
  if(task.status==='queued')return '排队中，开始后估算';
  if(p.stage==='waiting')return p.wait_seconds?`等待接口额度，约 ${progressDuration(p.wait_seconds)}后继续`:'等待接口额度，暂不估算';
  if(p.stage==='building')return '正在生成完整文件和预览';
  if(p.stage==='quality')return '正在检查翻译质量';
  return p.eta_seconds!=null?`预计翻译剩余约 ${progressDuration(p.eta_seconds)}`:'正在估算剩余时间';
}
function fileProgress(file){
  const p=file.translation_progress;
  if(!p)return file.status==='preflight'?'<small class="file-translation-progress">正在解析文件，暂不估算</small>':'';
  const percent=Math.min(99,Math.max(0,p.percent||0));
  const task={runtime:p,status:p.stage==='queued'?'queued':'running'};
  return `<div class="file-translation-progress" role="status"><div><b>${percent}%</b><span>${p.total?`${p.done}/${p.total} 条 · `:''}${esc(taskEta(task))}</span></div><div class="progress-track" role="progressbar" aria-label="${esc(file.original_name)}翻译进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"><span style="width:${percent}%"></span></div>${p.detail?`<small>${esc(p.detail)}</small>`:''}</div>`;
}
