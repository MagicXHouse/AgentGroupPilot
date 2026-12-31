'use strict'
Object.assign(paths, {
  download: 'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  upload: 'M12 15V3m-5 5 5-5 5 5M4 15v5h16v-5',
  pauseFlow: 'M8 5v14M16 5v14',
  resumeFlow: 'M6 4l13 8-13 8Z',
  stopFlow: 'M5 5h14v14H5z',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6',
  bookmark: 'M6 3h12a1 1 0 0 1 1 1v17l-7-4-7 4V4a1 1 0 0 1 1-1Z',
  bottom: 'M12 3v13m-6-6 6 6 6-6M5 21h14',
  pin: 'M15 3l6 6-2 2-1-1-5 6 1 3-1 1-9-9 1-1 3 1 6-5-1-1 2-2Zm-6 12-6 6',
  screen: 'M3 4h18v13H3zM8 21h8m-4 0v-4',
  screen2: 'M3 4h13v11H3zM8 19h5m-3 0v-4m9-7h3v11h-6',
  tiles: 'M3 4h18v16H3zM11 4v16m0-8h10',
  save: 'M4 3h13l4 4v14H3V3h1Zm3 0v6h9V3M7 21v-8h10v8',
  flask: 'M9 3h6m-5 0v6l-6 10a1.3 1.3 0 0 0 1 2h14a1.3 1.3 0 0 0 1-2L14 9V3M8 13h8',
  follow: 'M3 5v6h6M21 19v-6h-6M4 11a8 8 0 0 1 15-3m1 5a8 8 0 0 1-15 3',
  windows: 'M3 7h14v14H3zM7 3h14v14M3 11h14',
  archive: 'M3 4h18v5H3zM5 9v11h14V9m-9 4h4',
  people:
    'M16 21v-2a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v2M13 7a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0Zm4-3a4 4 0 0 1 0 7m1 4q4 0 4 6',
  align: 'M4 3v18M20 3v18M8 6h8v4H8zM8 14h8v4H8z',
  float: 'M3 4h18v16H3zM3 9h18M8 9v11',
  flag: 'M5 22V3m0 1h14l-3 5 3 5H5',
  note: 'M5 3h14v18H5zM9 8h6m-6 4h6m-6 4h3',
  more: 'M5 12h.1m6.9 0h.1m6.9 0h.1',
  trash: 'M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7',
})
const $ = (s, p = document) => p.querySelector(s),
  $$ = (s, p = document) => [...p.querySelectorAll(s)]
const root = $('#root'),
  overlay = $('#overlay'),
  notice = $('#notice')
const esc = (s) =>
  String(s ?? '').replace(
    /[&<>"']/g,
    (k) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[k],
  )
const num = (i) => String(i).padStart(2, '0'),
  uid = () => crypto.randomUUID().replaceAll('-', ''),
  clamp = (v, a, b) => Math.max(a, Math.min(b, v)),
  copy = (o) => structuredClone(o)
const id = new URLSearchParams(location.search).get('window') || 'main',
  home = id === 'main',
  bridge = window.chrome?.webview
const glyph = icon,
  btn = (a, text, cls = 'button', k = '', tip = '') =>
    `<button type="button" class="${cls}" data-act="${a}" data-k="${esc(k)}" ${tip ? 'title="' + esc(tip) + '" aria-label="' + esc(tip) + '"' : ''}>${text}</button>`
const ib = (a, g, t, k = '') => btn(a, icon(g, 16), 'ico', k, t)
const themes = {
  main: ['#505ccb', '#e5e8ff', '#bcbefe', 'graph'],
  lead: ['#665ae3', '#efedff', '#bfb4ff', 'crown'],
  qa: ['#2270d3', '#e7f1ff', '#8bbfff', 'shield'],
  lean: ['#b96715', '#fff1dd', '#ffc77e', 'trim'],
  dev: ['#00856e', '#def7ef', '#73dcc7', 'code'],
  check: ['#b64e90', '#fce8f5', '#f4a4d5', 'review'],
  generic: ['#5266a4', '#edf0ff', '#a6b3ef', 'bot'],
}
const colors = (n) => themes[n?.lead ? 'lead' : n?.color || n?.id] || themes.generic
const tone = (n) => {
  const [h, t, d] = colors(n)
  return `--hue:${h};--tint:${t};--nightink:${d}`
}
const av = (n, size = '') =>
  `<span class="avatar ${size} ${n.lead ? 'chief' : ''}" style="${tone(n)}">${glyph(colors(n)[3], { sm: 16, tiny: 14, lg: 24 }[size] || 21)}</span>`
const post = (op, extras = {}) => bridge?.postMessage({ op, ...extras })
const command = (cmd, content = {}) => post('pilot', { cmd, ...content })
let store = null,
  revision = 0,
  records = [],
  restorable = {},
  defaults = {},
  account = {},
  turnBudget,
  runtimeHealth = null,
  flowModes = null,
  canGrantGlobal = false,
  canSwitchAccess = false,
  canDeleteNode = false,
  dshRoots = {},
  canBookmark = false,
  refreshTimer
const jobStates = {
  running: ['工作中', 'run'],
  waiting: ['等回传', 'run'],
  retrying: ['等待重试', 'warn'],
  blocked: ['待人工处理', 'warn'],
  paused: ['已暂停', 'warn'],
  done: ['已回复', 'ok'],
  failed: ['未完成', 'warn'],
  stopped: ['已停止', 'dim'],
  stopping: ['停止中', 'warn'],
  unknown: ['待核对', 'warn'],
}
const recovering = (j) => j && ['retrying', 'blocked'].includes(j.status)
const canTakeover = (j) => !!j && !j.replacedBy && (j.status === 'blocked' && j.canTakeover ||
  !!restorable[j.id] && ['unknown', 'stopped'].includes(j.status))
const busy = (j) => j && (recovering(j) || ['running', 'waiting', 'paused', 'stopping'].includes(j.status))
const jobState = (j) =>
  j.replacedBy ? ['已交接', 'dim'] :
  restorable[j.id] && canTakeover(j) ? ['可恢复', 'warn'] :
  j.needsReply && j.status === 'done' ? ['待你回复', 'attention'] :
    j.status === 'failed' && j.retryReason ? ['待人工处理', 'warn'] : jobStates[j.status]
const sessionJobs = (r, t) => records.filter((j) => j.sid === r.sid && (!t || j.task === t))
const lastJob = (r, t) => sessionJobs(r, t).at(-1)
const stamp = (j) => new Date(j.at * 1000).toTimeString().slice(0, 5)
const autoTalk = {}
function newBoard() {
  return {
    work: 'team',
    windows: {},
    presets: [],
    settings: { ...defaults },
    flows: [
      {
        key: 'team',
        name: '我的工作流',
        goal: '自由协作，重要决定交给我。',
        members: [],
        task: 'first',
        tasks: [{ id: 'first', name: '第一次讨论', goal: '讨论一个想法，比较不同方案的利弊。', no: 'T-001' }],
      },
    ],
  }
}
function starter() {
  const f = flow()
  if (membersOf(f).length) return
  const roles = [
    ['工头', 'Codex', '协调成员，收集独立意见，汇总分歧和建议，交给我决定。'],
    ['正确性评委', 'Codex', '找出最小反例，说明失败条件和验证方法。'],
    ['简化评委', 'DeepSeek', '提出更简单的做法，说明会失去什么。'],
  ]
  const ids = roles.map(() => uid())
  f.members.push(
    ...roles.map(([name, tool, job], i) => ({
      teamId: taskOf(f).teamId,
      name,
      tool,
      job,
      id: ids[i],
      lead: i === 0,
      share: i === 0,
      to: i ? [ids[0]] : [],
      folder: '',
      perm: '只读',
      docs: '',
      runs: {},
      color: ['lead', 'qa', 'lean'][i],
    })),
  )
  f.selected = ids[0]
  save()
}
function runtimePanel(report) {
  if (!report) return ''
  const { pending, ok, mxc, label, message, checkedAt, deepseek } = report
  const dsh = deepseek === undefined ? '' : 'DeepSeek · ' + (deepseek ? '程序路径有效' : '未找到程序，可选') + '。'
  const state = pending ? '检查中' : !ok ? '检查失败' : mxc ? 'MXC 可用' : '正常'
  const time = checkedAt ? new Date(checkedAt * 1000).toTimeString().slice(0, 8) : ''
  return `<div class="spread"><strong>运行环境自检</strong>
    <span class="status ${pending ? 'run' : ok ? 'ok' : 'warn'}">${state}</span>
    <div class="grow"></div>${pending ? '' : btn('checkRuntime', icon('follow', 14) + '重新检查', 'button compact')}</div>
    <div class="fine">Codex · ${esc(label)} ${time}</div>
    <div class="fine ${!pending && !ok ? 'err' : ''}">${esc(pending ? '正在验证沙箱能否运行本地命令…' : message)}</div>
    <small>${dsh}自检不发送消息或调用模型。</small>`
}
function showRuntimeHealth() {
  const panel = $('#runtime-health')
  if (panel) panel.innerHTML = runtimePanel(runtimeHealth)
  const button = $('[data-act=runtime]', root)
  if (!button || !runtimeHealth) return
  const { pending, ok, mxc } = runtimeHealth
  button.dataset.health = pending ? 'checking' : ok ? 'ready' : 'failed'
  button.title = '运行设置 · ' + (pending ? '正在自检' : !ok ? '环境自检失败' : mxc ? 'MXC 沙箱可用' : '环境自检通过')
  button.setAttribute('aria-label', button.title)
}
let canUpdate = false, updateInfo = null
const updateNames = { flow: '工作流执行', desk: '狗腿子', wecom: '企微消息' }
function updatePanel(f, info) {
  const busy = info?.pending
  const title = `<div class="spread"><strong>热更新</strong><span class="grow ellipsis">${esc(f.name)}</span>
    ${busy ? '<small>正在检查或切换…</small>' : btn('hotUpdate', icon('follow', 14) + '检查改动', 'button compact', 'inspect')}</div>`
  if (!info || busy) return title + '<small>检查本地程序文件。仅更新当前工作流，不中断其他团队。</small>'
  if (info.error) return title + `<div class="update-warn">${esc(info.error)} 本次没有切换版本。</div>`
  const result = info.applied ? `<b class="update-done">${info.applied === 'undo' ? '已回退' : '已切换'} · 下一次请求生效</b>` : ''
  const actions = Object.keys(info.changes || {})
  const controls = !info.busy && actions.length > 1 ? btn('hotUpdate','全部更新','button compact','all') : ''
  const undo = info.prior && !info.busy ? btn('hotUpdate','回退到 ' + esc(info.prior),'textlink','undo') : ''
  const rows = actions.map((k) => `<div class="spread update-row">
    <div class="grow"><strong>${updateNames[k]}</strong><small>${esc(info.changes[k].join('、'))}</small></div>
    ${info.busy ? '' : btn('hotUpdate','更新','primary compact',k,'更新' + updateNames[k])}</div>`).join('')
  const restart = info.restart?.length ? `<div class="update-warn">以下文件需要重启应用才能更新，未包含在内。<br>${esc(info.restart.join('、'))}</div>` : ''
  return title + result + `<div class="spread"><small>当前版本 ${esc(info.version)}</small>${controls}${undo}</div>` +
    (rows || (info.applied ? '' : '<small>当前工作流没有可热更新的改动。</small>')) +
    (info.busy ? `<div class="update-warn">${esc(info.busy)}</div>` : '') + restart +
    '<small>仅加载可信的本地代码。切换和回退即时生效，不改任务数据。下次启动以磁盘上的代码为准。</small>'
}
function updateView(info) {
  updateInfo = info
  const panel = $('#hot-update')
  if (panel && info.flow === flow()?.key) panel.innerHTML = updatePanel(flow(),info)
}
function hotAction(k) {
  const key = flow()?.key, current = updateInfo
  if (!home || !key || !canUpdate || view !== '运行设置' || current?.pending) return
  const req = {flow:key, action:'inspect'}
  if (k !== 'inspect') {
    if (!current || current.flow !== key || current.busy || current.error) return
    if (k === 'undo') {
      if (!current.prior) return
      req.action = 'undo'
    } else {
      if (!current.token || !(k === 'all' || current.changes?.[k])) return
      Object.assign(req, {action:'apply',group:k,token:current.token})
    }
    Object.assign(req, {version:current.version,rev:current.rev})
  }
  updateView({flow:key,pending:true})
  command('hotUpdate', req)
}

function runtimes() {
  updateInfo = null
  const s = store.settings
  form(
    '运行设置',
    `<div class="fine">使用本机 CLI 的登录状态。程序路径只保存在本机，请仅选择你信任的官方工具。</div>
 ${runtimeHealth ? `<div class="box" id="runtime-health" role="status">${runtimePanel(runtimeHealth)}</div>` : ''}
 ${home && canUpdate && flow() ? `<div id="hot-update" role="status" class="box">${updatePanel(flow())}</div>` : ''}
 ${field('Codex 程序', 'codex', s.codex, 0, '留空自动查找，或填写 codex.exe 的完整路径')}
 <small>路径失效时自动查找新版 Codex。通过验证后，等团队空闲时保存。</small>
 ${canPickModel ? modelFields('本机', s) : field('Codex 模型（留空沿用本机设置）', 'codexModel', s.codexModel)}
 ${field('DeepSeek Harness 程序', 'dsh', s.dsh, 0, 'dsh.cmd 或 dsh.exe 的完整路径')}
 ${field('DeepSeek 模型', 'model', s.model)}
 <small>发送消息会使用对应账号的额度。允许协作时，同事会收到派工内容，回复会回到发起方。每次协作全队共享 ${turnBudget} 轮，包含派工、回复和汇总，单批最多 6 位成员。</small>`,
    '保存',
    (v) => {
      if (canPickModel && !validChoice(localCodex(), v)) return
      store.settings = { ...s, ...v }
      dismissModal()
      save()
      command('refreshAccount')
      if (runtimeHealth) command('checkRuntime')
    },
  )
}
let hw = { screens: [], slots: [] }
let editing = false,
  connect = '',
  zoom = 1,
  drag = null,
  ignoreClick = false,
  nTimer,
  view = 'none',
  sheet = null,
  layout = null,
  userText = {},
  htmlKey = ''
const flow = (key = store.work) => store.flows.find((f) => f.key === key)
const person = (k, f = flow()) => f.members.find((n) => n.id === k)
const taskOf = (f = flow(), tid = f.task) => f.tasks.find((t) => t.id === tid)
const membersOf = (f = flow(), t = taskOf(f)) => f.members.filter((n) => n.teamId === t.teamId)
const selected = () => {
  const members = membersOf()
  return members.find((n) => n.id === flow().selected) || members[0]
}
const pages = (n, t = flow().task) => n.runs[n.share ? '*' : t]
const current = (n, t) => pages(n, t).at(-1)

const isDesk = (n) => n.observeTeam === true && !n.lead && n.perm === '只读'
function taskDesk(f, t) {
  if (!t || f.liaison || f.studio) return
  const team = membersOf(f, t), leads = team.filter(n => n.lead), desks = team.filter(isDesk)
  if (leads.length === 1 && desks.length === 1 && desks[0].to.length === 1 && desks[0].to[0] === leads[0].id)
    return desks[0]
}
const allows = (n, o) => n.teamId === o.teamId && n.id !== o.id &&
  (n.lead || (n.to.includes(o.id) && (!isDesk(n) || o.lead)))
function seed() {
  for (const f of store.flows)
    for (const t of f.tasks)
      for (const n of membersOf(f, t)) {
        const k = n.share ? '*' : t.id
        if (n.runs[k]) continue
        n.runs[k] = [{ sid: uid(), num: 1, tool: n.tool, note: '', origin: t.id }]
      }
}
function countRounds() {
  const completed = new Map()
  for (const j of records) {
    if (j.status === 'done') completed.set(j.sid, (completed.get(j.sid) || 0) + 1)
  }
  for (const f of store.flows)
    for (const n of f.members)
      for (const r of Object.values(n.runs).flat()) r.rounds = completed.get(r.sid) || 0
}
const slot = (k) => hw.slots.find((x) => x.id === k)
const binding = (n, f = flow(), t = f.task) => ({
  flow: f.key,
  node: n.id,
  task: t,
  sid: current(n, t).sid,
  follow: false,
})
function resolve(wid) {
  const w = store.windows[wid]
  if (!w) return
  let f = flow(w.flow)
  if (!f) return
  const n = person(w.node, f),
    t = taskOf(f, w.follow && n?.teamId === taskOf(f)?.teamId ? f.task : w.task)
  if (!t || !n || t.teamId !== n.teamId) return
  const list = pages(n, t.id),
    r = w.follow
      ? list.at(-1)
      : Object.values(n.runs)
          .flat()
          .find((r) => r.sid === w.sid) || list.at(-1)
  return { w, n, t, f, r, list, old: r !== list.at(-1) }
}
const matching = (n, f = flow()) =>
  hw.slots.filter(
    (x) => x.id !== 'main' && store.windows[x.id]?.flow === f.key && store.windows[x.id]?.node === n.id,
  )
const openFor = (n, f = flow(), t = f.task) =>
  matching(n, f).find((x) => {
    const c = resolve(x.id)
    return c && !c.old && c.t.id === t
  })
function msg(s) {
  notice.textContent = s
  clearTimeout(nTimer)
  nTimer = setTimeout(() => (notice.textContent = ''), 2300)
}
function persist(grantGlobal, accessChange) {
  seed()
  countRounds()
  command('save', { board: store, rev: revision++, ...(grantGlobal ? { grantGlobal } : {}),
    ...(accessChange ? { accessChange } : {}) })
}
function save(grantGlobal, accessChange) {
  persist(grantGlobal, accessChange)
  render()
}
const screenName = (i) => (i === 0 ? '主屏' : '显示器 ' + (i + 1))
function status(n, f = flow(), t = f.task) {
  const r = current(n, t)
  if (handoffFor(r.sid)) return ['交接中', 'run']
  const active = lastJob(r)
  if (busy(active)) return active.task === t ? jobStates[active.status] : ['其他任务', 'run']
  const jobs = sessionJobs(r, t)
  // A later request from a peer must not hide a pending question for the user.
  const j = jobs.findLast((job) => job.needsReply) || jobs.at(-1)
  if (j) return jobState(j)
  return r.note ? ['已接手', 'ok'] : ['待命', 'dim']
}
const statusTag = (...a) => {
  const [t, c] = status(...a)
  return `<span class="status ${c}">${t}</span>`
}
const winName = (k) => (k === 'main' ? '协作画布' : resolve(k)?.n?.name || '会话')
const narrowTitle = (s, cls = '') => `<span class="ellipsis ${cls}" title="${esc(s)}">${esc(s)}</span>`
function modelName({ model, effort }) {
  const name = model.replace(/^gpt-([\d.]+)-([a-z])([a-z]*)$/i,
    (_, version, first, rest) => 'GPT-' + version + ' ' + first.toUpperCase() + rest).replace(/^gpt-/i, 'GPT-')
  return effort ? name + ' · ' + effort : name
}
function sessionModel(r, n) {
  const job = sessionJobs(r)
    .reverse()
    .find((j) => j.provider || j.model)
  if (job?.model) return modelName(job)
  if (job) {
    const thread = account.threads?.[job.provider]
    if (thread) return modelName(thread)
    if (job.requestedModel) return '指定 ' + modelName({ model: job.requestedModel })
    return account.pending || busy(job) ? '正在确认模型' : '模型未记录'
  }
  const settings = store.settings
  if (r.tool === 'DeepSeek') return '预设 ' + (n?.deepseekModel || settings.model || 'deepseek-v4-flash')
  if (settings.codexModel) return '预设 ' + modelName({ model: settings.codexModel })
  return account.model ? '默认 ' + modelName(account) : '跟随本机设置'
}
function quotaPeriod(minutes) {
  if (minutes === 10080) return '周额度'
  if (minutes === 1440) return '日额度'
  if (!minutes) return '账号额度'
  if (minutes % 1440 === 0) return minutes / 1440 + ' 天'
  return minutes % 60 === 0 ? minutes / 60 + ' 小时' : minutes + ' 分钟'
}
function quotaHtml() {
  const time = account.checkedAt ? new Date(account.checkedAt * 1000).toTimeString().slice(0, 5) : ''
  const header = `<div class="row"><strong class="grow">Codex 额度</strong>
    <span title="最近更新 · 每 5 分钟自动刷新">${time}</span>
    <button class="ico" data-act="refreshAccount" title="刷新 Codex 额度" aria-label="刷新 Codex 额度" ${account.pending ? 'disabled' : ''}>${icon('follow', 15)}</button></div>`
  if (!account.windows?.length) return header + esc(account.error || '正在查询…')
  return (
    header +
    account.windows
      .map(({ minutes, remaining, reset }) => {
        const date = reset && new Date(reset * 1000)
        const when = date
          ? `${date.getMonth() + 1} 月 ${date.getDate()} 日 ${date.toTimeString().slice(0, 5)} 重置`
          : '重置时间未知'
        return `<div class="quota-period ${remaining <= 20 ? 'low' : ''}"><div class="spread">${quotaPeriod(minutes)}<strong>剩余 ${remaining}%</strong></div>
      <div class="quota-bar"><i style="width:${remaining}%"></i></div>${when}</div>`
      })
      .join('')
  )
}
function showAccount() {
  // A background refresh must leave drafts, selections and open dialogs alone.
  const quota = $('#quota')
  if (quota) quota.innerHTML = quotaHtml()
  const model = $('#session-model')
  if (model) {
    const c = home && selected() ? getContext(selected().id) : resolve(id)
    if (c) model.textContent = model.title = readoutText(c.n, c.t, c.r, c.old)
  }
  refreshModelFields()
}
const flowMode = (f) => flowModes?.[f.key] || 'running'
const flowPaused = (f) => flowMode(f) === 'paused'
function flowControls(f) {
  if (!flowModes) return ''
  const mode = flowMode(f), paused = flowPaused(f), stopping = mode === 'stopping'
  const jobs = records.filter((j) => j.flow === f.key && busy(j))
  const swaps = (handoffs || []).filter((h) => h.flow === f.key)
  const groups = new Set(jobs.map((j) => j.chain)).size + swaps.length
  const finishing = jobs.filter((j) => j.status === 'running' && !j.chatOnly).length +
    swaps.filter((h) => h.stage !== '等待工作流继续').length
  const status = stopping ? '正在停止' : paused
    ? finishing ? '暂停中 · 等本轮完成' : '已暂停'
    : mode === 'stopped' ? '已停止' : jobs.some((j) => j.status === 'blocked') ? '待人工处理'
    : jobs.some(recovering) ? '等待重试' : groups ? '运行中'
    : records.some((j) => j.flow === f.key && canTakeover(j)) ? '有协作可恢复' : '就绪'
  const desc = paused ? '继续未完成的派工、汇总和交接' : '让本轮完成，暂停此工作流的后续派工、汇总和交接'
  const act = paused ? 'resumeFlow' : 'pauseFlow'
  return `<section class="flow-controls ${mode}" aria-label="工作流控制">
    <div class="spread" role="status"><span>${status}</span><small>${groups ? groups + ' 组' : ''}</small></div>
    <div class="row"><button type="button" data-act="${act}" data-k="${esc(f.key)}" title="${desc}" ${stopping ? 'disabled' : ''}>
      ${icon(act, 15)}${paused ? '继续' : '暂停'}</button>
    <button type="button" data-act="stopFlow" data-k="${esc(f.key)}" title="停止此工作流全部任务的协作和交接" ${stopping || (!groups && !paused) ? 'disabled' : ''}>${icon('stopFlow', 14)}停止</button></div>
    ${paused ? '<small>退出主程序后无法从暂停处继续</small>' : ''}</section>`
}
function confirmStopFlow(f) {
  dialog('停止整个工作流？',
    `<strong>${esc(f.name)}</strong><div class="fine">将中断此工作流所有任务中的协作、单聊和交接，放弃待派工及待汇总的进度。其他工作流不受影响。</div>
    <div class="box">已保存的回复和文件修改会保留。停止后不能从暂停处继续，可以重新发消息。</div>`,
    btn('close', '取消') + btn('confirmStopFlow', '停止工作流', 'button stop', f.key))
}
function rail() {
  const f = flow()
  const members = membersOf(f)
  return `<aside class="rail">
 <div class="brand">${mark}AgentGroupPilot</div>
 ${btn('flows', icon('layers', 18) + `<span class="grow"><small>工作流</small>${narrowTitle(f.name)}</span>` + icon('down', 15), 'workflow wide')}
 ${flowControls(f)}
 <div class="railgroup"><div class="sectiontitle"><span>任务　${f.tasks.length}</span>${ib('newtask', 'plus', '新建任务')}</div>
 ${f.tasks.map((t) => btn('task', `<span class="dot ${records.some((j) => j.task === t.id && j.flow === f.key && busy(j)) ? 'run' : 'dim'}"></span>${narrowTitle(t.name, 'grow')}`, 'cardrow ' + (f.task === t.id ? 'current' : ''), t.id, t.goal)).join('')}</div>
 <div class="railgroup"><div class="sectiontitle"><span>独立窗口　${members.reduce((a, n) => a + matching(n).length, 0)} 个</span>${ib('layout', 'windows', '管理独立窗口')}</div>
 ${members
   .map((n) => {
     const a = matching(n, f),
       z = openFor(n) || a[0],
       w = z && store.windows[z.id]
     return btn(
       'show',
       av(n, 'sm') +
         narrowTitle(n.name, 'grow') +
         `<span class="wt">${z ? icon(w.follow ? 'follow' : 'pin', 13) + '屏 ' + (z.screen + 1) + (a.length > 1 ? ' · ' + a.length : '') : icon('pop', 14)}</span>`,
       'rperson ' + (n === selected() ? 'sel' : ''),
       n.id,
       z ? '定位 ' + n.name + ' · ' + (w.follow ? '跟随画布' : '固定会话') : '独立打开 ' + n.name,
     )
   })
   .join('')}</div><div class="spacer"></div>
 <button class="wecom-entry wide" data-act="wecom">${icon('bot', 18)}企业微信<span class="grow"></span><span id="wecom-state" class="${wecom?.state === 'online' && wecom.paired ? 'on' : ''}">${wecomLabel()}</span>${icon('right', 14)}</button>
 <div id="quota">${quotaHtml()}</div>
 <div class="screens"><button class="monitor-info wide" data-act="layout">${icon('screen2', 16)}<span class="grow" style="text-align:left">${hw.screens.length} 块显示器</span>${icon('right', 14)}</button>
 <div class="minis">${hw.screens
   .map(
     (m, i) =>
       `<button data-act="layout" class="mini" title="${screenName(i)} · ${m.w} × ${m.h}">${hw.slots
         .filter((x) => x.screen === i)
         .map(
           (x) =>
             `<i style="${rectStyle(x.r)};background:${x.id === 'main' ? '#6861d6' : colors(resolve(x.id)?.n)[0]}"></i>`,
         )
         .join('')}<span>${i + 1}</span></button>`,
   )
   .join('')}</div></div></aside>`
}
const globalAccess = '全局读写'
const accessBadge = (n) => n.perm === globalAccess ? '<span class="global-badge">全局读写</span>' : ''
function card(n) {
  const r = current(n)
  return `<div class="block ${selected() === n ? 'sel' : ''} ${connect === n.id ? 'source' : ''}" data-node="${n.id}" data-act="select" data-k="${n.id}" title="单击查看节点，双击打开独立窗口，右键管理节点">
 ${accessBadge(n)}
 <div class="btop">${av(n)}<div class="grow"><h3 class="ellipsis">${esc(n.name)}</h3><small>${r.tool}</small></div>${ib(editing ? 'config' : 'launch', editing ? 'settings' : 'pop', editing ? '节点设置' : '在独立窗口打开', n.id)}</div>
 <div class="bfoot spread">${statusTag(n)}<small>${r.rounds} 轮</small></div>
 ${editing ? btn('select', icon('plus', 12), 'pinlink', n.id, '拖至其他成员以设置权限') : ''}</div>`
}
const kv = (label, value) => `<div class="kv"><span>${label}</span><strong>${esc(value)}</strong></div>`
function inspector(n) {
  if (!n) return '<aside class="info"><h2>成员详情</h2><p class="fine">此工作流还没有成员。</p></aside>'
  const f = flow(),
    r = current(n),
    list = pages(n),
    pos = openFor(n),
    w = pos && store.windows[pos.id]
  const people = f.members.filter((m) => allows(n, m))
  const j = lastJob(r, f.task),
    updates = (failureText(j) || j?.answer || j?.text || r.note || taskOf().goal).slice(0, 300)
  return `<aside class="info">
 <div class="sectiontitle" style="margin-bottom:0"><h2>成员详情</h2>${btn('config', icon('settings', 15) + '配置', 'ghost compact', n.id)}</div>
 <div class="row">${av(n, 'lg')}<div class="grow"><div class="person ellipsis">${esc(n.name)}</div><div class="fine">${r.tool} · ${n.lead ? '工头' : isDesk(n) ? '只读联络员' : '打工仔'}</div></div>${statusTag(n)}</div>
 ${isDesk(n) ? '<small>能看本任务全队进度。转达时打开允许协作，说「传话 具体命令」，只交给已授权的工头。</small>' : ''}
 <div class="bodycopy fine">${esc(n.job)}</div>
 ${btn('launch', icon(pos ? 'windows' : 'pop', 16) + (pos ? '定位独立窗口 · 屏 ' + (pos.screen + 1) : '打开独立窗口'), 'primary wide', n.id)}
 ${recoveryPanel(j)}${waitingFor(j, f.members)}
 <div class="box"><div class="sectiontitle"><strong>当前会话</strong>${btn('history', '会话 ' + num(r.num) + icon('down', 13), 'textlink', n.id)}</div>
 ${kv('上下文', n.share ? '跨任务共用' : '每个任务独立')}${kv('对话轮数', r.rounds + ' 轮')}
 <div class="kv"><span>模型</span><strong>${modelReadout(n, taskOf(f), r)}</strong></div>
 <div class="kv"><span>窗口模式</span>${pos ? btn('pin', icon(w.follow ? 'follow' : 'pin', 13) + (w.follow ? '跟随画布' : '固定当前') + icon('down', 12), 'textlink compact', pos.id) : '<strong>默认固定</strong>'}</div>
 ${handoffFor(r.sid)
    ? btn('handoff', '查看交接', 'wide button', n.id) + btn('cancelHandoff', '取消交接', 'wide button stop', handoffFor(r.sid).id)
    : btn('handoff', icon('swap', 16) + '新会话接手', 'wide button', n.id)}</div>
 <div><div class="sectiontitle"><strong>${j ? '最新进展' : r.note ? '交接摘要' : '当前任务目标'}</strong>${btn('edittask', '编辑任务', 'textlink')}</div><div class="bodycopy fine remark">${esc(updates)}</div></div>
 <div class="rule"></div>
 <div><div class="sectiontitle"><strong>允许主动联系</strong><span class="mut">${n.lead ? '全部成员' : people.length + ' 位成员'}</span></div>
 <div class="people">${people.map((p) => btn('select', `<span style="color:${colors(p)[0]}">${icon(colors(p)[3], 13)}</span>${esc(p.name)}`, 'circlelink', p.id)).join('') || '<small>仅可回复已有请求</small>'}</div></div>
 <div><div class="sectiontitle"><strong>工作资料</strong>${btn('config', '编辑', 'textlink', n.id)}</div><div class="row fine" style="gap:7px">${icon('folder', 15)}${narrowTitle(n.folder || '独立启动目录', 'grow')}${accessBadge(n) || `<span class="tag">${esc(n.perm)}</span>`}</div>
 <div class="row fine" style="gap:7px;margin-top:9px">${icon('note', 15)}${docSummary(n.docs)}</div></div>
 </aside>`
}
function recordName(j) {
  const f = flow(j.flow)
  return person(j.node, f)?.name || (f.removedNames?.[j.node] || '成员') + '（已删除）'
}
function logs() {
  return records
    .filter((j) => j.flow === store.work && j.task === flow().task)
    .reverse()
    .map(
      (j) =>
        `<button class="actline" data-act="record" data-k="${j.id}"><time>${stamp(j)}</time>${av(person(j.node) || {}, 'tiny')}<strong>${esc(recordName(j))}</strong>${statusTagFor(j)}${narrowTitle(failureText(j) || j.answer || j.text, 'grow')}</button>`,
    )
}
function statusTagFor(j) {
  const [s, cls] = jobState(j)
  return `<span class="status ${cls}">${s}</span>`
}
function canvas() {
  const members = membersOf(),
    n = selected(),
    t = taskOf(),
    history = logs()
  root.innerHTML = `<div class="work">${rail()}<section class="desk">
 <header class="bar"><div class="grow"><div class="row"><h1 class="ellipsis">${esc(t.name)}</h1><span class="code">${esc(t.no)}</span>${ib('edittask', 'pen', '查看或编辑任务目标')}</div><div class="intro">${narrowTitle(t.goal)}</div></div>
 <div class="tools">${btn('runtime', icon('settings', 16) + '<span class="optxt">运行设置</span>', 'button', '', '运行设置')}<div class="divider widebar"></div>${btn('layout', icon('screen2', 17) + '<span>布局管理</span>', 'button')}${btn('tile', icon('tiles', 16) + (hw.screens.length > 1 ? '双屏平铺' : '一键平铺'), 'primary')}</div></header>
 <div class="body"><div class="middle"><section class="area">
 ${deskNotices(flow(), t)}
 <div class="toolrow"><div class="row"><h3>协作画布</h3><span class="mut">${members.length} 名成员</span></div><div class="row gap6">
 ${btn('templates', icon('layers', 15) + '团队模板', 'button')}${btn('wire', icon('link', 15) + (editing ? '完成连线' : '编辑连线'), editing ? 'minor' : 'button')}${btn('newmember', icon('plus', 15) + '新建 AI', 'button')}</div></div>
 <div class="board"><svg class="wires"></svg>${members.map(card).join('')}${n ? '' : `<div class="welcome">${mark}<h2>先给工作流组个队</h2><p class="fine">工头负责协调，你可以随时和任意成员对话。</p><div class="row">${btn('starter', icon('people', 16) + '创建三人评审组', 'primary')}${btn('newmember', '自己添加', 'button')}</div><small>工头和正确性评委用 Codex，简化评委用 DeepSeek<br>默认只读，发送消息后才会调用模型。</small></div>`}</div>
 <div class="bottomtools"><div class="zoom">${ib('out', 'minus', '缩小')}${Math.round(zoom * 100)}%${ib('in', 'plus', '放大')}<span class="divider"></span>${ib('fit', 'fit', '整理布局')}</div>
 <div class="grow"></div>${editing ? `<span class="pill">${connect ? '点选可联系的成员' : '从 + 拖出连线，或依次点击两名成员'}</span>` : `<div class="legend">${icon('two', 17)}双向联系　${icon('arrow', 17)}单向联系 <span class="divider"></span>连线仅表示通信权限</div>`}</div>
 </section>
 <section class="activity"><div class="sectiontitle"><div class="row">${icon('time', 16)}<h3>协作动态</h3></div>${btn('logs', '查看记录' + icon('right', 13), 'ghost compact')}</div>${history.slice(0, 3).join('') || '<span class="mut">暂无协作记录</span>'}</section>
 </div>${inspector(n)}</div></section></div>`
  $('.board').style.minHeight = members.length > 5 ? Math.ceil(members.length / 2) * 165 + 'px' : ''
  draw()
}
function draw() {
  const board = $('.board')
  if (!board) return
  const members = membersOf(),
    active = selected()?.id,
    els = $$('.block'),
    box = {},
    W = board.clientWidth,
    H = board.clientHeight,
    rows = Math.ceil(els.length / 2),
    count = els.length
  const points = {
    1: [[0.5, 0.5]],
    2: [
      [0.26, 0.5],
      [0.74, 0.5],
    ],
    3: [
      [0.5, 0.23],
      [0.25, 0.76],
      [0.75, 0.76],
    ],
    4: [
      [0.25, 0.25],
      [0.75, 0.25],
      [0.25, 0.75],
      [0.75, 0.75],
    ],
    5: [
      [0.5, 0.5],
      [0.245, 0.183],
      [0.755, 0.183],
      [0.245, 0.817],
      [0.755, 0.817],
    ],
  }[count]
  els.forEach((el, i) => {
    const n = members[i],
      point = points?.[i] || [i % 2 ? 0.75 : 0.25, (Math.floor(i / 2) + 0.5) / rows],
      w = el.offsetWidth * zoom,
      h = el.offsetHeight * zoom
    const x = clamp((n.x ?? point[0]) * W, w / 2 + 10, W - w / 2 - 10),
      y = clamp((n.y ?? point[1]) * H, h / 2 + 9, H - h / 2 - 9)
    Object.assign(el.style, {
      left: x - el.offsetWidth / 2 + 'px',
      top: y - el.offsetHeight / 2 + 'px',
      transform: 'scale(' + zoom + ')',
    })
    if (editing) $('.pinlink', el).style.left = (x > W / 2 ? 0 : 100) + '%'
    box[n.id] = { x, y, w, h }
  })
  let svg = ''
  for (const [i, a] of members.entries())
    for (const b of members.slice(i + 1)) {
      const ab = allows(a, b),
        ba = allows(b, a)
      if (!ab && !ba) continue
      let A = box[a.id],
        B = box[b.id],
        dx = B.x - A.x,
        dy = B.y - A.y,
        hor = Math.abs(dy) < A.h * 0.9 || Math.abs(dx) > Math.abs(dy) * 2.4,
        sx = Math.sign(dx) || 1,
        sy = Math.sign(dy) || 1
      const x1 = A.x + (hor ? (sx * A.w) / 2 : a.lead && Math.abs(dx) > 55 ? A.w * 0.25 * sx : 0),
        y1 = A.y + (hor ? 0 : (sy * A.h) / 2),
        x2 = B.x - (hor ? (sx * B.w) / 2 : b.lead && Math.abs(dx) > 55 ? B.w * 0.25 * sx : 0),
        y2 = B.y - (hor ? 0 : (sy * B.h) / 2)
      const mx = (x1 + x2) / 2,
        my = (y1 + y2) / 2,
        d = hor
          ? `M${x1} ${y1} C${mx} ${y1} ${mx} ${y2} ${x2} ${y2}`
          : `M${x1} ${y1} C${x1} ${my + sy * 15} ${x2} ${my - sy * 15} ${x2} ${y2}`
      const c = [a.id, b.id].includes(active) ? '#7774e8' : '#95a4bf'
      const cap = (x, y, dir, on) =>
        on
          ? `<path d="M-11 -4.5 -3 0 -11 4.5" transform="translate(${x} ${y}) rotate(${hor ? (dir * sx > 0 ? 0 : 180) : dir * sy * 90})" stroke="${c}" fill="none" stroke-linecap="round" stroke-linejoin="round" stroke-width="2"/>`
          : `<circle cx="${x}" cy="${y}" r="3.5" fill="white" stroke="${c}" stroke-width="1.5"/>`
      svg += `<path d="${d}" fill="none" stroke="${c}" stroke-width="1.8"/>${cap(x1, y1, -1, ba)}${cap(x2, y2, 1, ab)}<path data-act="edge" class="edge" data-k="${a.id}:${b.id}" d="${d}" fill="none" stroke-width="18" stroke="transparent"><title>查看通信权限</title></path>`
    }
  if (drag?.wire)
    svg += `<path d="M${drag.start} L${drag.end}" fill="none" stroke="#5b57df" stroke-dasharray="6 4" stroke-width="2"/>`
  $('.wires').innerHTML = svg
}
function readable(j) {
  if (j.source === '协作回传') {
    try {
      return JSON.parse(j.text)
        .map((r) => r.name + ' · ' + r.reply)
        .join('\n\n')
    } catch {}
  }
  return j.text
}
// Keep rendering local. Model output must never create active HTML or fetch images.
const markdown = markdownit({ html: false, breaks: true })
markdown.renderer.rules.image = (tokens, i) => esc('[图片 · ' + (tokens[i].content || '未加载') + ']')
markdown.renderer.rules.link_open = (tokens, i) =>
  `<button type="button" class="md-link" data-act="linkAddress" data-k="${esc(tokens[i].attrGet('href'))}" title="查看链接地址">`
markdown.renderer.rules.link_close = () => '</button>'
markdown.renderer.rules.table_open = () => '<div class="table-scroll"><table>'
markdown.renderer.rules.table_close = () => '</table></div>'
const renderedAnswers = new WeakMap()
function formatted(text) {
  try {
    return markdown.render(text)
  } catch {
    return `<div class="plain">${esc(text)}</div>`
  }
}
function answerHtml(job) {
  if (!renderedAnswers.has(job)) renderedAnswers.set(job, formatted(job.answer))
  return renderedAnswers.get(job)
}

function isDispatch(job) {
  const text = job.answer.trimStart()
  const marker = '\x60\x60\x60agp'
  return (
    !!job.targets ||
    job.status === 'waiting' ||
    text.startsWith(marker) ||
    (job.status === 'running' && !!text && marker.startsWith(text))
  )
}

// Jobs arrive in creation order. A chain starts with one user request, but its
// answer can be several calls later, after one or more rounds of peer feedback.
function conversation(r, task) {
  const roots = new Map(),
    direct = new Map(),
    all = []
  for (const job of records) {
    if (job.task !== task) continue
    if (!roots.has(job.chain)) roots.set(job.chain, job)
    if (job.sid !== r.sid) continue
    const request = roots.get(job.chain)
    const human = request === job && job.source === '你'
    all.push({ request: job, reply: job, human })
    if (request.sid === r.sid && request.source === '你')
      direct.set(job.chain, { request, reply: job, human: true })
  }
  const turns = [...direct.values()]
  const hasTeam = all.length > turns.length || turns.some(({ reply }) => isDispatch(reply))
  return { turns, all, hasTeam }
}
function dispatchHtml(job, members) {
  if (job.targets) return esc(job.answer)
  if (job.status === 'running') return '正在派工…'
  if (job.status === 'stopping') return '正在停止…'
  try {
    const calls = JSON.parse(job.answer.trimStart().slice(6, -3).trim()).send
    return calls
      .map((call) => {
        const member = members.find((n) => n.id === call.to)
        const link = member
          ? btn('show', icon('pop', 13) + esc(member.name), 'circlelink', member.id)
          : esc(call.to)
        return `<strong>→ ${link}</strong><div class="plain">${esc(call.message)}</div>`
      })
      .join('')
  } catch {
    return '派工内容不完整，可在详情查看原文。'
  }
}
function failureText(job) {
  // Older versions stored the raw app-server rejection only.
  if (/^thread\/resume\b.*already has an active writer/i.test(job?.error || ''))
    return 'Codex 原会话被占用，这条消息未发送。重试时如果仍被占用，会从上次对话创建分支，无需退出 Codex。'
  return job?.error
}
function countdown(seconds) {
  const left = Math.max(0, Math.ceil(seconds))
  const hours = Math.floor(left / 3600)
  return (hours ? hours + ':' : '') + num(Math.floor(left / 60) % 60) + ':' + num(left % 60)
}
let countdownTimer
function tickCountdown() {
  // Only touch the timer labels. Leave the transcript, selection and draft in place.
  const labels = $$('[data-retry-at]')
  for (const el of labels) el.textContent = countdown(Number(el.dataset.retryAt) - Date.now() / 1000)
  countdownTimer = labels.length ? setTimeout(tickCountdown, 1000) : null
}
function retryClock(job) {
  if (job.retryLeft != null) return '已暂停 · ' + countdown(job.retryLeft)
  if (bridge && !countdownTimer) countdownTimer = setTimeout(tickCountdown, 1000)
  return `<span data-retry-at="${esc(job.retryAt)}">${countdown(job.retryAt - Date.now() / 1000)}</span>`
}
function offerTakeover(jobId) {
  const job = records.find((j) => j.id === jobId)
  if (!canTakeover(job)) return msg('本轮状态已变化，请查看最新进展')
  const f = flow(job.flow), n = person(job.node, f), t = taskOf(f, job.task)
  if (flowPaused(f)) return msg('请先继续工作流再接手')
  if (!n || !t || current(n, t.id).sid !== job.sid) return msg('会话已变化，请核对最新记录')
  const path = restorable[jobId] || records.filter((j) => j.chain === job.chain && j.status === 'waiting')
    .map((j) => j.node).reverse()
  const names = [n.id, ...path].map((k) => person(k, f)?.name).join(' → ')
  const rev = revision
  const review = needsScopeReview(job)
  if (job.status === 'blocked' && job.deskFault?.request)
    return offerDeskReview(job, f, t, n, rev)
  form('新会话接手 · ' + n.name,
    `<div class="box"><strong>${esc(t.name)}</strong>
      <div class="remark">${esc(names)}</div>
      <div class="fine">${restorable[jobId] ? '确认后恢复原协作的等待关系。' : '上游继续等待。'}已完成的回复会保留，收到结果后继续汇总。</div></div>
    <div class="fine">${esc(job.tool)} · ${esc(n.perm)} · ${n.share ? '此成员跨任务共用会话' : '仅此任务'}。保留职责、工作目录、必读资料和连线。旧会话只读归档，不传入历史对话或其他评委的答复。</div>
    <details><summary>查看原派工和失败原因</summary>
      <div class="remark">${esc(job.text)}</div><div class="err">${esc(job.retryLog?.at(-1)?.error || job.error)}</div>
    </details>
    ${savedProgress(job)}
    ${handoffField(handoffDraft({ f, n, t }, job))}
    <small>${esc(job.retryReason)}。仅发送你确认的新说明，仍执行原有安全检查。</small>
    ${review ? tick('confirmed', '我已核对范围。草稿仅盘点已有成果，未带入被拦截的请求。', false) : ''}`,
    '确认接手并继续', (v) => {
      if (!v.note?.trim()) return msg('请填写工作说明')
      if (review && !v.confirmed) return msg('请核对任务范围并勾选确认')
      const latest = records.find((j) => j.id === jobId)
      if (rev !== revision || !canTakeover(latest) || latest.sid !== job.sid ||
          latest.attempt !== job.attempt || latest.status !== job.status)
        return msg('协作状态已变化，请重新核对')
      command('takeover', { jobId, rev, sid: job.sid, status: job.status, attempt: job.attempt,
        note: v.note.trim(), confirmed: true })
    })
}
function recoveryPanel(job, detail = false) {
  if (!recovering(job) && !canTakeover(job)) return ''
  const timed = job.status === 'retrying'
  const paused = job.retryLeft != null || flowModes?.[job.flow] === 'paused'
  const key = [job.id, job.status, job.attempt].join(':')
  const label = timed ? `等待重试 · 第 ${job.attempt + 1}/3 次 · ${retryClock(job)}`
    : restorable[job.id] ? '原协作可恢复' : '待人工处理'
  return `<div class="failed-message recovery">
    <strong>${label}</strong><div>${esc(job.retryReason)}</div>
    ${!detail && job.checkpoints?.length ? `<small>进度已保存 · ${stamp(job.checkpoints.at(-1))}</small>` : ''}
    <div class="row">${paused ? '请先继续工作流' : canTakeover(job) ? btn('takeover', '新会话接手', 'primary compact', job.id) : ''}
    ${!paused && recovering(job) && !job.deskFault?.request ? btn('retryNow', timed ? '立即重试' : '核对后重试', 'button compact', key) : ''}
    ${timed ? btn('cancelRetry', '取消重试', 'textlink compact', key) : ''}
    ${detail ? '' : btn('record', '详情', 'textlink compact', job.id)}</div></div>`
}
function waitingFor(job, members) {
  if (job && ['unknown', 'stopped'].includes(job.status)) {
    const leaf = records.find((j) => j.chain === job.chain && restorable[j.id]?.includes(job.node) && canTakeover(j))
    if (leaf) return `<div class="failed-message">原协作可恢复
      <div>${btn('takeover', esc(members.find((m) => m.id === leaf.node)?.name) + ' · 新会话接手', 'button compact', leaf.id)}</div></div>`
  }
  if (job?.status !== 'waiting') return ''
  const issues = records.filter((j) => j.chain === job.chain && recovering(j))
  if (!issues.length) return ''
  return `<div class="failed-message">等以下成员恢复后自动汇总${issues.map((j) =>
    `<div class="row">${btn('show', esc(members.find((m) => m.id === j.node)?.name || '查看成员'), 'textlink compact', j.node)}
    ${statusTagFor(j)} ${j.status === 'retrying' ? retryClock(j) : ''}</div>`).join('')}</div>`
}
function controlRetry(cmd, key) {
  const [jobId, status, attempt] = key.split(':')
  const job = records.find((j) => j.id === jobId)
  if (!recovering(job) || job.status !== status || job.attempt !== Number(attempt))
    return msg('本轮状态已变化，请查看最新进展')
  const submit = (confirmed) => {
    dismissModal()
    command(cmd, { jobId, status, attempt: job.attempt, confirmed })
  }
  if (status === 'retrying') return submit(false)
  const member = person(job.node, flow(job.flow))
  form('核对后重试', `<strong>${esc(member.name)} · ${esc(job.retryReason)}</strong>
    <div class="err">${esc(failureText(job))}</div>
    <p>请核对任务、原会话和已完成的操作，确认本次请求可以再次执行。只重试该成员的这一轮，成功后继续原协作。</p>`,
    '确认重试本轮', () => submit(true))
}
function retryWarning(request, reply) {
  if (request !== reply || request.targets || isDispatch(request))
    return '重发会从你的原始提问重新开始协作，可能重复派工。'
  if (reply.retryReason) return reply.retryReason + '。请确认可以再次执行本轮请求。'
  if (
    request.turn ||
    request.provider ||
    reply.status !== 'failed' ||
    /超时|运行时已退出|turn\/start|session\/prompt/.test(reply.error)
  )
    return '上次操作可能已经执行。请先核对结果，避免重复操作。'
  return ''
}
function failurePanel(request, reply, canRetry) {
  if (recovering(reply) || canTakeover(reply)) return recoveryPanel(reply)
  if (reply.replacedBy) return '<div class="fine">已由新会话接手，原失败记录保留在详情中。</div>'
  if (!reply.error) return ''
  if (reply.status === 'unknown' || reply.status === 'stopped') {
    const resume = waitingFor(reply, flow(reply.flow)?.members || [])
    if (resume) return resume
  }
  const error = (reply.status === 'failed' && reply.retryReason ? reply.retryReason + ' · ' : '') + failureText(reply)
  if (!canRetry || request.chatOnly || !['failed', 'stopped', 'unknown'].includes(reply.status))
    return `<div class="err">${esc(error)}</div>`
  if (records.some((j) => j.retryOf === request.id))
    return '<div class="fine">这条消息已重发，原始错误可在详情查看。</div>'
  const warn = retryWarning(request, reply)
  return `<div class="failed-message">
    <div>${esc(error)}</div>
    <div class="row">${btn('retry', icon('follow', 14) + (warn ? '核对后重试' : '重试'), 'button compact', request.id)}
    ${btn('editRetry', icon('pen', 14) + '编辑重发', 'textlink compact', request.id)}</div></div>`
}
function transcript({ n, t, r, f, old }, messages, expanded) {
  const turns = expanded ? messages.all : messages.turns
  const members = membersOf(f, t)
  const canForward = !old && !flowPaused(f) && members.some((m) => allows(n, m))
  const head = `<div class="box"><strong>${esc(t.name)}</strong><div class="fine remark">${esc(t.goal)}</div>
 ${r.verified
    ? `<details class="handoff-summary" ${turns.length ? '' : 'open'}><summary>交接摘要 · 双方已确认</summary><div class="prose">${formatted(r.note)}</div></details>`
    : r.note ? '<div class="rule"></div><strong>交接摘要</strong><div class="fine remark">' + esc(r.note) + '</div>' : ''}
 ${n.share ? '<small>共用上下文，当前只显示本任务的消息。</small>' : ''}</div>`
  if (!turns.length)
    return (
      head +
      `<div class="reply">${av(n, 'sm')}<div class="grow"><div class="who">${esc(n.name)}</div><div class="prose plain">${esc(n.job)}</div>
 <div class="fine">${messages.hasTeam ? '还没有直接对话。点上方「协作过程」可查看我参与的工作。' : n.lead ? '告诉我你想讨论的事，需要时可以指定同事一起参与。' : '可以直接发消息给我，或让工头安排工作。'}</div></div></div>`
    )
  return (
    head +
    turns
      .map(({ request, reply, human }) => {
        const dispatch = isDispatch(reply)
        const branch =
          request.forkedFrom || reply.forkedFrom
            ? '<div class="branch-note">原会话被占用，已保留上下文并在新分支继续。后续消息不会同步到原会话。</div>'
            : ''
        let body = ''
        if (reply.status === 'paused' && (!expanded || !dispatch)) body = '工作流已暂停 · ' + esc(reply.pauseReason)
        else if (!dispatch) body = answerHtml(reply)
        else if (expanded) body = dispatchHtml(reply, members)
        else if (busy(reply)) body = '正在协作…'
        if (!expanded && reply.status === 'waiting') body = waitingFor(reply, members) || body
        const forward =
          canForward && !dispatch && reply.status === 'done'
            ? btn('forward', '转给同事', 'textlink compact', reply.id)
            : ''
        const handled =
          reply.needsReply && !old ? btn('handled', '标为已处理', 'textlink compact', reply.id) : ''
        const input = human
          ? `<div class="human"><small>你 · ${request.via === '企业微信' ? '企业微信 · ' : ''}${request.retryOf ? '重发 · ' : ''}${stamp(request)}</small><div class="bubble">${esc(request.text)}</div></div>`
          : `<div class="internal" data-chain="${esc(request.chain)}"><strong>${esc(request.source)} · ${stamp(request)}</strong><div class="prose">${formatted(readable(request))}</div></div>`
        return `${input}
 <div class="reply${expanded && dispatch ? ' dispatch' : ''}" data-chain="${esc(reply.chain)}">${av(n, 'sm')}<div class="grow"><div class="who">${esc(n.name)}${statusTagFor(reply)}${handled}${btn('record', '详情', 'textlink compact', reply.id)}${forward}</div>
 ${branch}<div class="prose">${body || (busy(reply) && !recovering(reply) ? '等待回复…' : '')}</div>${failurePanel(request, reply, human && !old)}</div></div>`
      })
      .join('')
  )
}
let showTeam = false,
  directScroll = 0
function toggleTeam() {
  if (showTeam) {
    showTeam = false
    chat()
    $('.chatlog').scrollTop = directScroll
    return
  }
  const log = $('.chatlog')
  directScroll = log.scrollTop
  const top = log.getBoundingClientRect().top
  const chain = $$('.reply[data-chain]', log).find((el) => el.getBoundingClientRect().bottom > top)?.dataset
    .chain
  showTeam = true
  chat()
  const steps = $$('.reading .internal, .reading .dispatch')
  const target = steps.find((el) => el.dataset.chain === chain) || steps.at(-1)
  target?.scrollIntoView({ block: 'start' })
}
const draftKey = (c) => [id, c.t.id, c.r.sid].join('-')
function chat() {
  const c = resolve(id)
  if (!c) {
    root.innerHTML = ''
    return
  }
  const { n, t, r, w, f, old } = c,
    active = f.task === t.id && f.key === store.work,
    location = slot(id)
  const activeJob = lastJob(r),
    working = busy(activeJob),
    waiting = !old && status(n, f, t.id)[1] === 'attention',
    paused = flowPaused(f),
    auto = !paused && (autoTalk[draftKey(c)] ?? true)
  const draft = userText[draftKey(c)] || ''
  const previous = $('.chatlog'),
    priorTop = previous?.scrollTop || 0,
    bottom = previous ? previous.scrollHeight - previous.clientHeight - priorTop : 0
  const focused = document.activeElement === $('#say'),
    cursor = $('#say')?.selectionStart,
    selectionEnd = $('#say')?.selectionEnd
  const newTopic = htmlKey !== draftKey(c)
  htmlKey = draftKey(c)
  const messages = conversation(r, t.id)
  if (newTopic || !messages.hasTeam) showTeam = false
  const internal = (working || canTakeover(activeJob) || waitingFor(activeJob, f.members)) && !showTeam &&
    activeJob.task === t.id && !messages.turns.some((m) => m.reply === activeJob)
  const rounds = (showTeam ? messages.all : messages.turns).filter(
    ({ reply }) => reply.status === 'done',
  ).length
  const teamButton = messages.hasTeam
    ? btn(
        'toggleTeam',
        showTeam ? '只看对话' : '协作过程',
        showTeam ? 'minor compact' : 'ghost compact',
        '',
        showTeam ? '隐藏 AI 之间的沟通' : '显示本会话的派工和回传',
      )
    : ''
  post('caption', {
    caption:
      (paused ? '【工作流暂停】' : waiting ? '【待你回复】' : '') +
      n.name +
      '   /   ' +
      t.name +
      '   ·   ' +
      r.tool +
      '   ·   ' +
      (old ? '只读' : w.follow ? '跟随画布' : '固定'),
  })
  root.innerHTML = `<section class="chat">
 <header class="chatbar">${av(n, 'lg')}<div class="grow"><div class="row"><h2 class="ellipsis">${esc(n.name)}</h2>${old || paused ? '' : accessBadge(n)}<span class="${waiting ? '' : 'optional'}">${old ? '<span class="tag">只读</span>' : statusTag(n, f, t.id)}</span></div><div class="mut ellipsis">${modelReadout(n, t, r, old)}<span class="optional"> · ${r.tool} · ${n.share ? '跨任务共用' : '每个任务独立'} · ${esc(f.name)}</span></div></div>
 <div class="tools">${btn('pin', icon(old ? 'lock' : w.follow ? 'follow' : 'pin', 15) + (old ? '已归档' : w.follow ? '跟随画布' : '固定当前') + icon('down', 12), 'minor', id)}
 <span class="divider"></span>${btn('move', icon('screen', 16) + '屏 ' + ((location?.screen ?? 0) + 1), 'ghost pos', id, '移至其他显示器')}${ib('back', 'graph', '定位主画布') + ib('context', 'settings', '节点资料与会话设置', n.id)}</div></header>
 <div class="context">${btn('topics', icon('task', 15) + narrowTitle(t.name, 'grow') + icon('down', 13), 'ghost', n.id, '切换该窗口的任务')}<span class="divider optional"></span>${btn('history', icon('time', 15) + '会话 ' + num(r.num) + icon('down', 12), 'ghost', n.id, '查看或切换会话')}<span class="mut optional">${rounds} 轮</span><div class="grow"></div>
 ${teamButton}${old ? btn('latest', '回到当前会话', 'textlink') : btn('handoff', icon('swap', 15) + '新会话接手', 'textlink', n.id)}</div>
 ${w.compare ? `<div class="msgband old">${icon('two', 17)} 新旧会话对照中 · ${old ? '旧会话只读' : '新会话可继续对话'} ${btn('finishCompare', '结束对照')}</div>` : !active ? `<div class="msgband">${icon('pin', 14)}${narrowTitle((w.follow ? '跟随已暂停，画布正在查看其他团队「' : '本窗已固定，画布正在查看「') + taskOf().name + '」')} ${f.key === store.work && t.teamId === taskOf(f).teamId ? btn('sync', '切到画布任务') : ''}</div>` : ''}
 ${paused ? `<div class="msgband flow-notice">${icon('pauseFlow', 15)}工作流已暂停 · ${working ? '本轮结束后暂不派工或汇总' : '空闲成员可只读单聊'}${btn('back', '主画布')}</div>` : ''}
 ${!old && isDesk(n) ? deskNotices(f, t, n) : ''}
 ${internal ? recoveryPanel(activeJob) || waitingFor(activeJob, f.members) : ''}
 <div class="chat-scroll"><div class="chatlog"><div class="reading"><div class="time">${esc(t.no)}　·　${showTeam ? '含协作过程' : old ? '会话存档' : '本次讨论'}</div>${transcript(c, messages, showTeam)}</div></div></div>
 ${
   old
     ? `<div class="row archived">${icon('lock', 16)} 旧会话仅供查阅　${btn('openLatest', '另开当前会话', 'button compact')}</div>`
     : `<div class="compose"><div class="write"><textarea id="say" maxlength="24000" placeholder="给${esc(n.name)}发消息…" aria-label="输入消息">${esc(draft)}</textarea>
 <div class="row">${btn('context', icon('folder', 15) + '工作资料', 'ghost', n.id)}<span class="grow"></span>${paused ? '<span class="chk">' + icon('lock', 14) + '只读单聊</span>' : `<label class="chk"><input type="checkbox" id="auto" ${auto ? 'checked' : ''}>允许协作</label>`}
 ${working ? btn('stop', '停止协作', 'stop button', activeJob.chain) : btn('send', icon('send', 18), 'primary send', '', '发送消息')}</div></div>
 <div class="dockhint">${paused && working ? '在主画布继续工作流 · 停止会中断本次协作' : working ? '此会话正在运行 · 停止会中断本次关联的所有成员' : auto ? `可联系授权成员 · 全队最多 ${turnBudget} 轮 · Enter 发送` : '仅此 AI 回复 · Enter 发送 · Shift + Enter 换行'}</div></div>`
 }
 </section>`
  const log = $('.chatlog')
  turnNav.mount(log, showTeam ? messages.all : messages.turns)
  log.scrollTop = newTopic || bottom < 50 ? log.scrollHeight : priorTop
  if (focused && !newTopic && $('#say')) {
    $('#say').focus()
    $('#say').setSelectionRange(cursor, selectionEnd)
  }
}
function render() {
  if (!store) return
  const exchange = handoffWindow(id)
  if (exchange) return renderHandoff(exchange)
  if (home) {
    if (!store.flows.length) {
      root.innerHTML = `<div class="welcome">${mark}<h2>新建一个工作流</h2>
        <p class="fine">先写下目标，再添加一起工作的 AI。</p>
        <div class="row">${btn('newflow', icon('plus', 16) + '新建工作流', 'primary')}${btn('importWorkflow', icon('upload', 16) + '导入工作流或模板')}${btn('runtime', '运行设置')}</div></div>`
      return
    }
    const y = $('.rail')?.scrollTop || 0,
      top = $('.info')?.scrollTop || 0
    canvas()
    showRuntimeHealth()
    $('.rail').scrollTop = y
    if ($('.info')) $('.info').scrollTop = top
  } else chat()
}
const rectStyle = (v) =>
  `left:${100 * v[0]}%;top:${100 * v[1]}%;width:${100 * (v[2] - v[0])}%;height:${100 * (v[3] - v[1])}%`
function createBinding(k, n, f, t, r = current(n, t)) {
  store.windows[k] = { ...binding(n, f, t), sid: r.sid }
}
function launch(n, f, t, force = false, focus = false) {
  if (!n || n.teamId !== taskOf(f, t)?.teamId) return
  const handoff = handoffFor(current(n, t).sid)
  if (handoff) return showHandoff(handoff)
  let old = force ? null : focus ? matching(n, f)[0] : openFor(n, f, t)
  if (old) {
    post('focus', { id: old.id })
    return
  }
  let k = store.windows[n.id] && slot(n.id) ? uid() : n.id
  if (store.windows[k] && store.windows[k].flow !== f.key) k = uid()
  createBinding(k, n, f, t)
  persist()
  const count = hw.slots.length - 1,
    screen = hw.screens.length > 1 && (!n.lead || force) ? 1 : 0
  const off = (count % 4) * 0.034,
    l = screen === 0 ? 0.555 - off : 0.06 + off * 2
  post('place', { slots: [{ id: k, screen, r: [l, 0.06 + off, l + 0.43, 0.915 + off * 0.5] }], id: k })
}
function prepare(kind) {
  const f = flow(),
    members = membersOf(f),
    keys = ['main'],
    wins = copy(store.windows)
  for (const n of members) {
    let x = openFor(n, f) || matching(n, f).find((y) => !resolve(y.id)?.old),
      k = x?.id || n.id
    if (!x && slot(k)) k = uid()
    if (!x) wins[k] = binding(n, f)
    if (wins[k].compare) delete wins[k].compare
    keys.push(k)
  }
  const rows = []
  for (const x of hw.slots) {
    if (!keys.includes(x.id) && wins[x.id]) keys.push(x.id)
    if (wins[x.id]?.compare) delete wins[x.id].compare
  }
  const add = (id, screen, r) => rows.push({ id, screen, r })
  function grid(ks, screen, l = 0, cols = 2) {
    if (!ks.length) return
    cols = Math.min(cols, ks.length)
    const nr = Math.ceil(ks.length / cols)
    ks.forEach((k, i) => {
      const col = i % cols,
        row = Math.floor(i / cols),
        nn = Math.min(cols, ks.length - row * cols)
      add(k, screen, [l + ((1 - l) * col) / nn, row / nr, l + ((1 - l) * (col + 1)) / nn, (row + 1) / nr])
    })
  }
  if (kind === 'one' || hw.screens.length < 2) {
    add('main', 0, [0, 0, keys.length > 1 ? 0.5 : 1, 1])
    grid(keys.slice(1), 0, 0.5, keys.length > 3 ? 2 : 1)
  } else if (kind === 'focus') {
    add('main', 0, [0, 0, 1, 1])
    grid(keys.slice(1), 1, 0, keys.length > 5 ? 3 : 2)
  } else {
    const lead = members.findIndex((n) => n.lead),
      work = keys.slice(1)
    if (lead >= 0) {
      add('main', 0, [0, 0, 0.61, 1])
      add(work.splice(lead, 1)[0], 0, [0.61, 0, 1, 1])
    } else add('main', 0, [0, 0, 1, 1])
    grid(work, 1, 0, work.length > 4 ? 3 : 2)
  }
  return { kind, rows, wins }
}
function snapshot() {
  return { kind: 'live', rows: copy(hw.slots), wins: copy(store.windows) }
}
function applyLayout(l) {
  const target = l.rows.map((s) => copy(s))
  const missing = target.some((x) => !hw.screens[x.screen])
  if (missing) {
    msg('显示器配置已变，请改用「单屏集中」')
    return
  }
  for (const x of target) if (x.id !== 'main' && l.wins[x.id]) store.windows[x.id] = copy(l.wins[x.id])
  store.last = { flow: store.work, rows: target, wins: copy(store.windows) }
  persist()
  dismissModal()
  post('layout', { id: 'main', slots: target })
  msg('已应用布局 · ' + target.length + ' 个独立窗口')
}
function layoutDialog(l = snapshot()) {
  layout = l
  const f = flow()
  const presets = [
    ['live', '当前桌面', '读取实际窗口', 'screen'],
    ['dual', '双屏协作', '画布与工头并排', 'tiles'],
    ['focus', '主屏专注', '成员集中在副屏', 'windows'],
    ['one', '单屏集中', '全部召回主屏', 'grid'],
  ]
  const header = presets
    .filter((p) => hw.screens.length > 1 || !['focus', 'dual'].includes(p[0]))
    .map(([k, title, d, g]) =>
      btn(
        'preset',
        icon(g, 22) +
          `<span><strong>${title}</strong><small style="display:block;margin-top:3px">${d}</small></span>`,
        'preset ' + (l.kind === k ? 'on' : ''),
        k,
      ),
    )
    .join('')
  const grids = hw.screens
    .map((m, i) => {
      const items = l.rows.filter((x) => x.screen === i)
      return `<div class="monitor"><div class="sectiontitle"><b>屏 ${i + 1} · ${i ? '扩展屏' : '主屏'}</b><small>${m.w} × ${m.h} · ${items.length} 窗口</small></div>
 <div class="screenbox">${
   items
     .map((x) => {
       const v = l.wins[x.id],
         n = x.id === 'main' ? { id: 'main', name: '协作画布' } : v && person(v.node, flow(v.flow))
       if (!n) return ''
       let label =
         x.id === 'main' ? '主窗口' : v.follow ? '跟随画布' : taskOf(flow(v.flow), v.task)?.no + ' · 固定'
       return `<button class="tile ${l.mark === x.id ? 'marked' : ''}" style="${tone(n)};${rectStyle(x.r)}" data-act="exchange" data-k="${x.id}" title="${esc(n.name)} · ${esc(label)}">${icon(colors(n)[3], 19)}<span>${esc(n.name)}</span><em>${esc(label)}</em></button>`
     })
     .join('') || '<div style="height:100%;display:grid;place-items:center;color:#8d9ab1">无窗口</div>'
 }</div><div class="stand"></div><div class="base"></div></div>`
    })
    .join('')
  const removed = hw.slots.filter((x) => !l.rows.find((r) => r.id === x.id)).length
  const named = store.presets.filter((o) => o.flow === f.key)
  const restore =
    store.last?.flow === f.key ? btn('restore', icon('time', 14) + '恢复上次应用', 'ghost compact') : ''
  dialog(
    '窗口布局',
    `<div class="presets">${header}</div><div class="displaygrid">${grids}</div>
 <div class="layfoot"><span class="mut">${l.mark ? '再选一个窗口与它互换位置' : removed ? '将收起 ' + removed + ' 个不在此布局中的窗口，保留会话记录。' : '依次点选两个窗口即可交换位置。仅调整本应用窗口。'}</span>${restore}</div>
 <div class="sectiontitle"><strong>已保存 · ${esc(f.name)}</strong>${btn('saveLive', icon('save', 15) + '保存当前桌面', 'textlink')}</div>
 <div class="saved">${named.map((p) => `<div class="layoutrow ${p.key === l.kind ? 'on' : ''}">${icon('windows', 16)}<div class="grow">${narrowTitle(p.name)}<small>${p.rows.length} 个窗口 · ${p.time}</small></div>${btn('load', p.key === l.kind ? '已选中' : '预览', 'textlink', p.key)}${ib('removePreset', 'close', '移除这个布局', p.key)}</div>`).join('') || '<span class="mut">手动拖好各个窗口后，可保存位置、大小和会话绑定。</span>'}</div>`,
    `${btn('savePlan', '另存预览布局', 'button')}<div class="grow"></div>${btn('close', '取消', 'ghost')}${btn('applyLayout', '应用布局 · ' + l.rows.length + ' 窗口', 'primary')}`,
    'wlayout',
  )
}
function saveLayout(actual) {
  const draft = actual ? snapshot() : copy(layout)
  form(
    actual ? '保存当前桌面' : '另存预览布局',
    field('布局名称', 'name', flow().name + ' · 布局 ' + (store.presets.length + 1)) +
      `<div class="fine">将保存 ${draft.rows.length} 个窗口的位置、大小与会话绑定。对话内容仍留在各自的会话中。</div>`,
    '保存',
    (v) => {
      if (!v.name.trim()) return msg('请输入布局名称')
      let key = uid(),
        picked = {
          key,
          flow: store.work,
          name: v.name.trim(),
          time: new Date().toLocaleString('zh-CN', { hour12: false }),
          rows: draft.rows,
          wins: draft.wins,
        }
      store.presets.push(picked)
      persist()
      layoutDialog({ ...copy(picked), kind: key })
      msg('布局已保存')
    },
  )
}
function dismissModal() {
  overlay.innerHTML = ''
  overlay.className = ''
  root.inert = false
  view = 'none'
  sheet = null
}
function dialog(title, body, foot = '', cls = '') {
  notice.textContent = ''
  root.inert = true
  view = title
  overlay.className = ''
  overlay.innerHTML = `<section class="modal ${cls}" role="dialog" aria-label="${esc(title)}"><div class="mtop"><h2 class="grow">${esc(title)}</h2>${ib('close', 'close', '关闭')}</div><div class="mcontent">${body}</div>${foot ? '<div class="mfoot">' + foot + '</div>' : ''}</section>`
}
function form(title, body, label, fn, style = 'primary') {
  dialog(title, body, btn('close', '取消', 'ghost') + btn('confirm', label, style))
  sheet = fn
}
function menu(anchor, body, point) {
  const r = point || anchor.getBoundingClientRect()
  root.inert = true
  view = 'menu'
  overlay.className = 'menu'
  overlay.innerHTML = `<div class="popup${point ? ' node-menu' : ''}">${body}</div>`
  const el = $('.popup')
  el.style.left = clamp(r.left - 2, 10, innerWidth - el.offsetWidth - 10) + 'px'
  el.style.top = clamp(r.bottom + 7, 10, innerHeight - el.offsetHeight - 10) + 'px'
}
const opt = (a, label, desc, k, on, g = '') =>
  btn(
    a,
    (g ? icon(g, 16) : '') +
      `<span class="grow">${esc(label)}${desc ? '<small>' + esc(desc) + '</small>' : ''}</span>` +
      (on ? icon('check', 15) : ''),
    'opt ' + (on ? 'active' : ''),
    k,
  )
const field = (label, k, v = '', rows = 0, ph = '') =>
  `<label class="field">${esc(label)}${rows ? `<textarea rows="${rows}" name="${k}" maxlength="24000" placeholder="${esc(ph)}">${esc(v)}</textarea>` : `<input name="${k}" maxlength="${k === 'name' ? 32 : 1024}" value="${esc(v)}" placeholder="${esc(ph)}">`}</label>`
const select = (label, k, v, opts) =>
  `<label class="field">${esc(label)}<select name="${k}">${opts.map((o) => `<option ${v === o ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select></label>`
const tick = (k, t, on, disabled = false) =>
  `<label class="chk"><input type="checkbox" name="${k}" ${on ? 'checked' : ''} ${disabled ? 'disabled' : ''}>${esc(t)}</label>`
function readInputs() {
  const out = {}
  for (const e of $$('[name]', overlay)) out[e.name] = e.type === 'checkbox' ? e.checked : e.value.trim()
  return out
}
function getContext(k) {
  if (!home) return resolve(id)
  const n = person(k),
    t = taskOf(),
    f = flow()
  return { n, t, f, r: current(n), list: pages(n), old: false }
}
function switchWindow(wid, f, member, t, r, follow = false) {
  store.windows[wid] = { flow: f.key, node: member.id, task: t.id, sid: r.sid, follow }
  dismissModal()
  save()
}
function activateTask(f, t) {
  // A following window stays on its last matching task while another team is on the canvas.
  const previous = taskOf(f)
  if (previous.teamId !== t.teamId) {
    for (const w of Object.values(store.windows)) {
      if (w.flow !== f.key || !w.follow) continue
      if (person(w.node, f)?.teamId === previous.teamId) w.task = previous.id
    }
  }
  f.task = t.id
}
function chooseTask(k) {
  const t = taskOf(flow(), k)
  if (!t) return
  activateTask(flow(), t)
  editing = false
  connect = ''
  dismissModal()
  save()
}
function bindMenu(target, k) {
  const c = resolve(k)
  if (!c) return
  const { f, t, w, old } = c
  menu(
    target,
    `<div class="fine">此窗口 · ${esc(c.n.name)}</div>` +
      opt('fixed', '固定当前会话', '保留「' + t.name + '」，不随主画布切换', k, !w.follow, 'pin') +
      opt('follow', '跟随画布', '只跟随同一团队的任务，切到其他团队时保留本窗', k, w.follow, 'follow') +
      (old ? '<div class="fine">跟随后将离开只读存档</div>' : '') +
      '<div class="rule"></div>' +
      opt('windowsFor', '在另一窗口打开其他任务', '当前窗口保持原样', k, false, 'pop'),
  )
}
function topics(target, k, newWin) {
  const c = resolve(k)
  if (!c) return
  const { t, f, n } = c
  menu(
    target,
    `<div class="fine">${newWin ? '另开独立窗口' : '切换任务并固定此窗口'} · ${esc(n.name)}</div>` +
      f.tasks
        .filter((x) => x.teamId === n.teamId)
        .map((x) =>
          opt(
            newWin ? 'otherWin' : 'goTopic',
            x.name,
            (n.share ? '共用' : '独立') +
              '会话 ' +
              num(current(n, x.id).num) +
              ' · ' +
              current(n, x.id).rounds +
              ' 轮',
            k + ':' + x.id,
            x === t,
            'task',
          ),
        )
        .join('') +
      (newWin
        ? ''
        : '<div class="rule"></div>' +
          opt('windowsFor', '另开一个任务窗口', '同一成员可同时查看两项任务', k, false, 'windows')),
  )
}
function archive(target, k) {
  const c = getContext(k)
  if (!c) return
  let { n, list, r } = c
  const rows = list
    .slice()
    .reverse()
    .map((rec, i) =>
      opt(
        'viewRec',
        '会话 ' + num(rec.num) + ' · ' + rec.tool + ' · ' + rec.rounds + ' 轮',
        i ? '已归档 · 只读查看' : '当前 · 可继续对话',
        n.id + ':' + rec.sid,
        rec.sid === r.sid,
        i ? 'lock' : 'msg',
      ),
    )
    .join('')
  menu(
    target,
    `<div class="fine">${esc(n.name)} · 会话历史</div>` +
      rows +
      '<div class="rule"></div>' +
      opt('handoff', '新会话接手', '保留原节点、工作资料与通信权限', n.id, false, 'swap'),
  )
}
function transfer(k, manual = false) {
  const c = getContext(k)
  if (!c) return
  const { n, f, t } = c,
    r = current(n, t.id),
    sid = r.sid
  const active = handoffFor(sid)
  if (active) return showHandoff(active)
  const pending = lastJob(r, t.id)
  if (canTakeover(pending)) return offerTakeover(pending.id)
  if (flowPaused(f)) return msg('请先继续工作流再交接')
  if (records.some((j) => j.flow === f.key && busy(j) && (j.task === t.id ||
      (n.share && taskOf(f, j.task)?.teamId === t.teamId))))
    return msg('相关任务仍在协作，请等它完成再交接')
  if (!manual && handoffs && (r.verified || sessionJobs(r).some((j) => j.provider))) return offerHandoff(c)
  const latest = lastJob(r)
  const chosen = manual && $('[name=tool]', overlay)?.value
  const value = (manual ? $('[name=note]', overlay)?.value : null) ?? handoffDraft(c)
  form(
    '新会话接手 · ' + n.name,
    `<div class="rowswitch"><div class="box"><span class="fine">会话 ${num(r.num)} · 当前</span><h3>${esc(r.tool)}　${r.rounds} 轮</h3></div>${icon('arrow', 20)}<div class="shade">${select('会话 ' + num(r.num + 1) + ' · 接手工具', 'tool', chosen || r.tool, ['Codex', 'DeepSeek'])}</div></div>
 <div class="row fine">${icon('graph', 17)} 保留节点、职责、目录权限、必读资料及原有连线</div>
 ${handoffField(value, '交接摘要 · 可修改')}
 <div class="fine remark">${n.share ? '这是跨任务共用会话，接手会影响该成员的所有任务。' : '只交接「' + esc(t.name) + '」的会话。'}新会话只带入任务目标、配置和摘要，不自动重派旧任务。</div>
 <div class="fine row">${icon('lock', 15)} 旧会话只读保留，确认后新旧会话分窗对照。</div>`,
    '确认接手并对照',
    (v) => {
      if (flowPaused(f)) return msg('请先继续工作流再交接')
      if (latest?.id !== lastJob(r)?.id) return msg('已收到新进展，请重新打开交接窗口核对')
      if (!v.note) return msg('请先填写交接摘要')
      const team = flow(f.key),
        member = team && person(n.id, team)
      if (!member || current(member, t.id).sid !== sid) {
        dismissModal()
        return msg('该成员的会话已变化，请重新核对')
      }
      const list = pages(member, t.id),
        next = { sid: uid(), num: list.length + 1, tool: v.tool, rounds: 0, note: v.note, origin: t.id }
      const win = home ? openFor(member, team, t.id)?.id : id
      const original = win && slot(win)
      const key = win || uid(),
        prior = uid(),
        screen = original?.screen ?? (hw.screens.length > 1 ? 1 : 0)
      const whole = original ? copy(original.r) : [0.05, 0.08, 0.95, 0.92]
      const oldWin = store.windows[key]
      const pair = { a: prior, b: key, screen, whole }
      list.push(next)
      createBinding(prior, member, team, t.id, r)
      createBinding(key, member, team, t.id, next)
      store.windows[key].follow = !!oldWin?.follow
      store.windows[prior].compare = pair
      store.windows[key].compare = pair
      const regions = handoffRegions(whole, hw.screens[screen])
      dismissModal()
      save()
      post('place', {
        id: key,
        slots: [
          { id: prior, screen, r: regions[0] },
          { id: key, screen, r: regions[1] },
        ],
      })
    },
  )
}
function finishPair() {
  const p = store.windows[id]?.compare
  if (!p) return
  if (store.windows[p.a]) delete store.windows[p.a].compare
  if (store.windows[p.b]) delete store.windows[p.b].compare
  save()
  post('place', { id: p.b, slots: [{ id: p.b, screen: p.screen, r: p.whole }] })
  post('close', { id: p.a })
}
function documentPaths(text = '') {
  const paths = new Map()
  for (const line of text.split(/\r?\n/)) {
    const name = line.trim().replace(/^"(.*)"$/, '$1')
    const key = name
      .replaceAll('/', '\\')
      .replace(/([^:\\])\\+$/, '$1')
      .toLowerCase()
    if (name && !paths.has(key)) paths.set(key, name)
  }
  return [...paths.values()]
}
function docSummary(text) {
  const files = documentPaths(text)
  if (!files.length) return '<span>未设置必读资料</span>'
  const label = files.length === 1 ? files[0] : files.length + ' 项必读资料'
  return `<span class="ellipsis grow" title="${esc(files.join('\n'))}">${esc(label)}</span>`
}
function updateDocuments() {
  const input = $('[name=docs]', overlay)
  const paths = documentPaths(input.value)
  const count = paths.length
  const list = $('#docs-list')
  const edit = $('[data-act=editDocs]', overlay)
  input.hidden = count > 0 && input.dataset.edit !== 'true'
  list.hidden = !input.hidden
  edit.hidden = !count
  edit.textContent = input.hidden ? '编辑路径' : '查看列表'
  if (!list.hidden) {
    list.innerHTML = paths
      .map((p, i) => {
        const path = p.replace(/[\\/]+$/, '')
        const start = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\')) + 1
        const filename = path.slice(start) || p
        return `<div class="row" title="${esc(p)}"><span class="doc-type">${icon('note', 15)}</span>
        <strong class="ellipsis">${esc(filename)}</strong><small class="ellipsis grow">${esc(path.slice(0, start))}</small>
        ${ib('removeDoc', 'close', '移除 ' + filename, i)}</div>`
      })
      .join('')
    list.dataset.request = uid()
    post('describeDocs', { paths, folder: $('[name=folder]').value.trim(), token: list.dataset.request })
  }
  $('#docs-count').textContent = count ? count + ' 条路径' : ''
  $('[data-act=clearDocs]', overlay).hidden = !count
  $('#docs-error').textContent = ''
  delete input.dataset.check
  $('[data-act=confirm]', overlay).disabled = false
}
// An already running older host still requires a fresh session for full access.
function switchGlobalAccess(member, perm, task) {
  if ((member.perm === globalAccess) === (perm === globalAccess)) return
  newAccessSessions(member, task)
}
function newAccessSessions(member, task, only = null) {
  for (const [scope, runs] of Object.entries(member.runs)) {
    const r = runs.at(-1)
    if (!r || (!r.note && !r.verified && !lastJob(r))) continue
    if (only && !only.includes(r.sid)) continue
    runs.push({ sid: uid(), num: runs.length + 1, tool: r.tool, rounds: 0, note: '',
      origin: scope === '*' ? task : scope })
  }
}
function accessPlan(member, folder, perm) {
  if (!canSwitchAccess || !member || (member.folder === folder && member.perm === perm)) return null
  const used = Object.values(member.runs).map((list) => list.at(-1))
    .filter((r) => r && (r.note || r.verified || lastJob(r)))
  const pathKey = (path) => (path || '').replaceAll('/', '\\').replace(/\\+$/, '').toLowerCase()
  const fresh = used.filter((r) => perm === '允许写入' && r.tool === 'DeepSeek' &&
    (r.verified || records.some((j) => j.sid === r.sid && j.provider)) &&
    pathKey(dshRoots[r.sid] ?? member.folder) !== pathKey(folder)).map((r) => r.sid)
  return { count: used.length, fresh, mustStart: fresh.length > 0 && fresh.length === used.length }
}
function updateAccessChoice(member) {
  if (!canSwitchAccess || !member) return
  const plan = accessPlan(member, $('[name=folder]', overlay).value.trim(), $('[name=perm]', overlay).value)
  const box = $('#access-choice', overlay)
  box.hidden = !plan?.count
  $('[data-act=confirm]', overlay).textContent = plan?.count ? '确认更改并保存' : '保存配置'
  if (!plan?.count) return
  const mode = $('[name=accessMode]', box)
  mode.options[0].textContent = plan.fresh.length ? '保留支持切换的会话' : '保留原会话与上下文'
  if (plan.mustStart) mode.value = 'fresh'
  else if (mode.disabled) mode.value = 'keep'
  mode.disabled = plan.mustStart
  $('small', box).textContent = `影响该成员的 ${plan.count} 个已用会话。` +
    (plan.fresh.length ? `其中 ${plan.fresh.length} 个 DeepSeek 会话的写入范围绑定原目录，将新建空白会话。` : '') +
    (mode.value === 'keep' ? '保留的会话会沿用历史上下文。下次调用按新配置执行，包括同事派工。' :
      '保留旧记录，新会话不带入历史。固定窗口可点「回到当前会话」。')
}
function configure(n = null) {
  const f = flow(),
    members = membersOf(f),
    lead = n ? n.lead : !members.length
  const nodeId = n?.id || uid()
  const tool = n ? current(n).tool : 'Codex'
  form(
    n ? '节点配置 · ' + n.name : '新建 AI 成员',
    `<div class="two">${field('成员名称', 'name', n?.name || '', 0, '例如 性能评委')}${select(n ? '新任务默认工具' : '运行工具', 'tool', n?.tool || tool, ['Codex', 'DeepSeek'])}</div>
 ${n ? `<div class="row fine">当前会话使用 ${tool}${btn('handoff', '换工具并交接', 'textlink', n.id)}</div>` : ''}
 ${canPickModel ? modelFields('运行设置', n) : ''}
 <div id="deepseek-fields">${field('DeepSeek 模型', 'deepseekModel', n?.deepseekModel || '', 0, '留空跟随运行设置，如 deepseek-flash')}</div>
 ${tick('observeTeam', '只读时可查看本任务全队状态和最近答复摘要（随提问发给模型）', !!n?.observeTeam)}
 <small>普通成员开启后担任只读联络员。只勾选一位工头作为传话对象，查进度不会唤醒同事。</small>
 ${canPickModel && n && tool === 'Codex' && taskOf(f).codexByMember?.[n.id]
    ? '<small>本任务有单独的模型设置。可点成员详情中的模型名修改，或改回「跟随成员」。</small>' : ''}
 <div class="two">${select('身份', 'role', lead ? '工头' : '打工仔', ['工头', '打工仔'])}${select('会话范围', 'scope', (n?.share ?? lead) ? '跨任务共用' : '每个任务独立', ['跨任务共用', '每个任务独立'])}</div>
 <div class="field job-field">
   <div class="spread"><label for="role-text">工作定位</label>${btn('expandRole', icon('fit', 14) + '展开编辑', 'textlink compact')}</div>
   <textarea id="role-text" name="job" rows="6" maxlength="24000" placeholder="职责、交付内容和停止条件">${esc(n?.job)}</textarea>
 </div>
 <div class="two">${field('工作目录', 'folder', n?.folder ?? '', 0, '留空使用独立空目录')}${select('访问权限', 'perm', n?.perm || '只读', canGrantGlobal ? ['只读', '允许写入', globalAccess] : ['只读', '允许写入'])}</div>
 <div class="row">${btn('directory', icon('folder', 14) + '选择目录', 'button compact')}<small id="access-hint"></small></div>
 <div id="global-warning" hidden>
   <strong>全局读写 · 当前 Windows 用户权限</strong>
   <div>此成员可在所有任务中跨盘读写、删除文件、执行命令和联网。同事派工也会使用此权限，操作可能不会逐次询问。</div>
   ${n?.perm === globalAccess ? '' : tick('confirmGlobal', '我信任此成员，允许全局读写', false)}
 </div>
 <small id="access-switch" hidden>切换全局读写会为此成员用过的会话新建空白会话。旧记录保留，固定窗口仍显示旧会话。</small>
 <div id="access-choice" class="box" hidden>
   <label class="field">目录或权限变更后<select name="accessMode">
    <option value="keep">保留原会话与上下文</option><option value="fresh">新建空白会话</option>
   </select></label><small></small>
 </div>
 <div class="field">
  <div class="spread doc-actions"><label for="docs">必读资料 <small id="docs-count"></small></label>
   <div class="row gap4">${btn('editDocs', '编辑路径', 'textlink compact')}${btn('clearDocs', '清空', 'ghost compact')}${btn('documents', icon('note', 14) + '选择文件', 'button compact')}${btn('documentFolders', icon('folder', 14) + '选择文件夹', 'minor compact')}</div>
  </div>
  <div id="docs-list"></div>
  <textarea rows="2" id="docs" name="docs" placeholder="可多选文件或文件夹，也可每行粘贴一条路径">${esc(n?.docs || '')}</textarea>
  <small>AI 可按需读取所选文件夹及子目录中的资料。单独选择的文件随消息发送，限 UTF-8 文本，合计 96 KB。</small>
  <div id="docs-error" class="err" role="alert"></div>
 </div>
 <div class="field">允许主动联系<div id="all" class="fine">工头可联系当前团队的所有 AI。</div>
 <div class="checks">${
   members
     .filter((x) => x !== n)
     .map((x) => tick(x.id, x.name, n ? n.to.includes(x.id) : x.lead))
     .join('') || '<small>暂无其他成员</small>'
 }</div></div>
 <small>切换会话范围会保留原来的历史，固定窗口仍显示原会话。</small>`,
    n ? '保存配置' : '创建成员',
    (v) => {
      if (!v.name || !v.job) return msg('请填写名称和工作定位')
      const granting = v.perm === globalAccess && n?.perm !== globalAccess
      if (granting && (!canGrantGlobal || !v.confirmGlobal)) {
        $('[name=confirmGlobal]', overlay)?.focus()
        return msg('请先确认允许此成员全局读写')
      }
      if (canPickModel && v.tool === 'Codex' && !validChoice(nodeDefaults(), v)) return
      const team = flow(f.key)
      const peers = membersOf(team)
      if (peers.some((x) => x.id !== n?.id && x.name === v.name)) return msg('已存在同名成员')
      const rec = {
        name: v.name,
        tool: v.tool,
        deepseekModel: v.deepseekModel?.trim() || '',
        observeTeam: !!v.observeTeam,
        ...(canPickModel ? { codexModel: v.codexModel, codexEffort: v.codexEffort } : {}),
        lead: v.role === '工头',
        share: v.scope === '跨任务共用',
        job: v.job,
        folder: v.folder,
        perm: v.perm,
        docs: v.docs,
        to: peers.filter((x) => v[x.id]).map((x) => x.id),
      }
      let accessChange
      if (n) {
        const member = person(n.id, team)
        const plan = accessPlan(member, v.folder, v.perm)
        if (plan) {
          if (records.some((j) => j.flow === team.key && busy(j) && taskOf(team, j.task)?.teamId === member.teamId) ||
              handoffs?.some((h) => h.flow === team.key && taskOf(team, h.task)?.teamId === member.teamId))
            return msg('团队还在协作或交接，请等本轮结束后再保存')
          if (plan.mustStart && v.accessMode !== 'fresh') return msg('请核对 DeepSeek 工作目录，再确认新建会话')
          accessChange = { node: member.id, mode: v.accessMode, confirmed: true }
        }
        for (const run of Object.values(member.runs).flat()) {
          if (!lastJob(run) && !run.note && !run.verified) run.tool = v.tool
        }
        if (plan) newAccessSessions(member, team.task, v.accessMode === 'fresh' ? null : plan.fresh)
        else if (!canSwitchAccess) switchGlobalAccess(member, v.perm, team.task)
        Object.assign(member, rec)
      } else {
        const next = {
          ...rec,
          id: nodeId,
          teamId: taskOf(team).teamId,
          runs: {},
          color: ['qa', 'lean', 'dev', 'check'][peers.length % 4],
        }
        team.members.push(next)
        team.selected = next.id
        peers.forEach((o) => {
          delete o.x
          delete o.y
        })
      }
      editing = false
      connect = ''
      dismissModal()
      save(granting ? nodeId : undefined, accessChange)
    },
  )
  $('.modal', overlay).classList.add('node-config')
  const permission = $('[name=perm]', overlay)
  permission.onchange = () => {
    const full = permission.value === globalAccess
    $('#global-warning', overlay).hidden = !full
    $('#access-hint', overlay).textContent = full
      ? '工作目录仅作启动位置，留空也能跨盘访问。'
      : canSwitchAccess ? '下次调用核验工作目录和权限。必读资料可单独调整。' : '使用工具自身的权限模式。更换目录或权限后需开新会话。'
    $('#access-switch', overlay).hidden = canSwitchAccess || !n || full === (n.perm === globalAccess)
    updateAccessChoice(n)
    const confirm = $('[name=confirmGlobal]', overlay)
    if (confirm) confirm.checked = false
  }
  permission.onchange()
  if (canPickModel) {
    const toolSelect = $('[name=tool]', overlay)
    toolSelect.onchange = () => {
      $('#model-fields', overlay).hidden = toolSelect.value !== 'Codex'
      $('#deepseek-fields', overlay).hidden = toolSelect.value !== 'DeepSeek'
    }
    toolSelect.onchange()
  }
  const input = $('#docs')
  input.dataset.node = nodeId
  input.dataset.picker = uid()
  input.oninput = () => {
    input.dataset.edit = 'true'
    updateDocuments()
  }
  $('[name=accessMode]', overlay).onchange = () => updateAccessChoice(n)
  $('[name=folder]').oninput = () => {
    updateAccessChoice(n)
    updateDocuments()
  }
  updateDocuments()
  const role = $('[name=role]')
  function change() {
    const all = role.value === '工头'
    $('#all').hidden = !all
    $('.checks').style.display = all ? 'none' : 'flex'
  }
  role.onchange = () => {
    $('[name=scope]').value = role.value === '工头' ? '跨任务共用' : '每个任务独立'
    change()
  }
  change()
}
function toggleRoleEditor() {
  const modal = $('.node-config', overlay)
  const expanded = modal.classList.toggle('role-large')
  const control = $('[data-act=expandRole]', modal)
  control.setAttribute('aria-expanded', String(expanded))
  control.innerHTML = expanded ? icon('check', 14) + '完成编辑' : icon('fit', 14) + '展开编辑'
  const input = $('#role-text', modal)
  input.focus({ preventScroll: true })
  input.scrollIntoView({ block: 'nearest' })
}
function confirmDeleteNode(f, n) {
  if (!home || !n || !membersOf(f).includes(n)) return
  const tasks = f.tasks.filter((t) => t.teamId === n.teamId)
  const inTeam = (item) => item.flow === f.key && tasks.some((t) => t.id === item.task)
  if (records.some((j) => busy(j) && inTeam(j)) || handoffs?.some(inTeam)) {
    dialog('暂时无法删除', '团队仍在协作或交接，请等本轮结束后再删除节点。', btn('close', '知道了'))
    return
  }
  const request = { flow: f.key, task: f.task, node: n.id, rev: revision, confirmed: true }
  const windows = matching(n, f).length
  const team = tasks.length > 1 ? `共用这个团队的 ${tasks.length} 个任务都会移除该成员。` : ''
  const panes = windows ? `将关闭该成员的 ${windows} 个独立窗口，未发送的草稿会丢失。` : ''
  const lead = n.lead && membersOf(f).length > 1 && !membersOf(f).some((m) => m !== n && m.lead)
  form('删除节点', `<p class="bodycopy">确定删除「<strong>${esc(n.name)}</strong>」及其连线吗？${team}</p>
    ${lead ? '<div class="err">删除后团队将没有工头，可在其他成员的配置中重新指定。</div>' : ''}
    <p class="bodycopy">${panes}节点配置无法恢复。</p>
    <p class="fine">历史消息仍可在「协作动态」中查看。工作目录、必读资料和已保存的团队模板会保留。</p>`,
    '确认删除', () => {
      $('[data-act=confirm]', overlay).disabled = true
      command('deleteNode', request)
    }, 'danger')
  $('[data-act=close]', $('.mfoot', overlay)).focus()
}
function confirmDelete(f) {
  const jobs = records.filter((j) => j.flow === f.key)
  if (jobs.some(busy)) {
    dialog('暂时无法删除', '这个工作流还有成员正在工作，请先停止协作或等它完成。', btn('close', '知道了'))
    return
  }
  dialog(
    '删除工作流',
    `<div class="bodycopy">确定删除「<strong>${esc(f.name)}</strong>」吗？</div>
     <div class="box">${kv('任务', f.tasks.length)}${kv('AI 成员', f.members.length)}${kv('本地对话记录', jobs.length)}</div>
     <p class="bodycopy">将关闭相关窗口，并删除这个工作流的任务、成员、布局和本地记录。删除后无法恢复。</p>
     <p class="fine">保留磁盘上的文件和工具自身保存的会话。</p>`,
    btn('close', '取消', 'ghost') + btn('confirmDelete', '确认删除', 'danger', f.key),
  )
  $('[data-act=close]', $('.mfoot', overlay)).focus()
}
function editGroup(type, create, templateId = '') {
  const group = type === 'flow',
    kind = group ? '工作流' : '任务',
    obj = create ? null : group ? flow() : taskOf()
  form(
    (create ? '新建' : '编辑') + kind,
    field(kind + '名称', 'name', obj?.name) +
      field(kind + '目标', 'goal', obj?.goal || '', 4, '说明目标、约束和希望获得的结果') +
      (create ? teamPicker(group, templateId) : ''),
    create ? '创建' : '保存',
    ({ name, goal, template: choice }) => {
      const v = { name, goal }
      const template = templateById(choice)
      if (choice && !template) return msg('模板已删除，请重新选择')
      if (!v.name || !v.goal) return msg('请填写名称和目标')
      if (!create) Object.assign(obj, v)
      else if (group) {
        const key = uid()
        store.flows.push({
          key,
          ...v,
          task: 'initial',
          members: instantiateTeam(template),
          tasks: [{ id: 'initial', name: '初始讨论', no: 'T-001', goal: v.goal }],
        })
        store.work = key
      } else addTask(flow(), v, template)
      editing = false
      connect = ''
      dismissModal()
      save()
    },
  )
  if (create) initTeamPicker(group)
}
function edge(a, b) {
  if (!a || !b || a.id === b.id) return
  form(
    '通信权限',
    `<div class="stack">${tick('a', a.name + ' 可主动联系 ' + b.name, allows(a, b), a.lead)}${tick('b', b.name + ' 可主动联系 ' + a.name, allows(b, a), b.lead)}</div>
 <div class="fine">工头默认可以联系全部成员。收到消息的成员可以回复原请求，连线不触发任务执行。</div>`,
    '保存权限',
    (v) => {
      for (const [p, o, on] of [
        [a, b, v.a],
        [b, a, v.b],
      ]) {
        const from = person(p.id)
        if (!from.lead) from.to = [...from.to.filter((x) => x !== o.id), ...(on ? [o.id] : [])]
      }
      connect = ''
      dismissModal()
      save()
    },
  )
}
function compactInfo(n) {
  dialog('成员详情 · ' + n.name, inspector(n).replace('class="info"', 'class="stack"'))
}
function doSend() {
  const c = resolve(id),
    text = $('#say')?.value.trim()
  if (!text || c.old) return
  if (busy(lastJob(c.r))) return msg('此会话正忙')
  command('send', {
    flow: c.f.key,
    node: c.n.id,
    task: c.t.id,
    sid: c.r.sid,
    text,
    rev: revision,
    auto: !flowPaused(c.f) && !!$('#auto')?.checked,
    chatOnly: flowPaused(c.f),
    draft: draftKey(c),
  })
}
function retryMessage(c, key, edit) {
  if (!c || c.old) return msg('旧会话只读')
  if (flowPaused(c.f)) return msg('请先继续工作流再重试')
  if (busy(lastJob(c.r))) return msg('请等当前回复完成再重试')
  const turn = conversation(c.r, c.t.id).turns.find((x) => x.request.id === key)
  if (!turn) return msg('会话已变更，请重新选择消息')
  const { request, reply } = turn
  const warning = retryWarning(request, reply)
  const auto = request.auto ?? $('#auto').checked
  const resend = (text) => {
    if (edit && !text?.trim()) return msg('请输入要重发的内容')
    if (busy(lastJob(c.r))) return msg('该会话正在工作，请稍后再试')
    command('retry', {
      flow: c.f.key,
      task: c.t.id,
      node: c.n.id,
      sid: c.r.sid,
      rev: revision,
      retryOf: key,
      auto,
      ...(edit ? { text } : {}),
    })
  }
  if (!edit && !warning) return resend()
  const target = request.targets?.length
    ? '重新转给 ' + request.targets.map((k) => person(k, c.f)?.name || '原成员').join('、')
    : '发给 ' + c.n.name + (auto ? ' · 允许协作' : ' · 仅此 AI 回复')
  form(
    edit ? '编辑重发' : '核对后重试',
    `<div class="fine">${esc(target)}</div>${warning ? '<div class="err">' + esc(warning) + '</div>' : ''}
    ${edit ? field('消息', 'text', request.text, 8) : '<div class="remark">' + esc(request.text) + '</div>'}`,
    edit ? '发送修改后的消息' : '确认重试',
    (v) => resend(v.text),
  )
  $('.modal', overlay).dataset.retry = key
  if (edit) $('textarea', overlay).focus()
}
function forwardToPeers(c, job) {
  if (flowPaused(c.f)) return msg('请先继续工作流再转发')
  if (c.old || busy(lastJob(c.r))) return msg('请先结束当前协作')
  const peers = c.f.members.filter((m) => allows(c.n, m))
  form(
    '转给同事',
    `<div class="checks">${peers.map((x) => tick(x.id, x.name, false)).join('')}</div>
 ${field('交给他们的内容', 'text', '请独立评审以下内容，说明建议和理由。\n\n' + job.answer.slice(0, 22000), 8)}
 <small>仅发送上面的内容和各自的工作资料。全部完成后，由${esc(c.n.name)}在本会话汇总，本次不再转派。</small>`,
    '发送并汇总',
    (v) => {
      const targets = peers.filter((x) => v[x.id]).map((x) => x.id)
      if (!targets.length || targets.length > 6 || !v.text) return msg('请填写内容并选择 1 至 6 位同事')
      command('send', {
        flow: c.f.key,
        node: c.n.id,
        task: c.t.id,
        sid: c.r.sid,
        rev: revision,
        auto: false,
        targets,
        text: v.text,
      })
      dismissModal()
    },
  )
}
function showRecord(k) {
  const j = records.find((j) => j.id === k)
  if (!j) return
  let model = j.targets ? '手动转发' : '未记录'
  if (j.requestedModel || j.requestedEffort)
    model = '指定 ' + modelName({ model: j.requestedModel || '默认模型', effort: j.requestedEffort })
  if (j.model) model = modelName(j)
  const request = !home && !showTeam ? records.find((job) => job.chain === j.chain && job.sid === j.sid) : j
  const history = (j.retryLog || []).map((item, i) =>
    `<div class="remark">第 ${i + 1} 次 · ${stamp(item)} · ${esc(item.reason)}<br>${esc(item.error)}</div>`).join('')
  const f = flow(j.flow),
    n = person(j.node, f),
    t = taskOf(f, j.task)
  dialog(
    recordName(j) + ' · ' + jobState(j)[0],
    `${recoveryPanel(j, true)}<div class="box">${kv('任务', t.name)}${kv('消息来自', request.source)}${kv('工具', j.tool)}${kv('本轮模型', model)}${kv('会话', j.provider || '尚未建立')}${j.forkedFrom ? kv('分支来源', j.forkedFrom) : ''}${kv('轮次 / 消息', j.turn || '等待中')}${kv('协作编号', j.chain)}</div>
     ${savedProgress(j)}
     ${history ? `<details ${recovering(j) ? 'open' : ''}><summary>失败记录 · ${j.retryLog.length} 次</summary>${history}</details>` : ''}
     <strong>请求</strong><div class="remark">${esc(readable(request))}</div><strong>原始回复</strong><div class="remark">${esc(j.answer || '暂无')}</div><div class="err">${esc(j.error)}</div>`,
    (busy(j) ? btn('stop', '停止本次协作', 'button stop', j.chain) : '') +
      (n ? btn('openRecord', '打开对应会话', 'primary', j.id) : btn('close', '关闭', 'button')),
  )
  $('.modal', overlay).dataset.record = j.id
}
function context() {
  const { n, t, f } = resolve(id)
  dialog(
    '工作资料 · ' + n.name,
    `<div class="box">${kv('任务', t.name)}${kv('会话范围', n.share ? '跨任务共用' : '每个任务独立')}${kv('目录', n.folder + ' · ' + n.perm)}</div>
 <div><strong>工作定位</strong><p class="bodycopy">${esc(n.job)}</p></div><div><strong>必读资料</strong><p class="bodycopy">${esc(n.docs || '未设置')}</p></div>
 <div><strong>允许主动联系</strong><p class="bodycopy">${esc(
   f.members
     .filter((o) => allows(n, o))
     .map((x) => x.name)
     .join('、') || '仅可回复原请求',
 )}</p></div>`,
    btn('close', '关闭', 'button') + btn('back', '打开主画布', 'primary'),
  )
}
function moveMenu(target) {
  const here = slot(id)
  menu(
    target,
    '<div class="fine">移动当前窗口</div>' +
      hw.screens
        .map((m) =>
          opt('shift', screenName(m.index), m.w + ' × ' + m.h, m.index, m.index === here?.screen, 'screen'),
        )
        .join('') +
      '<div class="rule"></div>' +
      opt('leftHalf', '贴靠当前屏幕左半边', '', '', false, 'tiles') +
      opt('rightHalf', '贴靠当前屏幕右半边', '', '', false, 'tiles'),
  )
}
function action(el) {
  const a = el.dataset.act,
    k = el.dataset.k || '',
    f = flow(),
    n = f && person(k),
    ctx = home ? null : resolve(id)
  const [l, m] = k.split(':')
  if (handoffs?.length && ['tile', 'layout', 'applyLayout', 'restore', 'saveLive', 'savePlan'].includes(a))
    return msg('正在对话交接，完成后可调整布局')
  switch (a) {
    case 'wecom':
      wecomDialog()
      break
    case 'wecomAction':
      wecomAction(k)
      break
    case 'expandRole':
      toggleRoleEditor()
      break
    case 'templates':
      templateLibrary()
      break
    case 'exportWorkflow':
    case 'exportTeam':
    case 'exportTemplate':
    case 'importWorkflow':
      portableDialog(a, k)
      break
    case 'saveTemplate':
      saveTeamTemplate()
      break
    case 'useTemplate':
      editGroup('task', true, k)
      break
    case 'deleteTemplate':
      confirmTemplateDelete(k)
      break
    case 'removeTemplate':
      store.teamTemplates = store.teamTemplates.filter((t) => t.id !== k)
      persist()
      templateLibrary()
      break
    case 'handled':
      command('handled', { jobId: k })
      break
    case 'starter':
      starter()
      break
    case 'directory':
      post('folder')
      break
    case 'documentFolders':
    case 'documents': {
      const input = $('#docs')
      post(a, {
        paths: documentPaths(input.value),
        folder: $('[name=folder]').value.trim(),
        token: input.dataset.picker,
      })
      break
    }
    case 'removeDoc': {
      const input = $('#docs')
      const paths = documentPaths(input.value)
      paths.splice(Number(k), 1)
      input.value = paths.join('\n')
      updateDocuments()
      break
    }
    case 'editDocs': {
      const input = $('#docs')
      input.dataset.edit = String(input.hidden)
      updateDocuments()
      if (!input.hidden) input.focus()
      break
    }
    case 'clearDocs':
      $('#docs').value = ''
      updateDocuments()
      break
    case 'hotUpdate':
      hotAction(k)
      break
    case 'runtime':
      runtimes()
      break
    case 'chooseModel':
      chooseModel(k)
      break
    case 'checkRuntime':
      if (runtimeHealth?.pending) return
      if (['codex', 'dsh'].some((name) => $(`[name=${name}]`, overlay).value.trim() !== (store.settings[name] || '')))
        return msg('程序路径有改动，请先保存，保存后会自动检查')
      command('checkRuntime')
      break
    case 'refreshAccount':
      command('refreshAccount')
      break
    case 'record':
      showRecord(k)
      break
    case 'takeover':
      offerTakeover(k)
      break
    case 'retryNow':
    case 'cancelRetry':
      controlRetry(a, k)
      break
    case 'retry':
    case 'editRetry':
      retryMessage(ctx, k, a === 'editRetry')
      break
    case 'toggleTeam':
      toggleTeam()
      break
    case 'linkAddress':
      dialog(
        '链接地址',
        `<div class="field"><textarea readonly rows="4" aria-label="链接地址">${esc(k)}</textarea></div><small>按 Ctrl+C 复制地址。</small>`,
        btn('close', '关闭'),
      )
      $('textarea', overlay).select()
      break
    case 'forward':
      forwardToPeers(
        ctx,
        records.find((j) => j.id === k),
      )
      break
    case 'openRecord': {
      const j = records.find((j) => j.id === k),
        group = flow(j.flow),
        member = person(j.node, group)
      if (!member) return msg('节点已删除，可查看历史消息')
      const run = Object.values(member.runs)
        .flat()
        .find((r) => r.sid === j.sid)
      let win = matching(member, group).find((s) => {
        const c = resolve(s.id)
        return c.t.id === j.task && c.r.sid === j.sid
      })?.id
      if (!win) {
        win = uid()
        createBinding(win, member, group, j.task, run)
        persist()
      }
      dismissModal()
      post('focus', { id: win })
      break
    }
    case 'stop':
      dismissModal()
      command('stop', { chain: k })
      break
    case 'close':
      connect = ''
      dismissModal()
      render()
      break
    case 'confirm': {
      if (!sheet) return
      const values = readInputs()
      const input = $('#docs')
      if (!input || !values.docs) {
        sheet(values)
        break
      }
      input.dataset.check = uid()
      el.disabled = true
      command('checkDocs', {
        docs: documentPaths(values.docs).join('\n'),
        folder: values.folder,
        node: input.dataset.node,
        token: input.dataset.check,
      })
      break
    }
    case 'pauseFlow':
    case 'resumeFlow':
      if (home && k === f.key) command(a, { flow: k })
      break
    case 'stopFlow':
      if (home && k === f.key) confirmStopFlow(f)
      break
    case 'confirmStopFlow':
      dismissModal()
      if (home && k === f.key) command('stopFlow', { flow: k })
      break
    case 'flows':
      menu(
        el,
        '<div class="fine">工作流</div>' +
          store.flows
            .map((x) =>
              opt(
                'work',
                x.name,
                (flowPaused(x) ? '已暂停 · ' : '') + x.tasks.length + ' 项任务 · ' + x.members.length + ' 位成员',
                x.key,
                f === x,
                'layers',
              ),
            )
            .join('') +
          '<div class="rule"></div>' +
          opt('editflow', '编辑工作流目标', '', '', false, 'pen') +
          opt('newflow', '新建工作流', '', '', false, 'plus') +
          opt('exportWorkflow', '导出当前工作流…', '', '', false, 'download') +
          opt('importWorkflow', '导入工作流或模板…', '', '', false, 'upload') +
          '<div class="rule"></div>' +
          btn('deleteFlow', icon('trash', 16) + '删除当前工作流…', 'opt remove-flow'),
      )
      break
    case 'deleteNode':
      if (!canDeleteNode) return msg('当前版本暂不支持删除节点，等工作结束后重启应用即可使用')
      confirmDeleteNode(f, n)
      break
    case 'deleteFlow':
      confirmDelete(f)
      break
    case 'confirmDelete':
      el.disabled = true
      command('deleteFlow', { flow: k, rev: revision })
      break
    case 'work':
      store.work = k
      editing = false
      connect = ''
      dismissModal()
      save()
      break
    case 'newtask':
    case 'edittask':
    case 'newflow':
    case 'editflow':
      editGroup(a.endsWith('task') ? 'task' : 'flow', a.startsWith('new'))
      break
    case 'task':
      chooseTask(k)
      break
    case 'select':
      if (editing) {
        if (connect && k !== connect) {
          edge(person(connect), n)
          return
        }
        connect = k === connect ? '' : k
        render()
      } else {
        f.selected = k
        save()
        if (innerWidth <= 1040) compactInfo(n)
      }
      break
    case 'config':
      configure(n)
      break
    case 'newmember':
      configure()
      break
    case 'edge':
      edge(person(l), person(m))
      break
    case 'wire':
      editing = !editing
      connect = ''
      render()
      break
    case 'in':
    case 'out':
      zoom = clamp(zoom + (a === 'in' ? 0.1 : -0.1), 0.7, 1.2)
      render()
      break
    case 'fit':
      zoom = 1
      membersOf(f).forEach((o) => {
        delete o.x
        delete o.y
      })
      save()
      break
    case 'logs':
      dialog('协作动态', logs().join('') || '暂无记录')
      break
    case 'show':
    case 'launch': {
      const g = home ? f : ctx.f,
        q = person(k, g),
        tid = home ? f.task : ctx.t.id
      if (home && a === 'show' && matching(q).length > 1) {
        menu(
          el,
          '<div class="fine">独立窗口 · ' +
            esc(q.name) +
            '</div>' +
            matching(q)
              .map((x) => {
                const r = resolve(x.id)
                return opt(
                  'focus',
                  r.t.name,
                  '屏 ' + (x.screen + 1) + ' · 会话 ' + num(r.r.num) + (r.old ? ' · 只读' : ''),
                  x.id,
                  false,
                  'windows',
                )
              })
              .join('') +
            opt('launch', '打开当前任务', '', '' + q.id, false, 'pop'),
        )
        return
      }
      dismissModal()
      launch(q, g, tid, false, home && a === 'show')
      break
    }
    case 'focus':
      dismissModal()
      post('focus', { id: k })
      break
    case 'tile':
      if (!membersOf(f).length) {
        msg('请先创建 AI 成员')
        return
      }
      applyLayout(prepare('dual'))
      break
    case 'layout':
      layoutDialog(
        hw.slots.length === 1 && membersOf(f).length
          ? prepare(hw.screens.length > 1 ? 'dual' : 'one')
          : snapshot(),
      )
      break
    case 'preset':
      layoutDialog(k === 'live' ? snapshot() : prepare(k))
      break
    case 'exchange': {
      const one = layout.rows.find((x) => x.id === layout.mark),
        two = layout.rows.find((x) => x.id === k)
      if (!one) layout.mark = k
      else {
        ;[one.id, two.id] = [two.id, one.id]
        delete layout.mark
      }
      layoutDialog(layout)
      break
    }
    case 'applyLayout':
      applyLayout(layout)
      break
    case 'restore':
      applyLayout(store.last)
      break
    case 'savePlan':
    case 'saveLive':
      saveLayout(a === 'saveLive')
      break
    case 'load':
      layoutDialog({ ...copy(store.presets.find((x) => x.key === k)), kind: k })
      break
    case 'removePreset':
      store.presets = store.presets.filter((x) => x.key !== k)
      persist()
      layoutDialog()
      break
    case 'context':
      context()
      break
    case 'back':
      dismissModal()
      post('focus', { id: 'main' })
      break
    case 'move':
      moveMenu(el)
      break
    case 'shift':
    case 'leftHalf':
    case 'rightHalf': {
      const p = copy(slot(id))
      if (a === 'shift') p.screen = Number(k)
      else p.r = a === 'leftHalf' ? [0, 0, 0.5, 1] : [0.5, 0, 1, 1]
      dismissModal()
      post('place', { id, slots: [p] })
      break
    }
    case 'pin':
      bindMenu(el, k)
      break
    case 'fixed':
    case 'follow': {
      const { n, f, r, t } = resolve(k)
      switchWindow(k, f, n, t, r, a === 'follow')
      msg(a === 'follow' ? '已跟随同一团队的画布任务' : '已固定「' + t.name + '」')
      break
    }
    case 'topics':
      topics(el, id, false)
      break
    case 'windowsFor':
      topics(el, k, true)
      break
    case 'goTopic':
    case 'otherWin': {
      const { n, f } = resolve(l),
        t = taskOf(f, m)
      if (!t || t.teamId !== n.teamId) return
      if (a === 'goTopic') switchWindow(l, f, n, t, current(n, m))
      else {
        dismissModal()
        launch(n, f, m)
      }
      break
    }
    case 'sync':
      if (taskOf(ctx.f).teamId !== ctx.n.teamId) return
      switchWindow(id, ctx.f, ctx.n, taskOf(ctx.f), current(ctx.n, ctx.f.task))
      break
    case 'history':
      archive(el, k)
      break
    case 'viewRec': {
      const c = getContext(l),
        r = c.list.find((x) => x.sid === m)
      if (!r) {
        dismissModal()
        return
      }
      if (home) {
        const p = matching(c.n).find((x) => resolve(x.id).r.sid === r.sid && resolve(x.id).t === c.t)
        const who = p?.id || uid()
        if (!p) {
          createBinding(who, c.n, c.f, c.t.id, r)
          persist()
        }
        dismissModal()
        post('focus', { id: who })
      } else switchWindow(id, c.f, c.n, c.t, r)
      break
    }
    case 'handoff':
      transfer(k)
      break
    case 'manualHandoff':
      transfer(k, true)
      break
    case 'cancelHandoff':
      command('cancelHandoff', { id: k })
      break
    case 'latest':
      switchWindow(id, ctx.f, ctx.n, ctx.t, current(ctx.n, ctx.t.id))
      break
    case 'openLatest':
      launch(ctx.n, ctx.f, ctx.t.id)
      break
    case 'finishCompare':
      finishPair()
      break
    case 'send':
      doSend()
      break
  }
}
document.addEventListener('click', (e) => {
  if (ignoreClick && e.detail) {
    ignoreClick = false
    return
  }
  if (e.target === overlay) {
    if ($('.role-large', overlay)) return toggleRoleEditor()
    dismissModal()
    connect = ''
    render()
    return
  }
  const el = e.target.closest('[data-act]')
  if (!el) return
  action(el)
})
document.addEventListener('change', (e) => {
  if (e.target.name === 'codexModel') refreshModelFields(true)
  if (e.target.id === 'auto') autoTalk[draftKey(resolve(id))] = e.target.checked
})
document.addEventListener('input', (e) => {
  if (e.target.id === 'say') userText[draftKey(resolve(id))] = e.target.value
})
document.addEventListener('keydown', (e) => {
  if (
    !home &&
    !handoffWindow(id) &&
    e.ctrlKey &&
    e.key.toLowerCase() === 'f' &&
    !e.isComposing &&
    (view === 'none' || $('#turn-query'))
  ) {
    e.preventDefault()
    turnNav.search()
    return
  }
  if (e.isComposing) return
  if (e.key === 'Escape') {
    if ($('.role-large', overlay)) return toggleRoleEditor()
    dismissModal()
    editing = false
    connect = ''
    render()
  }
  if (e.key === 'Enter' && !e.isComposing && !e.shiftKey && e.target.id === 'say') {
    e.preventDefault()
    doSend()
  }
})
root.addEventListener('contextmenu', (e) => {
  const block = e.target.closest('.block[data-node]')
  if (!home || !block || view !== 'none' || drag?.active) return
  const n = person(block.dataset.node)
  if (!n || !membersOf().includes(n)) return
  e.preventDefault()
  menu(block,
    `<div class="fine ellipsis">${esc(n.name)}</div>` +
      opt('launch', '打开独立窗口', '', n.id, false, 'pop') +
      opt('config', '配置节点', '', n.id, false, 'settings') +
      '<div class="rule"></div>' +
      btn('deleteNode', icon('trash', 16) + '删除节点…', 'opt remove-flow', n.id),
    { left: e.clientX, bottom: e.clientY })
})
root.addEventListener('pointerdown', (e) => {
  ignoreClick = false
  const el = e.target.closest('.block')
  if (!el || e.button !== 0 || e.target.closest('.ico')) return
  const p = $('.board').getBoundingClientRect(),
    x = e.clientX - p.x,
    y = e.clientY - p.y
  drag = {
    el,
    n: person(el.dataset.node),
    wire: editing,
    pid: e.pointerId,
    p,
    x,
    y,
    px: el.offsetLeft + el.offsetWidth / 2,
    py: el.offsetTop + el.offsetHeight / 2,
    start: x + ' ' + y,
    end: x + ' ' + y,
  }
})
root.addEventListener('pointermove', (e) => {
  const d = drag
  if (!d || e.pointerId !== d.pid || !d.el.isConnected) return
  const x = e.clientX - d.p.x,
    y = e.clientY - d.p.y,
    dx = x - d.x,
    dy = y - d.y
  if (!d.active && Math.hypot(dx, dy) < 5) return
  if (!d.active) {
    d.active = true
    d.el.setPointerCapture(e.pointerId)
    d.el.classList.add('drag')
  }
  if (d.wire) d.end = x + ' ' + y
  else {
    d.n.x = clamp((d.px + dx) / d.p.width, 0, 1)
    d.n.y = clamp((d.py + dy) / d.p.height, 0, 1)
  }
  draw()
})
function drop(e) {
  const d = drag
  drag = null
  if (!d?.active) return
  d.el.classList.remove('drag')
  ignoreClick = true
  setTimeout(() => (ignoreClick = false), 120)
  if (d.wire) {
    draw()
    const el = document.elementFromPoint(e.clientX, e.clientY)?.closest('.block')
    if (el && e.type === 'pointerup') edge(d.n, person(el.dataset.node))
  } else persist()
}
root.addEventListener('pointerup', drop)
root.addEventListener('pointercancel', drop)
let lastTap = { ts: 0, key: '' }
root.addEventListener('click', (e) => {
  const card = e.target.closest('.block')
  if (card && !e.target.closest('.ico') && !editing && !ignoreClick) {
    const before = lastTap
    lastTap = { ts: Date.now(), key: card.dataset.node }
    if (before.key === lastTap.key && lastTap.ts - before.ts < 410) {
      launch(person(lastTap.key), flow(), flow().task)
      e.stopPropagation()
      lastTap.ts = 0
    }
  }
})
window.addEventListener('resize', () => {
  draw()
  if (view === 'menu') dismissModal()
})
let composing = false
document.addEventListener('compositionstart', () => {
  composing = true
})
document.addEventListener('compositionend', () => {
  composing = false
})
function sync(event) {
  const packet = event.data
  if (packet.target && packet.target !== id) return
  if (!packet.kind) {
    const changed = JSON.stringify(hw) !== JSON.stringify(packet)
    hw = packet
    if (!home && store && resolve(id)?.w.compare) {
      const w = resolve(id).w
      if (!slot(w.compare.a) || !slot(w.compare.b)) {
        delete w.compare
        persist()
      }
    }
    if (changed && !drag && !composing) render()
    return
  }
  switch (packet.kind) {
    case 'workflowFile':
      if (home) receiveWorkflowFile(packet)
      return
    case 'bookmark': {
      const job = records.find((j) => j.id === packet.jobId)
      if (job) job.bookmarked = packet.value
      if (!home) turnNav.refreshBookmarks(packet.jobId)
      return
    }
    case 'hotUpdate':
      if (home && packet.flow === flow()?.key) updateView(packet)
      if (packet.applied) msg(packet.applied === 'undo' ? '已回退到上一版本' : '热更新完成，下次请求生效')
      return
    case 'runtimeCheck':
      runtimeHealth = packet
      showRuntimeHealth()
      return
    case 'handoff':
      handoffEvent(packet.handoff)
      break
    case 'handoffEnd':
      finishHandoff(packet)
      break
    case 'account':
      account = packet.account
      showAccount()
      return
    case 'wecom':
      updateWecom(packet.wecom)
      return
    case 'hello':
      restorable = packet.restorable || {}
      canUpdate = !!packet.hotUpdate
      canGrantGlobal = !!packet.globalAccess
      canSwitchAccess = !!packet.accessSwitch
      canDeleteNode = !!packet.deleteNode
      dshRoots = packet.dshRoots || {}
      canPickModel = !!packet.modelPicker
      if (home) updateWecom(packet.wecom)
      flowModes = packet.flowModes || null
      handoffs = packet.handoffs || null
      canBookmark = !!packet.bookmarks
      // A window opened before the desktop service restarts still uses the old limit.
      turnBudget = packet.turnBudget ?? 12
      account = packet.account || { error: '重启应用后可查看额度' }
      defaults = packet.defaults
      records = packet.jobs
      store = packet.board
      revision = packet.rev
      if (!store && home) {
        store = newBoard()
        persist()
      }
      if (home && packet.runtimeCheck) {
        runtimeHealth = { pending: true, label: '当前环境' }
        command('checkRuntime')
      }
      if (home && packet.account) {
        clearInterval(refreshTimer)
        command('refreshAccount')
        refreshTimer = setInterval(() => command('refreshAccount'), 5 * 60 * 1000)
      }
      break
    case 'forgetRecovery':
      delete restorable[packet.jobId]
      break
    case 'flowState':
      if (!flowModes || !store) return
      flowModes[packet.flow] = packet.mode
      if (!home && resolve(id)?.f.key !== packet.flow) return
      if ($('.modal', overlay)?.dataset.record) showRecord($('.modal', overlay).dataset.record)
      if (home && packet.flow === store.work && packet.mode === 'stopped') msg('工作流已停止，可重新发送消息')
      break
    case 'nodeDeleted':
      store = packet.board
      revision = packet.rev
      dshRoots = packet.dshRoots || {}
      if (!home && packet.closed.includes(id)) {
        root.inert = true
        return
      }
      if (home) {
        dismissModal()
        editing = false
        connect = ''
        layout = drag = null
        for (const wid of packet.closed) post('close', { id: wid })
        msg('节点已删除')
      }
      break
    case 'flowDeleted':
      if (flowModes) delete flowModes[packet.flow]
      records = records.filter((j) => j.flow !== packet.flow)
      store = packet.board
      revision = packet.rev
      if (!home && packet.closed.includes(id)) {
        root.inert = true
        return
      }
      if (home) {
        dismissModal()
        editing = false
        connect = ''
        layout = drag = null
        for (const wid of packet.closed) if (slot(wid)) post('close', { id: wid })
        msg('工作流已删除')
      }
      break
    case 'board':
      if (home) confirmPortableSave(packet)
      if (packet.dshRoots && packet.rev >= revision) dshRoots = packet.dshRoots
      if (packet.rev <= revision && store) return
      if (packet.takeover) delete restorable[packet.takeover]
      if (packet.codexRepaired && store && packet.rev === revision + 1) {
        // A background repair must not dismiss a dialog or overwrite a draft.
        const input = $('[name=codex]', overlay)
        if (input && input.value === (store.settings.codex || '')) input.value = packet.board.settings.codex
        store.settings.codex = packet.board.settings.codex
        revision = packet.rev
        if (home && runtimeHealth && !runtimeHealth.pending && !runtimeHealth.ok) command('checkRuntime')
        return
      }
      if (packet.takeover) {
        if (view.startsWith('新会话接手') || $('.modal', overlay)?.dataset.record === packet.takeover) dismissModal()
        if (home) msg(records.find(j => j.id === packet.takeover)?.deskFault?.request
          ? '新会话已接手，仅只读盘点，未恢复派工' : '新会话已接手，原协作继续等待回传')
      } else if (view !== 'none') {
        dismissModal()
        msg('另一窗口已修改配置，本窗已同步')
      }
      store = packet.board
      revision = packet.rev
      drag = null
      if (home && packet.takeover) {
        const old = records.find((j) => j.id === packet.takeover)
        const f = old && flow(old.flow), n = f && person(old.node, f)
        if (n && matching(n, f).some((s) => resolve(s.id)?.r.sid === old.sid) && !openFor(n, f, old.task))
          launch(n, f, old.task)
      }
      break
    case 'reset':
      pendingImport = null
      store = packet.board
      revision = packet.rev
      dismissModal()
      msg(packet.message)
      break
    case 'folder':
      if ($('[name=folder]')) {
        $('[name=folder]').value = packet.path
        $('[name=folder]').oninput()
      }
      return
    case 'docTypes': {
      const list = $('#docs-list')
      if (!list || list.dataset.request !== packet.token) return
      for (const row of $$('.row', list)) {
        if (!packet.folders.includes(row.title)) continue
        row.classList.add('doc-folder')
        $('.doc-type', row).innerHTML = icon('folder', 15)
        $('.doc-type', row).title = '只读参考文件夹'
      }
      return
    }
    case 'documents': {
      const input = $('#docs')
      if (!input || packet.token !== input.dataset.picker) return
      const old = documentPaths(input.value)
      input.value = documentPaths([...old, ...packet.paths].join('\n')).join('\n')
      input.dataset.edit = 'false'
      updateDocuments()
      $('#docs-list').scrollTop = $('#docs-list').scrollHeight
      return
    }
    case 'docsChecked': {
      const input = $('#docs')
      if (!input || input.dataset.check !== packet.token || !sheet) return
      delete input.dataset.check
      $('[data-act=confirm]', overlay).disabled = false
      if (packet.error) {
        $('#docs-error').textContent = packet.error
        $('#docs-error').scrollIntoView({ block: 'nearest' })
      } else {
        sheet({ ...readInputs(), docs: documentPaths(input.value).join('\n') })
      }
      return
    }
    case 'job': {
      const i = records.findIndex((j) => j.id === packet.job.id)
      const recoveryChanged = recovering(packet.job) || recovering(records[i]) || !!packet.job.replacedBy
      const fault = packet.job.deskFault || records[i]?.deskFault
      if (home && fault && store && packet.job.status === 'blocked' && records[i]?.status !== 'blocked') {
        const f = flow(packet.job.flow), t = f && taskOf(f, packet.job.task)
        const desk = t && taskDesk(f, t)
        if (desk && desk.id === fault.desk)
          msg(desk.name + ' · ' + f.name + ' · ' + t.no + ' · ' + fault.cause)
      }
      if (i < 0) records.push(packet.job)
      else records[i] = packet.job
      if (recoveryChanged && $('.modal', overlay)?.dataset.record === packet.job.id) showRecord(packet.job.id)
      if (!home && store && resolve(id)?.r.sid !== packet.job.sid &&
          !(fault && resolve(id)?.n.id === fault.desk && resolve(id)?.t.id === packet.job.task) &&
          !(recoveryChanged && lastJob(resolve(id)?.r || {})?.chain === packet.job.chain)) {
        countRounds()
        return
      }
      break
    }
    case 'retried':
      if ($('.modal', overlay)?.dataset.retry === packet.retryOf) dismissModal()
      $('.chatlog')?.scrollTo(0, $('.chatlog').scrollHeight)
      break
    case 'sent':
      if (userText[packet.draft]?.trim() === packet.text) userText[packet.draft] = ''
      break
    case 'error':
      msg(packet.message)
      return
  }
  if (home) post('activity', { busy: records.some(busy) || !!handoffs?.length })
  if (store && !drag && !composing) {
    countRounds()
    render()
  }
}
if (bridge) {
  bridge.addEventListener('message', sync)
  post('ready')
  command('hello')
}
