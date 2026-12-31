'use strict'

// Only the main window arranges panes. These provisional IDs are not saved in layouts.
let handoffs = null
const handoffRects = new Map()
const handoffFor = (sid) => handoffs?.find((h) => h.sid === sid)
const handoffWindow = (wid) => handoffs?.find((h) => h.left === wid || h.right === wid)

const progressLabels = { progress: '阶段说明', files: '工具报告的文件变更', partial: '中断片段' }
const needsScopeReview = (job) => job && (job.retryReason?.includes('内容安全') ||
  job.retryLog?.some((item) => item.reason?.includes('内容安全')))

function deskNotices(f, t, viewer) {
  const desk = taskDesk(f, t)
  if (!desk || (viewer && viewer.id !== desk.id)) return ''
  const rows = []
  for (const n of membersOf(f, t)) {
    const j = lastJob(current(n, t.id), t.id)
    if (!j || j.flow !== f.key || j.node !== n.id || j.deskFault?.desk !== desk.id ||
        !['retrying', 'blocked', 'failed'].includes(j.status)) continue
    const request = j.deskFault.request && canTakeover(j)
    rows.push(`<div class="row"><div class="grow"><b>${esc(desk.name)} · ${esc(n.name)}</b>
      <div>${esc(j.deskFault.cause)}。${request ? '已停止重发，等你批准只读盘点。' : esc(jobState(j)[0])}</div></div>
      ${request ? btn('takeover', '审核交接', 'primary compact', j.id) : btn('record','核对记录','button compact',j.id)}</div>`)
  }
  return rows.length ? `<aside class="desk-alert" role="alert">${rows.join('')}</aside>` : ''
}

function offerDeskReview(job, f, t, n, rev) {
  const desk = taskDesk(f, t), fault = job.deskFault
  if (!desk || fault.desk !== desk.id) return msg('联络员已变化，请重新核对')
  form('新会话接手 · ' + n.name,
    `<div class="box"><strong>${esc(desk.name)} 的交接申请 · ${esc(t.no)}</strong>
      <p>${esc(n.name)}未通过模型内容安全检查。原请求没有重发。</p>
      <div>已保存 ${fault.count} 条进度，其中 ${fault.files} 条为文件变更记录。记录不代表完成。</div></div>
    <p>使用原工具和模型新开会话，仅只读核对已有成果、验证记录和未决项。不会带入原请求、历史对话或必读资料，也不会恢复派工。</p>
    <small>${n.share ? '此成员跨任务共用会话，切换会影响其他任务。' : ''}旧会话保留。盘点后等待你另行明确工作范围。</small>
    ${tick('confirmed','我已核对范围，仅批准新会话只读盘点',false)}`, '确认接手', (v) => {
      if (!v.confirmed) return msg('请先核对盘点范围')
      const j = records.find(x => x.id === job.id)
      if (revision !== rev || !canTakeover(j) || j.status !== 'blocked' || j.sid !== job.sid ||
          j.attempt !== job.attempt || j.deskFault?.desk !== desk.id || !j.deskFault.request)
        return msg('申请已变化，请重新核对')
      command('deskTakeover', { jobId: j.id, rev, sid: j.sid, status: j.status,
        attempt: j.attempt, desk: desk.id, confirmed: true })
    })
}

function savedProgress(job) {
  const points = job.checkpoints
  if (!points?.length) return ''
  return `<details class="saved-progress"><summary>已自动保存 ${points.length} 条进度 · 最近 ${stamp(points.at(-1))}</summary>
    <small>仅供核对，阶段说明和中断片段不代表已完成。</small>
    ${points.map((p) => `<div class="remark"><small>${stamp(p)} · 第 ${p.attempt} 次 · ${progressLabels[p.kind]}</small><br>${esc(p.text)}</div>`).join('')}
  </details>`
}

function handoffExcerpt(value, limit) {
  const text = (value || '').trim()
  if (!text || /```agp|\[\[AGP_/i.test(text) || '```agp'.startsWith(text)) return ''
  if (text.length <= limit) return text
  const chars = [...text]
  if (chars.length <= limit) return text
  // Match the persisted progress excerpt to avoid repeating a large partial answer.
  const head = limit === 800 ? 500 : Math.floor(limit / 2)
  return chars.slice(0, head).join('') + '\n…（节选）…\n' + chars.slice(head + 20 - limit).join('')
}

// Build only on opening the dialog. No model calls, file reads or edits during a live turn.
function handoffDraft({ f, n, t }, takeover) {
  const r = current(n, t.id)
  const history = sessionJobs(r, t.id).filter((j) => j.flow === f.key && j.node === n.id &&
    !j.targets && !j.chatOnly && !j.officeKind && !j.discussionOf && !j.memberQuestion)
  const job = takeover || history.at(-1)
  const review = needsScopeReview(job)
  const points = (job?.checkpoints || []).filter((p) => !review || p.kind === 'files')
  const fragment = job && !review && job.answer && !isDispatch(job) && handoffExcerpt(job.answer, 800)
  const notes = points.filter((p) => job.status !== 'done' || p.text !== fragment)
    .map((p) => `· ${stamp(p)} ${job.attempt > 1 ? '第' + p.attempt + '次 ' : ''}${progressLabels[p.kind]}　${p.text}`)
  // Older jobs and interrupted streams may only have the latest partial answer.
  if (fragment && job.status !== 'done' && !points.some((p) => p.text === fragment))
    notes.push('· 中断片段　' + fragment)
  const progress = notes.length ? '本轮进度（待核实）\n' + notes.join('\n') : ''
  // A second takeover keeps the user's last approved scope. Don't restore
  // anything they deleted or nest another copy of the whole template.
  if (takeover?.takeoverOf && !review && job.text?.length + progress.length + 2 <= 24000 && handoffExcerpt(job.text, 24000))
    return [job.text, progress].filter(Boolean).join('\n\n')

  const prior = history.findLast((j) => j.status === 'done' && !needsScopeReview(j) && j.answer && !isDispatch(j))
  const sections = [`${t.no} · ${t.name}｜${n.name}${takeover ? ' ← ' + job.source : ''}`]
  const goal = handoffExcerpt(t.goal, 500)
  if (goal && !review) sections.push('任务目标\n' + goal)
  const scope = job && !review && job.source !== '协作回传' && !job.takeoverOf && handoffExcerpt(job.text, 4800)
  if (scope) sections.push((takeover ? '本轮派工' : '最近一次请求（仅供参考）') + '\n' + scope)
  if (!review && !prior && r.note && (!n.share || r.origin === t.id)) {
    const note = handoffExcerpt(r.note, 900)
    if (note) sections.push('上次交接摘要\n' + note)
  }
  const result = handoffExcerpt(prior?.answer, 1100)
  if (result && !(review && job.text && result.includes(job.text))) sections.push('本成员上次回复（供核对）\n' + result)
  if (progress) sections.push(progress)
  if (review) {
    sections.push('本轮未通过内容安全检查。仅核对已有成果和验证记录，列出已完成项、待确认项及依据。请勿执行原派工，等待人工明确范围。')
  } else if (takeover) {
    if (!notes.length) sections.push('本轮没有可用的阶段记录，请先核实是否已有产出。')
    const next = scope && scope === job.text.trim()
      ? '只接着完成本轮派工中尚未完成的部分。'
      : '本轮范围缺失或仅有节选，请先报告现状并请求确认，不执行未明确的操作。'
    sections.push('接手要求\n先核对现有文件、版本和测试记录，保留已有修改。能确认的结果直接复用，避免重复执行。' +
      next + '向' + job.source + '说明结果、依据和遗留问题，需要决定时停下询问。')
  } else {
    sections.push('交接时请核对已有成果、验证依据和待决定事项。保留已有修改，不重复执行旧任务，等待下一条指令。')
  }
  return sections.join('\n\n')
}

function handoffField(value, label = '新会话工作说明 · 可修改') {
  return `<div class="handoff-note">${field(label, 'note', value, 10)}
    <small>根据本任务中该成员的本地记录生成，未调用模型。请核对后确认。</small></div>`
}

function offerHandoff(c) {
  const { n, t, f } = c
  const r = current(n, t.id)
  const active = handoffFor(r.sid)
  if (active) return showHandoff(active)
  const prior = openFor(n, f, t.id)
  const latest = lastJob(r)
  const manual = btn('manualHandoff', '手动接手', 'button', n.id)
  dialog(
    '新会话接手 · ' + n.name,
    `<div class="rowswitch"><div class="box"><small>移交方 · 会话 ${num(r.num)}</small><h3>${esc(r.tool)}　${r.rounds || 0} 轮</h3></div>
      ${icon('arrow', 20)}<div class="shade">${select('接手方 · 会话 ' + num(r.num + 1), 'tool', r.tool, ['Codex', 'DeepSeek'])}</div></div>
    <div class="box handoff-intro"><strong>双窗口对话交接</strong>
      <div class="fine">原 AI 讲解进展，新 AI 追问并复述。双方确认后自动切换，原会话在本应用只读归档。</div>
      <small>最多核对 3 轮，共 3 至 7 次模型调用。交接内容和必读资料会发给所选工具。交接期间相关任务暂不接单。</small></div>
    ${handoffField(handoffDraft(c))}
    <small>${n.share ? '这是跨任务共用会话，接手会影响该成员的所有任务。' : '仅交接当前任务。'}手动接手只传递你确认的摘要和配置。</small>`,
    btn('close', '取消') + manual + btn('confirm', '开始对话交接', 'primary'),
  )
  sheet = (v) => {
    if (latest?.id !== lastJob(r)?.id) return msg('已收到新进展，请重新打开交接窗口核对')
    const original = !home && !c.old ? id : prior?.id
    if (original && store.windows[original]?.compare) return msg('请先结束新旧会话对照')
    command('handoff', {
      rev: revision, flow: f.key, task: t.id, node: n.id, sid: r.sid,
      tool: v.tool, note: v.note, original: original || '',
    })
    dismissModal()
  }
}

function handoffRegions(whole, area) {
  const [l, t, r, b] = whole
  const x = (l + r) / 2
  const y = (t + b) / 2
  if ((r - l) * area.w >= 840) return [[l, t, x, b], [x, t, r, b]]
  if ((b - t) * area.h >= 880) return [[l, t, r, y], [l, y, r, b]]
  return [[0.01, 0.08, 0.5, 0.94], [0.5, 0.08, 0.99, 0.94]]
}

function showHandoff(h) {
  const old = slot(h.left)
  if (old && slot(h.right)) return post('focus', { id: h.right })
  const pos = handoffRects.get(h.id) || {
    screen: old?.screen ?? (hw.screens.length > 1 ? 1 : 0),
    whole: old?.r || [0.05, 0.08, 0.95, 0.92],
  }
  const { screen, whole } = pos
  if (home) handoffRects.set(h.id, pos)
  const [left, right] = handoffRegions(whole, hw.screens[screen] || { w: 1024, h: 768 })
  post('place', { id: h.right, slots: [{ id: h.left, screen, r: left }, { id: h.right, screen, r: right }] })
}

function handoffEvent(h) {
  const fresh = !handoffFor(h.sid)
  handoffs = [...(handoffs || []).filter((x) => x.id !== h.id), h]
  if (fresh && home) showHandoff(h)
  if (fresh && (id === h.left || id === h.right)) dismissModal()
}

function finishHandoff(packet) {
  const { handoff: h, error, cancelled } = packet
  handoffs = (handoffs || []).filter((x) => x.id !== h.id)
  if (!error && packet.rev > revision) {
    store = packet.board
    revision = packet.rev
  }
  if (!home) return
  const { screen, whole } = handoffRects.get(h.id) || { screen: 0, whole: [0.05, 0.08, 0.95, 0.92] }
  handoffRects.delete(h.id)
  const keep = error ? h.left : h.right
  if (!error || h.existing) post('place', { id: keep, slots: [{ id: keep, screen, r: whole }] })
  else post('close', { id: h.left })
  post('close', { id: error ? h.right : h.left })
  if (!error) return msg(h.name + ' 已接手，原会话已只读归档')
  if (cancelled) return msg('已取消交接，原会话继续使用')
  const text = h.name + ' 仍使用原会话。' + error
  if (view !== 'none') return msg(text)
  const fallback = store.work === h.flow && flow().task === h.task
  dialog('交接未完成', `<div class="fine remark">${esc(text)}</div>`,
    btn('close', '知道了') + (fallback ? btn('manualHandoff', '改用手动接手', 'primary', h.node) : ''))
}

function renderHandoff(h) {
  const taking = id === h.right
  const n = person(h.node, flow(h.flow))
  const role = taking ? '接手方' : '移交方'
  const label = taking ? h.tool : h.oldTool
  const number = h.number + (taking ? 1 : 0)
  const log = $('.exchange-log')
  const scroll = log && log.scrollHeight - log.scrollTop - log.clientHeight > 60 ? log.scrollTop : null
  const round = Math.min(h.limit, Math.ceil(h.messages.length / 2))
  post('caption', { caption: '【交接中】' + h.name + ' · ' + role + ' · ' + label })
  root.innerHTML = `<section class="chat exchange">
    <header class="chatbar">${av(n, 'lg')}<div class="grow"><h2 class="ellipsis">${esc(h.name)} · ${role}</h2>
      <div class="mut">${esc(label)} · 会话 ${num(number)} · ${esc(taskOf(flow(h.flow), h.task).name)}</div></div>
      ${btn('back', '主画布', 'button compact')}</header>
    <div class="exchange-progress" role="status"><span class="status run">交接中</span>
      <strong class="grow">${esc(h.stage)}</strong><small>${round ? `第 ${round} / ${h.limit} 轮` : '准备中'}</small></div>
    <div class="exchange-log">${h.messages.map((m) => `<article class="${m.new === taking ? 'own' : ''}">
      <strong>${m.new ? '接手方' : '移交方'} · ${esc(m.new ? h.tool : h.oldTool)}</strong>
      <div class="prose">${formatted(m.text)}</div></article>`).join('')}
      <div class="exchange-wait"><i></i>${esc(h.stage)}…</div></div>
    <footer><small class="grow">双方确认后自动切换。取消会保留原会话。</small>
      ${h.stage === '正在取消' ? '' : btn('cancelHandoff', '取消交接', 'button stop', h.id)}</footer></section>`
  const next = $('.exchange-log')
  next.scrollTop = scroll ?? next.scrollHeight
}
