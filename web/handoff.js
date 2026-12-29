'use strict'

// Only the main window arranges panes. These provisional IDs are not saved in layouts.
let handoffs = null
const handoffRects = new Map()
const handoffFor = (sid) => handoffs?.find((h) => h.sid === sid)
const handoffWindow = (wid) => handoffs?.find((h) => h.left === wid || h.right === wid)

function offerHandoff(c) {
  const { n, t, f } = c
  const r = current(n, t.id)
  const active = handoffFor(r.sid)
  if (active) return showHandoff(active)
  const prior = openFor(n, f, t.id)
  const hasHistory = sessionJobs(r).some((j) => j.provider) || r.verified
  const canTalk = handoffs && hasHistory
  const manual = btn('manualHandoff', '手动接手', canTalk ? 'button' : 'primary', n.id)
  dialog(
    '新会话接手 · ' + n.name,
    `<div class="rowswitch"><div class="box"><small>移交方 · 会话 ${num(r.num)}</small><h3>${esc(r.tool)}　${r.rounds || 0} 轮</h3></div>
      ${icon('arrow', 20)}<div class="shade">${select('接手方 · 会话 ' + num(r.num + 1), 'tool', r.tool, ['Codex', 'DeepSeek'])}</div></div>
    ${canTalk ? `<div class="box handoff-intro"><strong>双窗口对话交接</strong>
      <div class="fine">原 AI 讲解进展，新 AI 追问并复述。双方确认后自动切换，原会话在本应用只读归档。</div>
      <small>最多核对 3 轮，共 3 至 7 次模型调用。交接内容和必读资料会发给所选工具。交接期间相关任务暂不接单。</small></div>
      ${field('补充说明（可选）', 'note', '', 3, '例如：重点讲清已否决方案和待审批事项')}`
      : `<div class="box">${handoffs ? '当前会话还没有可续聊的记录。可先发起对话，或直接用摘要手动接手。' : '重启应用后可使用对话交接，当前可以手动接手。'}</div>`}
    <small>${n.share ? '这是跨任务共用会话，接手会影响该成员的所有任务。' : '仅交接当前任务。'}手动接手只传递你确认的摘要和配置。</small>`,
    btn('close', '取消') + manual + (canTalk ? btn('confirm', '开始对话交接', 'primary') : ''),
  )
  if (!canTalk) return
  sheet = (v) => {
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
