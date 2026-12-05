const $ = (selector) => document.querySelector(selector)
let tasks = []
let currentRun = null
let currentReview = null
let reviewAutoRunning = false
let reviewStopRequested = false
let reviewNotesSessionId = null
let externalDocumentFile = null
let externalCodeFiles = []
let externalCodeFolderFiles = []
let project = null
let activeMode = 'sample'
let benchmarkItem = null
const activeBenchmarkFollows = new Set()

async function api(path, options = {}) {
  const response = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...options })
  if (!response.ok) {
    let message = `请求失败（${response.status}）`
    try { message = (await response.json()).detail || message } catch (_) {}
    throw new Error(message)
  }
  return response.json()
}

function notice(message) {
  const dialog = $('#notice-dialog')
  const box = $('#notice')
  box.textContent = message || ''
  if (message) {
    if (!dialog.open) dialog.showModal()
  } else if (dialog.open) {
    dialog.close()
  }
}

function runLabel(run) {
  if (run.mode === 'review_cycle') return ({ ready_review: '待复评', needs_response: '待开发回应', no_findings: '本轮无新意见', limit_reached: '达到轮次上限' }[run.state] || '评审中')
  if (run.classification?.code === 'agent_error' &&
      run.classification.detail?.startsWith('无法下载 x86 评测镜像')) return '环境准备失败'
  return run.classification?.label || run.state
}

function task() { return tasks.find((item) => item.id === $('#task-select').value) }

function showTask() {
  const item = task()
  if (!item) return
  $('#task-issue').textContent = item.issue
  $('#source-path').textContent = item.source_path
  $('#source-code').textContent = item.source
}

function testMeta(result) {
  if (!result) return '—'
  return `退出码 ${result.exit_code} · ${result.duration_ms} ms`
}

function resetResult(mode) {
  const state = $('#run-state')
  state.textContent = '尚未运行'
  state.className = 'tag muted'
  $('#run-note').textContent = mode === 'project'
    ? '正在处理已导入的项目。可以直接检查语法或点击“让模型提出修改”，补充描述可留空。'
    : '运行后将在这里显示修复前后的测试结果与代码改动。'
  $('#before-meta').textContent = '—'
  $('#after-meta').textContent = '—'
  $('#before-output').textContent = '等待运行'
  $('#after-output').textContent = '等待运行'
  $('#diff-output').textContent = '等待运行'
  $('#classification').textContent = '等待运行'
  $('#model-metrics').textContent = '尚未调用模型'
  $('#test-proposal').hidden = true
  $('#test-project').hidden = true
  $('#test-availability').hidden = true
  $('#download-report').hidden = true
  $('#start-review-button').hidden = true
  $('#run-knowledge').hidden = true
  currentRun = null
}

function showInsights(run) {
  const result = run.classification
  $('#classification').textContent = result ? `${result.label}：${result.detail}` : '尚无分类'
  const metrics = run.model_metrics
  $('#model-metrics').textContent = metrics
    ? `${metrics.model} · ${metrics.duration_ms} ms${metrics.api_calls == null ? '' : ` · ${metrics.api_calls} 次调用`} · 输入 ${metrics.input_tokens ?? '未记录'} / 输出 ${metrics.output_tokens ?? '未记录'} token · ${metrics.cost_usd == null ? '费用未估算' : `$${metrics.cost_usd} 估算`}`
    : (run.state === 'no_change' ? '无需修复，未调用模型' : '示例补丁，未调用模型')
  const report = $('#download-report')
  report.hidden = !run.id
  report.href = `/api/runs/${run.id}/report`
  report.setAttribute('download', `aicoding-${run.id}.html`)
}

function setMode(mode, reset = true) {
  activeMode = mode
  $('#project-workspace').hidden = mode !== 'project'
  $('#sample-workspace').hidden = mode !== 'sample'
  $('#task-heading').textContent = mode === 'project' ? '处理已上传项目' : '选择内置示例任务'
  $('#task-mode-tag').textContent = mode === 'project' ? '已上传项目' : '内置示例'
  $('#result-heading').textContent = mode === 'project' ? '项目修改与检查' : '修复与评测'
  $('#before-title').textContent = mode === 'project' ? '修改前语法' : '修复前测试'
  $('#after-title').textContent = mode === 'project' ? '修改后语法' : '修复后测试'
  $('#use-project-button').hidden = !project || mode === 'project'
  if (reset) resetResult(mode)
}

function syntaxText(report) {
  if (!report) return '尚未检查'
  return `${report.checked_files} 个 Python 文件；${report.errors.length} 个语法错误。\n${report.errors.map((error) => `${error.path}:${error.line} ${error.message}`).join('\n') || '语法检查通过。'}`
}

function showRun(run) {
  setMode('sample', false)
  currentRun = run
  const state = $('#run-state')
  const labels = { passed: '测试通过', failed: '测试未通过', proposed: '待人工确认' }
  state.textContent = labels[run.state] || run.state
  state.className = `tag ${run.state}`
  $('#run-note').textContent = run.note || ''
  $('#before-meta').textContent = testMeta(run.before)
  $('#before-output').textContent = run.before?.output || '—'
  $('#after-meta').textContent = testMeta(run.after)
  $('#after-output').textContent = run.after?.output || '尚未运行模型提案的测试'
  $('#diff-output').textContent = run.diff || run.proposal || '—'
  $('#test-proposal').hidden = !(run.mode === 'model' && run.state === 'proposed')
  $('#test-proposal').disabled = !window.dockerTestReady
  $('#test-proposal').title = window.dockerTestReady ? '' : '请先按 README 启动 Docker 并构建测试镜像'
  $('#test-project').hidden = true
  $('#start-review-button').hidden = true
  $('#test-availability').hidden = true
  showInsights(run)
  renderKnowledgeMatches(run.knowledge, '#run-knowledge', '#run-knowledge-mode', '#run-knowledge-hits')
}

function hasProjectTests(loaded) {
  return !!loaded?.files?.some((path) => {
    const parts = path.split('/')
    return parts.includes('tests') && /^test_.*\.py$/.test(parts.at(-1))
  })
}

function showProjectRun(run) {
  setMode('project', false)
  if (run.retrieval) showRetrieval(run.retrieval)
  renderKnowledgeMatches(run.knowledge, '#project-knowledge', '#project-knowledge-mode', '#project-knowledge-hits')
  $('#run-knowledge').hidden = true
  currentRun = run
  const tested = !!run.test_after
  const noChange = run.state === 'no_change'
  $('#run-state').textContent = noChange ? '无需语法修复' : tested ? (run.state === 'passed' ? '测试通过' : '测试未通过') : (run.after?.passed ? '语法通过' : '有语法错误')
  $('#run-state').className = `tag ${noChange ? 'passed' : tested ? run.state : (run.after?.passed ? 'passed' : 'failed')}`
  $('#run-note').textContent = run.note || ''
  $('#before-meta').textContent = tested ? testMeta(run.test_before) : '原始文件'
  $('#before-output').textContent = tested ? run.test_before.output : syntaxText(run.before)
  $('#after-meta').textContent = tested ? testMeta(run.test_after) : noChange ? '未修改，与原始文件相同' : '模型补丁的临时副本'
  $('#after-output').textContent = tested ? run.test_after.output : syntaxText(run.after)
  $('#before-title').textContent = tested ? '修复前测试' : '修改前语法'
  $('#after-title').textContent = tested ? '修复后测试' : '修改后语法'
  $('#diff-output').textContent = run.diff || (noChange ? '无需语法修复，未生成补丁。' : '模型未产生代码改动')
  $('#test-proposal').hidden = true
  $('#start-review-button').hidden = !run.proposal
  const canTest = !!run.after?.passed && !!run.proposal && !tested
  const hasTests = project?.id === run.task_id && hasProjectTests(project)
  $('#test-project').hidden = !canTest || !hasTests || !window.dockerTestReady
  $('#test-project').disabled = !window.dockerTestReady
  const availability = $('#test-availability')
  availability.hidden = !canTest || (hasTests && window.dockerTestReady)
  availability.textContent = !hasTests
    ? '当前上传项目没有 tests/test_*.py，无法运行项目测试。请上传含 pytest 测试的完整项目；语法通过不能证明修复正确。'
    : 'Docker 测试环境未就绪，请先启动 Docker 并构建测试镜像。'
  showInsights(run)
  $('.result-card').scrollIntoView({ behavior: 'smooth', block: 'nearest' })
}

async function showHistoryRun(run) {
  if (run.mode === 'review_cycle') {
    try {
      if (run.scope === 'project') {
        if (!project || project.id !== run.task_id) showImportedProject(await api(`/api/projects/${run.task_id}`))
        $('#project-issue').value = run.issue || ''
        setMode('project', false)
      } else {
        const origin = await api(`/api/runs/${run.origin_run_id}`)
        await showHistoryRun(origin)
      }
      showReview(run)
      $('#review-card').scrollIntoView({ behavior: 'smooth', block: 'nearest' })
    } catch (error) { notice(error.message) }
    return
  }
  if (run.mode === 'benchmark' || run.mode === 'benchmark_agent') {
    const item = [...document.querySelectorAll('.benchmark-item')].find((button) => button.dataset.benchmarkId === run.task_id)
    item?.click()
    showBenchmarkRun(run)
    if (run.state === 'failed' && !run.error_knowledge && run.classification?.detail) {
      try {
        const cases = await api('/api/knowledge/search', { method: 'POST',
          body: JSON.stringify({ query: run.classification.detail }) })
        if (benchmarkItem?.id === run.task_id) {
          renderKnowledgeMatches(cases, '#benchmark-knowledge', '#benchmark-knowledge-mode', '#benchmark-knowledge-hits')
        }
      } catch (_) {}
    }
    $('#benchmark-detail').scrollIntoView({ behavior: 'smooth', block: 'nearest' })
    return
  }
  if (run.mode !== 'imported_model') {
    $('#task-select').value = run.task_id
    showTask()
    showRun(run)
    return
  }
  try {
    if (!project || project.id !== run.task_id) showImportedProject(await api(`/api/projects/${run.task_id}`))
    $('#project-file').value = run.source_path
    await showProjectFile()
    $('#project-issue').value = run.issue || ''
    showProjectRun(run)
  } catch (error) { notice(error.message) }
}

async function refreshHistory() {
  const runs = await api('/api/runs')
  const list = $('#history')
  list.replaceChildren()
  if (!runs.length) { list.textContent = '暂无记录。先运行一个示例任务。'; return }
  for (const run of runs) {
    const button = document.createElement('button')
    button.className = 'history-item'
    const left = document.createElement('span')
    const title = document.createElement('strong')
    title.textContent = ['imported_model', 'review_cycle'].includes(run.mode) ? `${run.project_name} / ${run.source_path}` : (tasks.find((item) => item.id === run.task_id)?.title || run.task_id)
    const detail = document.createElement('small')
    detail.textContent = `${run.mode === 'example' ? '示例补丁' : run.mode === 'imported_model' ? '导入项目模型提案' : run.mode === 'review_cycle' ? 'AI 代码评审闭环' : run.mode === 'benchmark' ? 'SWE-bench 官方评测' : run.mode === 'benchmark_agent' ? (run.rag_enabled ? 'Agent + RAG' : '普通 Agent') : '模型提案'} · ${new Date(run.created_at).toLocaleString('zh-CN')}`
    const right = document.createElement('em')
    right.textContent = run.mode === 'review_cycle' || run.classification ? runLabel(run) : ({ passed: '通过', failed: '未通过', proposed: '待测试', syntax_ok: '语法通过', syntax_failed: '语法错误' }[run.state] || run.state)
    left.append(title, detail)
    button.append(left, right)
    button.onclick = () => showHistoryRun(run)
    list.append(button)
  }
}

async function showProjectFile() {
  if (!project) return
  const path = $('#project-file').value
  const file = await api(`/api/projects/${project.id}/file?path=${encodeURIComponent(path)}`)
  $('#project-path').textContent = path
  $('#project-source').textContent = file.content
}

function showImportedProject(loaded) {
  const previousId = project?.id
  project = loaded
  $('#retrieval-panel').hidden = true
  $('#project-knowledge').hidden = true
  if (previousId !== loaded.id) $('#project-issue').value = ''
  sessionStorage.setItem('aicoding-project-id', loaded.id)
  $('#project-status').textContent = `已导入 ${loaded.name}：${loaded.files.length} 个文件，其中 ${loaded.python_files.length} 个 Python 文件。本机保存路径：data/projects/${loaded.id}`
  $('#review-start-project').disabled = false
  $('#review-project-ready').textContent = `已选择 ${loaded.files.length} 个文件；可以直接运行整项目评审。`
  const select = $('#project-file')
  select.replaceChildren()
  for (const path of loaded.python_files) {
    const option = document.createElement('option')
    option.value = path
    option.textContent = path
    select.append(option)
  }
  $('#project-model-button').disabled = !window.modelConfigured
  $('#project-model-hint').textContent = window.modelConfigured
    ? 'AI 已配置。模型会收到所选文件全文；RAG 只补充其他文件的相关片段。生成补丁后可在 Docker 就绪时运行项目 pytest。'
    : '尚未配置 AI 模型。可以先浏览文件和检查语法；模型设置方法见 README。'
  setMode('project')
  showProjectFile().catch((error) => notice(error.message))
}

async function importZip(file) {
  if (!file) return
  notice('')
  if (file.size > 30 * 1024 * 1024) { notice('ZIP 文件不能超过 30 MB'); return }
  $('#project-status').textContent = '正在导入 ZIP…'
  try {
    const loaded = await api('/api/projects/zip', { method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: file })
    showImportedProject(loaded)
  } catch (error) { notice(error.message); $('#project-status').textContent = '导入失败，请检查文件格式。' }
  $('#zip-input').value = ''
}

async function importFolder(fileList) {
  if (!fileList.length) return
  notice('')
  const allowed = new Set(['py', 'md', 'txt', 'toml', 'yaml', 'yml', 'json', 'ini', 'cfg', 'js', 'jsx', 'ts', 'tsx', 'html', 'css'])
  const selected = [...fileList].filter((file) => allowed.has(file.name.split('.').pop().toLowerCase()) &&
    !file.webkitRelativePath.split('/').some((part) => ['.git', '.venv', 'venv', 'node_modules', '__pycache__', '.pytest_cache', 'dist', 'build', 'logs', 'checkpoints', 'outputs'].includes(part)))
  if (selected.length > 500 || selected.some((file) => file.size > 1024 * 1024) || selected.reduce((sum, file) => sum + file.size, 0) > 50 * 1024 * 1024) {
    notice('文件夹超过限制：最多 500 个支持的文件，总计 50 MB，单文件 1 MB。')
    return
  }
  $('#project-status').textContent = '正在读取文件夹…'
  try {
    const files = await Promise.all(selected.map(async (file) => ({ path: file.webkitRelativePath, content: await file.text() })))
    const loaded = await api('/api/projects/folder', { method: 'POST', body: JSON.stringify({ name: fileList[0].webkitRelativePath.split('/')[0], files }) })
    showImportedProject(loaded)
  } catch (error) { notice(error.message); $('#project-status').textContent = '导入失败，请检查文件内容。' }
  $('#folder-input').value = ''
}

async function importSingle(file) {
  if (!file) return
  notice('')
  if (!file.name.toLowerCase().endsWith('.py') || file.size > 1024 * 1024) {
    notice('请选择不超过 1 MB 的 .py 文件。')
    return
  }
  $('#project-status').textContent = '正在读取代码文件…'
  try {
    const loaded = await api('/api/projects/folder', { method: 'POST', body: JSON.stringify({ name: file.name, files: [{ path: file.name, content: await file.text() }] }) })
    showImportedProject(loaded)
  } catch (error) { notice(error.message); $('#project-status').textContent = '导入失败，请检查文件内容。' }
  $('#single-input').value = ''
}

async function checkProjectSyntax() {
  if (!project) return
  notice('')
  try {
    const result = await api(`/api/projects/${project.id}/syntax`)
    setMode('project', false)
    $('#run-state').textContent = result.passed ? '语法通过' : '有语法错误'
    $('#run-state').className = `tag ${result.passed ? 'passed' : 'failed'}`
    $('#run-note').textContent = result.note
    $('#before-meta').textContent = '已上传项目'
    $('#before-output').textContent = syntaxText(result)
    $('#after-meta').textContent = result.passed ? '无需语法修复' : '尚未请求模型修改'
    $('#after-output').textContent = result.passed
      ? '原项目语法检查通过，无需生成语法修复补丁。'
      : '点击“让模型提出修改”后，在这里查看修改后的语法检查。'
    $('#diff-output').textContent = result.passed ? '无需语法修复，尚未修改代码。' : '尚未请求模型修改。'
    $('#classification').textContent = result.passed
      ? '未发现语法错误，无需语法修复；逻辑问题仍需测试或运行日志验证。'
      : '仅完成语法检查；尚未提出补丁。'
    $('#model-metrics').textContent = '尚未调用模型'
    $('#test-proposal').hidden = true
    $('#test-project').hidden = true
    $('#download-report').hidden = true
  } catch (error) { notice(error.message) }
}

function showRetrieval(result) {
  renderRetrieval(result, '#retrieval-panel', '#retrieval-mode', '#retrieval-hits')
  renderKnowledgeMatches(result.knowledge, '#project-knowledge', '#project-knowledge-mode', '#project-knowledge-hits')
}

function renderKnowledgeMatches(result, panelId, modeId, hitsId) {
  const panel = $(panelId)
  panel.hidden = !result
  if (!result) return
  $(modeId).textContent = `${result.mode} · 案例库 ${result.total_cases} 条 · 命中 ${result.hits.length} 条${result.warning ? ` · 向量检索不可用：${result.warning}` : ''}`
  const list = $(hitsId)
  list.replaceChildren()
  if (!result.hits.length) { list.textContent = '没有匹配的报错案例，请根据实际日志分析。'; return }
  for (const hit of result.hits) {
    const details = document.createElement('details')
    details.className = 'knowledge-hit'
    const title = document.createElement('summary')
    title.textContent = `${hit.title} · ${hit.verified ? '已验证' : '未验证，仅供参考'} · ${hit.semantic_score == null ? `关键词 ${hit.lexical_score}` : `语义 ${hit.semantic_score}`}`
    const body = document.createElement('p')
    body.textContent = `错误特征：${hit.error_pattern}\n可能原因：${hit.cause}\n处理方法：${hit.solution}\n来源：${hit.source || '未填写'}`
    details.append(title, body)
    list.append(details)
  }
}

async function loadKnowledgeCases() {
  const cases = await api('/api/knowledge/cases')
  $('#knowledge-count').textContent = `${cases.length} 条案例`
  const list = $('#knowledge-list')
  list.replaceChildren()
  for (const item of cases) {
    const card = document.createElement('div')
    card.className = 'knowledge-item'
    const title = document.createElement('strong')
    title.textContent = item.title
    const status = document.createElement('small')
    status.textContent = `${item.auto_generated ? '自动归纳 · ' : ''}${item.verified ? '已验证' : '未验证，仅供参考'} · ${item.error_pattern}`
    const summary = document.createElement('p')
    summary.textContent = item.solution
    const edit = document.createElement('button')
    edit.type = 'button'
    edit.className = 'secondary'
    edit.textContent = '编辑'
    edit.onclick = () => editKnowledgeCase(item)
    card.append(title, status, summary, edit)
    list.append(card)
  }
}

function editKnowledgeCase(item = null) {
  $('#knowledge-form').hidden = false
  for (const field of ['id', 'title', 'cause', 'solution', 'source']) {
    $(`#knowledge-${field}`).value = item?.[field] || ''
  }
  $('#knowledge-pattern').value = item?.error_pattern || ''
  $('#knowledge-verified').checked = !!item?.verified
  $('#knowledge-form').scrollIntoView({ behavior: 'smooth', block: 'nearest' })
}

async function saveKnowledgeCase(event) {
  event.preventDefault()
  const payload = {
    id: $('#knowledge-id').value || null,
    title: $('#knowledge-title').value.trim(),
    error_pattern: $('#knowledge-pattern').value.trim(),
    cause: $('#knowledge-cause').value.trim(),
    solution: $('#knowledge-solution').value.trim(),
    source: $('#knowledge-source').value.trim(),
    verified: $('#knowledge-verified').checked
  }
  try {
    await api('/api/knowledge/cases', { method: 'POST', body: JSON.stringify(payload) })
    $('#knowledge-form').hidden = true
    notice('案例已保存；下次检索会使用更新后的内容。')
    await loadKnowledgeCases()
  } catch (error) { notice(error.message) }
}

function renderRetrieval(result, panelId, modeId, listId) {
  $(panelId).hidden = false
  $(modeId).textContent = `${result.mode} · 共索引 ${result.total_chunks} 个代码片段${result.scope_note ? ` · ${result.scope_note}` : ''}${result.warning ? ` · 向量检索暂不可用：${result.warning}` : ''}`
  const list = $(listId)
  list.replaceChildren()
  if (!result.hits.length) {
    list.textContent = '没有额外代码片段。若要让 RAG 发挥作用，请上传包含相关调用、实现或测试文件的项目。'
  }
  for (const hit of result.hits) {
    const item = document.createElement('details')
    const title = document.createElement('summary')
    title.textContent = `${hit.path}:${hit.start_line}-${hit.end_line} · ${hit.symbol} · 关键词 ${hit.lexical_score}${hit.semantic_score == null ? '' : ` · 语义 ${hit.semantic_score}`}`
    const code = document.createElement('pre')
    code.className = 'code'
    code.textContent = hit.content
    item.append(title, code)
    list.append(item)
  }
}

async function searchProject() {
  if (!project) return
  const query = $('#project-issue').value.trim()
  const button = $('#project-search-button')
  button.disabled = true
  button.textContent = '检索中…'
  try {
    showRetrieval(await api(`/api/projects/${project.id}/search`, { method: 'POST',
      body: JSON.stringify({ query, source_path: $('#project-file').value }) }))
    notice('')
  } catch (error) { notice(error.message) }
  finally { button.disabled = false; button.textContent = '检索其他文件（RAG）' }
}

function projectFailure(message) {
  setMode('project', false)
  $('#run-state').textContent = '未完成'
  $('#run-state').className = 'tag failed'
  $('#run-note').textContent = message
  $('#before-meta').textContent = '已上传项目'
  $('#before-output').textContent = '原文件未修改。'
  $('#after-meta').textContent = '未生成结果'
  $('#after-output').textContent = '本次没有完成模型修改。'
  $('#diff-output').textContent = '没有可用的修改 Diff。'
  $('#test-proposal').hidden = true
  $('#test-project').hidden = true
  $('#test-availability').hidden = true
  $('#download-report').hidden = true
  $('.result-card').scrollIntoView({ behavior: 'smooth', block: 'nearest' })
}

async function proposeProject() {
  if (!project) return
  notice('')
  const issue = $('#project-issue').value.trim()
  const button = $('#project-model-button')
  button.disabled = true
  button.textContent = '检查中…'
  setMode('project', false)
  $('#run-state').textContent = '检查中'
  $('#run-state').className = 'tag proposed'
  $('#run-note').textContent = '正在检查所选文件是否需要语法修复；只有发现语法错误才会调用模型。'
  $('#before-meta').textContent = '已上传项目'
  $('#before-output').textContent = '正在检查原始文件…'
  $('#after-meta').textContent = '临时副本'
  $('#after-output').textContent = '等待检查结果…'
  $('#diff-output').textContent = '等待检查结果…'
  $('#test-proposal').hidden = true
  $('#test-project').hidden = true
  try {
    const run = await api(`/api/projects/${project.id}/propose`, { method: 'POST', body: JSON.stringify({ source_path: $('#project-file').value, issue }) })
    showProjectRun(run)
    await refreshHistory()
  } catch (error) {
    notice(error.message)
    projectFailure(`模型修改失败：${error.message}`)
    try {
      const cases = await api('/api/knowledge/search', { method: 'POST',
        body: JSON.stringify({ query: error.message }) })
      renderKnowledgeMatches(cases, '#project-knowledge', '#project-knowledge-mode', '#project-knowledge-hits')
    } catch (_) {}
  }
  finally { button.disabled = false; button.textContent = '让模型提出修改' }
}

async function act(path, body) {
  notice('')
  for (const button of ['#example-button', '#model-button', '#test-proposal']) $(button).disabled = true
  try {
    const run = await api(path, { method: 'POST', body: JSON.stringify(body) })
    showRun(run)
    await refreshHistory()
  } catch (error) { notice(error.message) }
  finally {
    $('#example-button').disabled = false
    $('#model-button').disabled = !window.modelConfigured
    $('#test-proposal').disabled = false
  }
}

async function testProject() {
  if (!currentRun || currentRun.mode !== 'imported_model') return
  const availability = $('#test-availability')
  if (!hasProjectTests(project)) {
    availability.hidden = false
    availability.textContent = '当前上传项目没有 tests/test_*.py，无法运行项目测试。请上传含 pytest 测试的完整项目。'
    return
  }
  const button = $('#test-project')
  button.disabled = true
  button.textContent = '容器测试中…'
  availability.hidden = false
  availability.textContent = '正在 Docker 中运行修复前后的项目测试，完成后会在下方显示日志。'
  notice('')
  try {
    const run = await api(`/api/projects/runs/${currentRun.id}/test`, { method: 'POST', body: '{}' })
    showProjectRun(run)
    await refreshHistory()
  } catch (error) {
    notice(error.message)
    availability.hidden = false
    availability.textContent = `项目测试未完成：${error.message}`
  }
  finally { button.textContent = '在 Docker 中运行项目测试'; button.disabled = !window.dockerTestReady }
}

async function loadBenchmark() {
  const items = await api('/api/benchmark/tasks')
  $('#benchmark-count').textContent = `${items.length} 个真实任务`
  const list = $('#benchmark-list')
  list.replaceChildren()
  for (const item of items) {
    const button = document.createElement('button')
    button.className = 'benchmark-item'
    button.dataset.benchmarkId = item.id
    const title = document.createElement('strong')
    title.textContent = item.id
    const sub = document.createElement('small')
    sub.textContent = `${item.repo} · 基准提交 ${item.base_commit.slice(0, 12)}`
    button.append(title, sub)
    button.onclick = () => {
      benchmarkItem = item
      const detail = $('#benchmark-detail')
      detail.hidden = false
      detail.replaceChildren()
      const heading = document.createElement('strong')
      heading.textContent = item.id
      const description = document.createElement('pre')
      description.textContent = item.issue
      const link = document.createElement('a')
      link.href = item.url
      link.target = '_blank'
      link.rel = 'noopener noreferrer'
      link.textContent = '查看原始 GitHub 问题'
      detail.append(heading, description, link)
      $('#benchmark-submit').hidden = false
      $('#benchmark-result').hidden = true
      $('#benchmark-learning-status').hidden = true
      $('#benchmark-metrics').hidden = true
      $('#benchmark-rag').hidden = true
      $('#benchmark-knowledge').hidden = true
      $('#benchmark-diff-wrap').hidden = true
      $('#benchmark-report').hidden = true
      $('#benchmark-cancel').hidden = true
      $('#benchmark-run').disabled = !window.benchmarkReady
      $('#benchmark-agent').disabled = !window.benchmarkAgentReady
      $('#benchmark-agent-baseline').disabled = !window.benchmarkAgentReady
      $('#benchmark-run-hint').textContent = window.benchmarkReady
        ? '运行可能下载大型镜像并持续较长时间；将使用你提交的补丁。'
        : `评测暂不可运行：${missingBenchmark(['docker_daemon', 'swebench'])}。安装步骤见 README。`
      $('#benchmark-agent-hint').textContent = window.benchmarkAgentReady
        ? 'Agent 会调用已配置的远程模型，可能产生费用；首次运行可能很久。'
        : `Agent 暂不可运行：${missingBenchmark(['docker_daemon', 'swebench', 'mini_agent', 'model'])}。`
      loadBenchmarkComparison(item.id).catch((error) => notice(error.message))
      api(`/api/benchmark/${encodeURIComponent(item.id)}/active`).then(({ run }) => {
        if (run && benchmarkItem?.id === item.id) followBenchmark(run).catch((error) => notice(error.message))
      }).catch((error) => notice(error.message))
    }
    list.append(button)
  }
}

function missingBenchmark(keys) {
  const names = { docker_daemon: 'Docker 服务未启动', swebench: '缺少 swebench',
    mini_agent: '缺少 mini-SWE-agent', model: '未配置模型' }
  return keys.filter((key) => !window.benchmarkEnvironment?.[key]).map((key) => names[key]).join('、') || '依赖检查未通过'
}

async function runBenchmark() {
  if (!benchmarkItem) return
  const patch = $('#benchmark-patch').value.trim()
  if (!patch.includes('diff --git ')) { notice('请先粘贴 Git diff 补丁'); return }
  if (!confirm('官方评测可能下载大型镜像并运行较长时间。确认提交此补丁吗？')) return
  for (const selector of ['#benchmark-run', '#benchmark-agent', '#benchmark-agent-baseline']) $(selector).disabled = true
  notice('')
  try {
    const run = await api('/api/benchmark/evaluate', { method: 'POST', body: JSON.stringify({ instance_id: benchmarkItem.id, patch }) })
    if (run.already_running) notice('该任务已有运行中的修复或评测，已显示原任务进度；没有重复启动。')
    await followBenchmark(run)
  } catch (error) { notice(error.message) }
  finally {
    if (!activeBenchmarkFollows.size) {
      $('#benchmark-run').disabled = !window.benchmarkReady
      $('#benchmark-agent').disabled = !window.benchmarkAgentReady
      $('#benchmark-agent-baseline').disabled = !window.benchmarkAgentReady
    }
  }
}

async function runBenchmarkAgent(useRag = true) {
  if (!benchmarkItem) return
  if (!confirm(`${useRag ? 'Agent + RAG' : '普通 Agent'} 将读取真实仓库、调用云模型并运行官方评测，可能产生费用并下载大型镜像。确认开始吗？`)) return
  for (const selector of ['#benchmark-agent', '#benchmark-agent-baseline', '#benchmark-run']) $(selector).disabled = true
  notice('')
  try {
    const run = await api('/api/benchmark/agent', { method: 'POST', body: JSON.stringify({ task_id: benchmarkItem.id, use_rag: useRag }) })
    if (run.already_running) notice(`该任务已有运行中的${run.mode === 'benchmark_agent' ? ' Agent 修复' : '官方评测'}，已显示原任务进度；没有重复启动。`)
    await followBenchmark(run)
  } catch (error) { notice(error.message) }
  finally {
    if (!activeBenchmarkFollows.size) {
      $('#benchmark-agent').disabled = !window.benchmarkAgentReady
      $('#benchmark-agent-baseline').disabled = !window.benchmarkAgentReady
      $('#benchmark-run').disabled = !window.benchmarkReady
    }
  }
}

async function cancelBenchmark() {
  const button = $('#benchmark-cancel')
  const runId = button.dataset.runId
  if (!runId || !confirm('确定中断本次修复或评测吗？正在运行的进程会被停止，本次不会产生完整评测结果。')) return
  button.disabled = true
  try {
    const run = await api(`/api/benchmark/runs/${encodeURIComponent(runId)}/cancel`, { method: 'POST', body: '{}' })
    showBenchmarkRun(run)
    await refreshHistory()
    if (benchmarkItem?.id === run.task_id) await loadBenchmarkComparison(run.task_id)
  } catch (error) { notice(error.message) }
  finally { button.disabled = false }
}

async function followBenchmark(initial) {
  if (activeBenchmarkFollows.has(initial.id)) return
  activeBenchmarkFollows.add(initial.id)
  for (const selector of ['#benchmark-agent', '#benchmark-agent-baseline', '#benchmark-run']) $(selector).disabled = true
  let run = initial
  try {
    showBenchmarkRun(run)
    await refreshHistory()
    while (run.state === 'running') {
      await new Promise((resolve) => setTimeout(resolve, 3000))
      run = await api(`/api/runs/${run.id}`)
      if (benchmarkItem?.id === run.task_id) showBenchmarkRun(run)
    }
    await refreshHistory()
    if (benchmarkItem?.id === run.task_id) await loadBenchmarkComparison(run.task_id)
    await loadKnowledgeCases()
  } finally {
    activeBenchmarkFollows.delete(initial.id)
    if (!activeBenchmarkFollows.size) {
      $('#benchmark-agent').disabled = !window.benchmarkAgentReady
      $('#benchmark-agent-baseline').disabled = !window.benchmarkAgentReady
      $('#benchmark-run').disabled = !window.benchmarkReady
    }
  }
}

async function loadBenchmarkComparison(taskId) {
  const comparison = await api(`/api/benchmark/${encodeURIComponent(taskId)}/comparison`)
  if (benchmarkItem?.id !== taskId) return
  const box = $('#benchmark-comparison')
  const rows = $('#benchmark-comparison-rows')
  rows.replaceChildren()
  box.hidden = !comparison.baseline && !comparison.rag
  for (const [key, label] of [['baseline', '普通 Agent'], ['rag', 'Agent + RAG']]) {
    const run = comparison[key]
    const card = document.createElement('div')
    card.className = 'comparison-card'
    const heading = document.createElement('strong')
    heading.textContent = label
    const outcome = document.createElement('p')
    outcome.textContent = run ? runLabel(run) : '尚未运行'
    card.append(heading, outcome)
    if (run) {
      const metrics = document.createElement('small')
      const model = run.model_metrics
      metrics.textContent = model
        ? `${(model.duration_ms / 1000).toFixed(1)} 秒 · ${model.api_calls ?? '未记录'} 次模型调用 · ${model.cost_usd == null ? '费用未估算' : `$${model.cost_usd} 估算费用`}`
        : '尚无模型调用统计'
      card.append(metrics)
      if (run.retrieval) {
        const evidence = document.createElement('small')
        evidence.textContent = `检索：${run.retrieval.mode} · ${run.retrieval.hits?.length || 0} 条展示证据`
        card.append(evidence)
      }
    }
    rows.append(card)
  }
}

function showBenchmarkRun(run) {
  $('#benchmark-result').hidden = false
  const elapsed = run.state === 'running' && run.created_at
    ? ` · 已运行 ${Math.max(0, Math.floor((Date.now() - new Date(run.created_at).getTime()) / 60000))} 分钟`
    : ''
  $('#benchmark-result').textContent = `${runLabel(run)}${elapsed}\n${run.after?.output || run.classification?.detail || run.note || ''}`
  const learning = $('#benchmark-learning-status')
  learning.hidden = run.state === 'running'
  learning.textContent = run.state === 'cancelled' || run.classification?.code === 'interrupted'
    ? '本次已中断，没有完整结果，不自动写入报错经验库。'
    : run.knowledge_status || '本次结果的自动归纳正在保存；报错经验库中的新案例需人工核对。'
  const cancel = $('#benchmark-cancel')
  cancel.hidden = run.state !== 'running'
  cancel.dataset.runId = run.id || ''
  const metrics = run.model_metrics
  $('#benchmark-metrics').hidden = !metrics
  $('#benchmark-metrics').textContent = metrics
    ? `模型 ${metrics.model} · ${metrics.duration_ms} ms · ${metrics.api_calls ?? '未记录'} 次调用 · ${metrics.cost_usd == null ? '费用未估算' : `$${metrics.cost_usd} 估算费用`}`
    : ''
  $('#benchmark-diff-wrap').hidden = !run.proposal
  $('#benchmark-diff').textContent = run.proposal || ''
  if (run.retrieval) renderRetrieval(run.retrieval, '#benchmark-rag', '#benchmark-rag-mode', '#benchmark-rag-hits')
  else $('#benchmark-rag').hidden = true
  renderKnowledgeMatches(run.error_knowledge || run.knowledge,
    '#benchmark-knowledge', '#benchmark-knowledge-mode', '#benchmark-knowledge-hits')
  $('#benchmark-report').hidden = !run.id || run.state === 'running'
  $('#benchmark-report').href = `/api/runs/${run.id}/report`
}

function reviewText(parent, tag, text, className = '') {
  const node = document.createElement(tag)
  node.textContent = text
  if (className) node.className = className
  parent.append(node)
  return node
}

function showReview(session) {
  currentReview = session
  sessionStorage.setItem('aicoding-review-id', session.id)
  if (reviewNotesSessionId !== session.id) {
    $('#review-user-notes').value = session.user_notes || ''
    reviewNotesSessionId = session.id
  }
  const states = { ready_review: '待独立评审', needs_response: '待开发 Agent 回应', no_findings: '本轮未提出风险', limit_reached: '已达 5 轮上限' }
  $('#review-status').textContent = `${states[session.state] || session.state} · ${session.rounds.length}/5 轮`
  const hasDraft = !!session.rounds.at(-1)?.external_draft
  $('#review-next').hidden = session.state !== 'ready_review' && !hasDraft
  $('#review-respond').hidden = session.state !== 'needs_response' || hasDraft
  $('#review-auto').hidden = (!['ready_review', 'needs_response'].includes(session.state) || hasDraft) && !reviewAutoRunning
  $('#external-response-panel').hidden = session.scope !== 'project' || session.state !== 'needs_response'
  $('#review-report').hidden = false
  $('#review-report').href = `/api/reviews/${session.id}/report`
  $('#review-report').setAttribute('download', `code-review-${session.id}.html`)
  const candidate = session.candidate || {}
  const test = candidate.test
  const scope = session.scope === 'project'
    ? `项目共 ${candidate.project_files} 个文件；${candidate.snapshot ? '逐批评审整个文件夹' : `本轮补丁涉及 ${candidate.changed_paths?.length || 0} 个文件`}；检查了 ${candidate.syntax?.checked_files || 0} 个 Python 文件。${candidate.tests_modified ? '补丁修改了测试文件；容器验证仍使用原始测试。' : ''} `
    : ''
  $('#review-progress').textContent = scope + (test
    ? `${candidate.snapshot ? '原始项目' : '当前候选补丁'}：语法${candidate.syntax?.passed ? '通过' : '未通过'}；Docker 测试退出码 ${test.after.exit_code}。测试结果只覆盖现有断言。`
    : `${candidate.snapshot ? '原始项目' : '当前候选补丁'}：语法${candidate.syntax?.passed ? '通过' : '未通过'}；尚无容器测试证据。`)
  if (hasDraft) $('#review-progress').textContent += ' 已保存开发 AI 的回应；可以直接点击“运行独立评审”进入下一轮，代码可稍后上传。'
  else if (session.rounds.at(-1)?.response_source === 'external_upload' && !session.rounds.at(-1)?.code_changed) $('#review-progress').textContent += ' 已收到文档回应；本轮没有代码改动，下一轮继续检查原代码。'
  $('#review-diff').textContent = candidate.patch || '尚无修订补丁；正在评审已上传的原始项目。'
  $('#review-current').hidden = false
  const list = $('#review-rounds')
  list.replaceChildren()
  const latestRoundNumber = session.rounds.at(-1)?.number
  for (const round of session.rounds) {
    const card = document.createElement('article')
    card.className = 'review-round'
    const header = document.createElement('div')
    header.className = 'review-round-head'
    const toggle = document.createElement('button')
    toggle.type = 'button'
    toggle.className = 'review-round-toggle'
    const body = document.createElement('div')
    body.className = 'review-round-body'
    body.id = `review-round-${round.number}-body`
    body.hidden = round.number !== latestRoundNumber
    toggle.setAttribute('aria-controls', body.id)
    const label = `第 ${round.number} 轮 · ${round.review.findings.length} 条意见`
    const updateToggle = () => {
      toggle.textContent = `${body.hidden ? '▶' : '▼'} ${label}`
      toggle.setAttribute('aria-expanded', String(!body.hidden))
      toggle.setAttribute('aria-label', `${body.hidden ? '展开' : '收起'}第 ${round.number} 轮评审`)
    }
    updateToggle()
    toggle.addEventListener('click', () => { body.hidden = !body.hidden; updateToggle() })
    const download = document.createElement('a')
    download.className = 'report-button review-round-download'
    download.href = `/api/reviews/${encodeURIComponent(session.id)}/rounds/${round.number}/report`
    download.download = `code-review-${session.id}-round-${round.number}.html`
    download.textContent = '下载本轮报告'
    header.append(toggle, download)
    card.append(header)
    reviewText(body, 'p', round.review.summary || '评审未提供总结。')
    if (round.review.reviewed_paths) reviewText(body, 'small', `本轮审查文件：${round.review.reviewed_paths.join('、')}`)
    if (!round.review.findings.length) reviewText(body, 'p', '本轮模型未提出可行动的问题；这不代表代码没有潜在缺陷。', 'hint')
    for (const finding of round.review.findings) {
      const item = document.createElement('div')
      item.className = 'review-finding'
      reviewText(item, 'strong', `${finding.id} · ${finding.severity} · ${finding.category}`)
      reviewText(item, 'small', `${finding.path}:${finding.line ?? '未定位'} · 代码证据${finding.evidence_matched ? '已匹配' : '未匹配，需人工核验'}`)
      reviewText(item, 'p', `风险场景：${finding.scenario}`)
      reviewText(item, 'p', `原因：${finding.reason}`)
      reviewText(item, 'p', `建议补测：${finding.suggested_test}`)
      const reply = (round.responses || round.external_draft?.responses)?.find((response) => response.id === finding.id)
      if (reply) {
        const decision = reply.decision === 'accept' && round.code_changed === false
          ? '接受，尚未修改代码' : ({ accept: '接受并提交修改', reject: '反驳', unanswered: '未逐条回应' })[reply.decision] || '待核验'
        reviewText(item, 'p', `开发回应：${decision}。${reply.reason}`, 'review-reply')
      }
      body.append(item)
    }
    if (round.revised_candidate?.test && round.code_changed !== false) {
      const result = round.revised_candidate.test
      reviewText(body, 'p', `修订后测试：修改前退出码 ${result.before.exit_code}，修改后退出码 ${result.after.exit_code}。`, 'hint')
    }
    card.append(body)
    list.append(card)
  }
}

async function startReview() {
  if (!currentRun?.proposal || currentRun.mode !== 'imported_model') return
  const button = $('#start-review-button')
  button.disabled = true
  $('#review-progress').textContent = '正在核验候选补丁和现有测试，请稍候…'
  try {
    const session = await api(`/api/reviews/from-run/${currentRun.id}`, { method: 'POST', body: '{}' })
    showReview(session)
    await refreshHistory()
    $('#review-card').scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  } catch (error) { notice(error.message) }
  finally { button.disabled = false }
}

async function importReviewCandidate() {
  if (!project) return notice('请先上传项目。')
  const patch = $('#external-patch').value.trim()
  const issue = $('#project-issue').value.trim()
  if (!patch) return notice('请粘贴完整 Git diff。')
  const button = $('#external-review-button')
  button.disabled = true
  $('#review-progress').textContent = '正在导入并核验外部 AI 补丁…'
  try {
    const session = await api(`/api/projects/${project.id}/review-candidate`, { method: 'POST',
      body: JSON.stringify({ source_path: $('#project-file').value, issue, patch }) })
    const origin = await api(`/api/runs/${session.origin_run_id}`)
    showProjectRun(origin)
    showReview(session)
    await refreshHistory()
    $('#review-card').scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  } catch (error) { notice(error.message) }
  finally { button.disabled = false }
}

async function importProjectReview({ direct = false } = {}) {
  if (!project) return notice('请先上传项目文件夹或 ZIP。')
  const patch = direct ? '' : $('#external-patch').value.trim()
  const issue = direct ? '' : $('#project-issue').value.trim()
  const buttons = [$('#project-review-button'), $('#review-start-project')]
  buttons.forEach((button) => { button.disabled = true })
  $('#review-progress').textContent = patch ? '正在对整个项目应用补丁、检查语法与现有测试…' : '正在检查整个上传项目的语法与现有测试…'
  try {
    const session = await api(`/api/projects/${project.id}/review-project`, { method: 'POST',
      body: JSON.stringify({ issue, patch, notes: $('#review-user-notes').value.trim() }) })
    showReview(session)
    await refreshHistory()
    $('#review-card').scrollIntoView({ behavior: 'smooth', block: 'nearest' })
    if (direct) await reviewAction('review')
  } catch (error) { notice(error.message) }
  finally { buttons.forEach((button) => { button.disabled = false }) }
}

async function reviewAction(action) {
  if (reviewAutoRunning) return
  if (!currentReview) return
  const button = action === 'review' ? $('#review-next') : $('#review-respond')
  button.disabled = true
  $('#review-next').disabled = true
  $('#review-respond').disabled = true
  $('#review-progress').textContent = action === 'review'
    ? '独立评审 Agent 正在分批检查项目文件和测试证据；文件较多时可能需要数分钟…'
    : '开发 Agent 正在逐条接受或反驳，并在临时副本中验证完整修订补丁…'
  try {
    const body = action === 'review' && currentReview.scope === 'project'
      ? JSON.stringify({ notes: $('#review-user-notes').value.trim() }) : '{}'
    const session = await api(`/api/reviews/${currentReview.id}/${action}`, { method: 'POST', body })
    showReview(session)
    await refreshHistory()
  } catch (error) {
    $('#review-progress').textContent = '本轮未完成，原候选补丁与已保存记录保持不变。'
    notice(error.message)
  } finally {
    $('#review-next').disabled = false
    $('#review-respond').disabled = false
  }
}

function showExternalSelection() {
  const doc = externalDocumentFile ? `回应文档：${externalDocumentFile.name}` : '未选择回应文档'
  const files = externalCodeFolderFiles.length ? externalCodeFolderFiles : externalCodeFiles
  const code = files.length ? `修改后代码：${files.length} 个文件（${files.slice(0, 3).map((file) => file.name).join('、')}${files.length > 3 ? '…' : ''}）` : '未选择修改后代码'
  $('#external-response-selection').textContent = `${doc}；${code}。`
}

function clearExternalSelection() {
  externalDocumentFile = null
  externalCodeFiles = []
  externalCodeFolderFiles = []
  $('#external-response-doc').value = ''
  $('#external-response-code').value = ''
  $('#external-response-folder').value = ''
  showExternalSelection()
}

function base64File(file) {
  return file.arrayBuffer().then((buffer) => {
    const bytes = new Uint8Array(buffer)
    const pieces = []
    for (let index = 0; index < bytes.length; index += 32768) {
      pieces.push(String.fromCharCode(...bytes.subarray(index, index + 32768)))
    }
    return btoa(pieces.join(''))
  })
}

async function submitExternalResponse() {
  if (!currentReview || currentReview.scope !== 'project' || currentReview.state !== 'needs_response') {
    return notice('请先运行整项目评审，等待评审意见生成。')
  }
  const files = externalCodeFolderFiles.length ? externalCodeFolderFiles : externalCodeFiles
  if (!externalDocumentFile && !files.length) return notice('请选择开发 AI 的回应文档、补丁或修改后的代码。')
  const button = $('#external-response-submit')
  button.disabled = true
  $('#review-progress').textContent = files.length
    ? '正在核对意见编号、比对代码并验证可用的项目测试…'
    : '正在核对并保存开发 AI 的回应文档，代码未修改…'
  try {
    const payload = { document_name: externalDocumentFile?.name || '', document_text: '',
      document_base64: '', patch: '', files: [], zip_base64: '' }
    if (externalDocumentFile) {
      if (externalDocumentFile.size > 2 * 1024 * 1024) throw new Error('回应文档不能超过 2 MB。')
      if (externalDocumentFile.name.toLowerCase().endsWith('.docx')) payload.document_base64 = await base64File(externalDocumentFile)
      else payload.document_text = await externalDocumentFile.text()
    }
    const total = files.reduce((size, file) => size + file.size, 0)
    if (files.length > 500 || total > 50 * 1024 * 1024) throw new Error('修改后代码最多 500 个文件，总计不能超过 50 MB。')
    const zip = files.filter((file) => file.name.toLowerCase().endsWith('.zip'))
    const diff = files.filter((file) => /\.(diff|patch)$/i.test(file.name))
    if (zip.length || diff.length) {
      if (files.length !== 1) throw new Error('Git diff 或 ZIP 请单独选择；回应文档可以另外上传。')
      if (zip.length) {
        if (zip[0].size > 30 * 1024 * 1024) throw new Error('代码 ZIP 不能超过 30 MB。')
        payload.zip_base64 = await base64File(zip[0])
      } else payload.patch = await diff[0].text()
    } else {
      for (const file of files) {
        if (file.size > 1024 * 1024) throw new Error(`文件超过 1 MB：${file.name}`)
        if (!/\.(py|js|jsx|ts|tsx|html|css|json|toml|yaml|yml|ini|cfg|md|txt)$/i.test(file.name)) continue
        payload.files.push({ path: file.webkitRelativePath || file.name, content: await file.text() })
      }
    }
    const session = await api(`/api/reviews/${currentReview.id}/external-response`, {
      method: 'POST', body: JSON.stringify(payload) })
    showReview(session)
    clearExternalSelection()
    await refreshHistory()
    $('#review-card').scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  } catch (error) {
    $('#review-progress').textContent = '上传未完成，当前评审和候选代码没有改变。'
    notice(error.message)
  } finally { button.disabled = false }
}

async function autoReview() {
  const button = $('#review-auto')
  if (reviewAutoRunning) {
    reviewStopRequested = true
    button.textContent = '本次调用结束后停止…'
    return
  }
  if (!currentReview) return
  reviewAutoRunning = true
  reviewStopRequested = false
  button.textContent = '停止自动轮次'
  $('#review-next').disabled = true
  $('#review-respond').disabled = true
  try {
    let completed = 0
    while (completed < 3 && !reviewStopRequested) {
      if (currentReview.state === 'ready_review') {
        $('#review-progress').textContent = `自动轮次 ${completed + 1}/3：评审 Agent 正在核对证据…`
        const body = currentReview.scope === 'project'
          ? JSON.stringify({ notes: $('#review-user-notes').value.trim() }) : '{}'
        showReview(await api(`/api/reviews/${currentReview.id}/review`, { method: 'POST', body }))
      }
      if (currentReview.state === 'no_findings') break
      if (reviewStopRequested || currentReview.state !== 'needs_response') break
      $('#review-progress').textContent = `自动轮次 ${completed + 1}/3：开发 Agent 正在逐条回应并验证修订…`
      showReview(await api(`/api/reviews/${currentReview.id}/respond`, { method: 'POST', body: '{}' }))
      completed += 1
    }
    if (!reviewStopRequested && currentReview.state === 'ready_review' && currentReview.rounds.length < 5) {
      $('#review-progress').textContent = '对最后一次修订再做一轮独立复评…'
      const body = currentReview.scope === 'project'
        ? JSON.stringify({ notes: $('#review-user-notes').value.trim() }) : '{}'
      showReview(await api(`/api/reviews/${currentReview.id}/review`, { method: 'POST', body }))
    }
    await refreshHistory()
  } catch (error) { notice(error.message) }
  finally {
    reviewAutoRunning = false
    reviewStopRequested = false
    button.textContent = '自动进行最多 3 轮'
    button.hidden = !['ready_review', 'needs_response'].includes(currentReview?.state)
    $('#review-next').disabled = false
    $('#review-respond').disabled = false
    $('#review-progress').textContent = '自动轮次已结束。请查看每条意见、开发回应和测试证据。'
  }
}

async function init() {
  try {
    const [health, loadedTasks] = await Promise.all([api('/api/health'), api('/api/tasks')])
    window.modelConfigured = health.model_configured
    window.dockerTestReady = health.docker_test_ready
    window.benchmarkReady = health.benchmark_ready
    window.benchmarkAgentReady = health.benchmark_agent_ready
    window.benchmarkEnvironment = health.benchmark_environment
    $('#model-status').textContent = health.model_configured
      ? `AI 状态：已配置 ${health.model_name}（${health.model_location}，来源：${health.model_source}）`
      : 'AI 状态：未配置模型。当前“示例修复”使用预置补丁，没有调用 AI。'
    $('#runtime-status').textContent = health.docker_test_ready
      ? 'Docker 测试环境已就绪：上传项目若含 tests/test_*.py，可运行隔离测试。'
      : 'Docker 测试环境未就绪：上传项目目前只能生成补丁和检查语法。安装方式见 README。'
    $('#database-name').textContent = `保存于本机 ${health.database}`
    tasks = loadedTasks
    for (const item of tasks) {
      const option = document.createElement('option')
      option.value = item.id
      option.textContent = item.title
      $('#task-select').append(option)
    }
    showTask()
    $('#model-button').disabled = !health.model_configured
    $('#model-hint').textContent = health.model_configured
      ? '模型只生成修复提案。请先查看 Diff；Docker 测试镜像就绪后可主动运行隔离测试。'
      : '示例修复使用预置补丁，不代表 AI 自动完成。配置模型后可启用实时提案。'
    try {
      const storedId = sessionStorage.getItem('aicoding-project-id')
      let previous = null
      if (storedId) {
        try { previous = await api(`/api/projects/${storedId}`) } catch (_) {}
      }
      if (!previous) previous = await api('/api/projects/recent')
      if (previous) showImportedProject(previous)
    } catch (_) {}
    await refreshHistory()
    try {
      const reviewId = sessionStorage.getItem('aicoding-review-id')
      if (reviewId) showReview(await api(`/api/reviews/${reviewId}`))
    } catch (_) {}
    await loadBenchmark()
    await loadKnowledgeCases()
  } catch (error) { notice(error.message) }
}

$('#task-select').addEventListener('change', () => { showTask(); resetResult('sample') })
$('#use-sample-button').addEventListener('click', () => setMode('sample'))
$('#use-project-button').addEventListener('click', () => setMode('project'))
$('#single-input').addEventListener('change', (event) => importSingle(event.target.files[0]))
$('#zip-input').addEventListener('change', (event) => importZip(event.target.files[0]))
$('#folder-input').addEventListener('change', (event) => importFolder(event.target.files))
$('#project-file').addEventListener('change', () => {
  resetResult('project')
  showProjectFile().catch((error) => notice(error.message))
})
$('#project-syntax-button').addEventListener('click', checkProjectSyntax)
$('#project-search-button').addEventListener('click', searchProject)
$('#project-model-button').addEventListener('click', proposeProject)
$('#external-review-button').addEventListener('click', importReviewCandidate)
$('#project-review-button').addEventListener('click', () => importProjectReview())
$('#review-start-project').addEventListener('click', () => importProjectReview({ direct: true }))
$('#start-review-button').addEventListener('click', startReview)
$('#review-next').addEventListener('click', () => reviewAction('review'))
$('#review-respond').addEventListener('click', () => reviewAction('respond'))
$('#review-auto').addEventListener('click', autoReview)
$('#external-response-doc').addEventListener('change', (event) => {
  externalDocumentFile = event.target.files[0] || null
  showExternalSelection()
})
$('#external-response-code').addEventListener('change', (event) => {
  externalCodeFiles = [...event.target.files]
  externalCodeFolderFiles = []
  showExternalSelection()
})
$('#external-response-folder').addEventListener('change', (event) => {
  externalCodeFolderFiles = [...event.target.files]
  externalCodeFiles = []
  showExternalSelection()
})
$('#external-response-submit').addEventListener('click', submitExternalResponse)
$('#external-response-clear').addEventListener('click', clearExternalSelection)
$('#knowledge-new').addEventListener('click', () => editKnowledgeCase())
$('#knowledge-cancel').addEventListener('click', () => { $('#knowledge-form').hidden = true })
$('#knowledge-form').addEventListener('submit', saveKnowledgeCase)
$('#example-button').addEventListener('click', () => act('/api/runs/example', { task_id: task().id }))
$('#model-button').addEventListener('click', () => act('/api/runs/propose', { task_id: task().id }))
$('#test-proposal').addEventListener('click', () => {
  if (currentRun && confirm('这会在本机运行模型修改后的内置任务代码。你已检查 Diff，并确定继续吗？')) {
    act(`/api/runs/${currentRun.id}/test`, {})
  }
})
$('#test-project').addEventListener('click', testProject)
$('#notice-close').addEventListener('click', () => notice(''))
$('#notice-confirm').addEventListener('click', () => notice(''))
$('#notice-dialog').addEventListener('click', (event) => {
  if (event.target === $('#notice-dialog')) notice('')
})
$('#benchmark-run').addEventListener('click', runBenchmark)
$('#benchmark-agent').addEventListener('click', () => runBenchmarkAgent(true))
$('#benchmark-agent-baseline').addEventListener('click', () => runBenchmarkAgent(false))
$('#benchmark-cancel').addEventListener('click', cancelBenchmark)
init()
