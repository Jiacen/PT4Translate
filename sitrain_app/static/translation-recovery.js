let chapterRetryInFlight = false;

function translationFailureMessage(error) {
  const text = String(error || '处理失败');
  if (/free allocated quota|BudgetLimitExceeded|Arrearage|BillOverdue/i.test(text)) return '翻译账号的预算或计费状态受限，请管理员检查阿里云控制台后再重试。';
  if (/429|insufficient_quota|Throttling/i.test(text)) return '翻译接口暂时达到请求次数或 Token 用量上限。请稍后重试；若反复出现，可在管理设置降低翻译速度。';
  if (/401|invalid_api_key/i.test(text)) return '翻译服务认证失败，请管理员检查 API Key 与接口地域后重试。';
  if (/timeout|timed out|ConnectionError/i.test(text)) return '连接翻译服务超时或中断，请检查网络后重试。';
  return text;
}

function showChapterProblem(chapterId) {
  const chapter = activeProject?.chapters.find(item => item.id === chapterId);
  const problems = (chapter?.files || []).filter(file => file.status === 'failed');
  const rows = problems.map(file => `<article class="translation-problem"><b>${esc(file.original_name)}</b><p>${esc(translationFailureMessage(file.error))}</p><details><summary>查看技术信息</summary><pre>${esc(file.error || '处理失败')}</pre></details></article>`).join('');
  form(`<div class="dialog-head"><h2>本章需要处理</h2><button type="button" onclick="$('#form-dialog').close()">×</button></div>${rows || '<p>请刷新后查看最新状态。</p>'}<p class="notice">仅重试本章失败文件，保留其他文件和人工校对。新版已保存的翻译请求会继续复用，无需删除或重新上传教材。</p><p id="chapter-retry-error" class="project-file-error" role="alert"></p><div class="project-file-dialog-actions"><button type="button" onclick="$('#form-dialog').close()">稍后处理</button><button type="button" class="primary" id="chapter-retry" onclick="retryChapterTranslation('${chapterId}')" ${problems.length ? '' : 'disabled'}>仅重试本章失败文件</button></div>`);
}

async function retryChapterTranslation(chapterId) {
  if (chapterRetryInFlight) return;
  chapterRetryInFlight = true;
  const controls = [...$('#dynamic-form').querySelectorAll('button')];
  controls.forEach(button => { button.disabled = true; });
  try {
    const result = await api(`/api/chapters/${chapterId}/retry-translation`, {method:'POST'});
    $('#form-dialog').close();
    await refreshAll();
    if (activeProject) await openProject(activeProject.id);
    toast(result.retried ? `已将 ${result.retried} 个失败文件重新排队${result.skipped_files?.length ? '，其余文件需检查原件或继续校对' : ''}` : '文件已在队列中或已完成，无需重复提交');
  } catch (error) {
    const notice = $('#chapter-retry-error');
    if (notice) notice.textContent = error.message;
  } finally {
    chapterRetryInFlight = false;
    controls.forEach(button => { if (button.isConnected) button.disabled = false; });
  }
}
$('#form-dialog').addEventListener('cancel', event => { if (chapterRetryInFlight) event.preventDefault(); });

function providerSpeedSettings(provider) {
  if (provider.protocol !== 'qwen_mt') return '';
  const config = provider.config || {};
  return `<details class="provider-speed"><summary>翻译速度与限流</summary><p>同一台电脑的 Word、PPT 等文件共用这些上限。Token 预算包含输入、翻译上下文和输出；数值越低，翻译越慢。</p><label>每分钟请求次数<input data-k="rpm" type="number" min="1" max="60000" value="${Number(config.rpm ?? 60)}"></label><label>每分钟 Token 预算<input data-k="tpm" type="number" min="1000" max="100000000" value="${Number(config.tpm ?? 18000)}"></label><label>文件内并发数<input data-k="concurrency" type="number" min="1" max="8" value="${Number(config.concurrency ?? 4)}"></label><label>单次译文长度上限（Token）<input data-k="max_output_tokens" type="number" min="256" max="8192" value="${Number(config.max_output_tokens ?? 8192)}"></label><small>多台电脑仍共用云端账号额度，需要分配预算或使用统一排队入口。</small></details>`;
}
