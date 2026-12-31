// Offline UI checks. Load the same local scripts, with no desktop bridge.
const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const vm = require('node:vm')

const read = (name) => readFileSync(join(__dirname, '..', 'web', name), 'utf8')
const stub = { addEventListener() {} }
const page = vm.createContext({
  crypto: require('node:crypto').webcrypto,
  URLSearchParams,
  location: { search: '' },
  window: stub,
  document: { ...stub, querySelector: () => stub },
})
for (const [, src] of read('desktop.html').matchAll(/<script src="([^"]+)"/g))
  vm.runInContext(read(src), page, { filename: src })

const lead = { id: 'l', name: '协调员', lead: true }
const peer = { id: 'p', name: '老师', to: ['l'] }
const request = {
  id: 'q',
  chain: 'a',
  node: 'l',
  sid: 's',
  task: 'task',
  source: '你',
  text: '请讲课',
  answer: '',
  status: 'done',
  at: 1,
}
const assign = { ...request, answer: '```agp\n{"send":[{"to":"p","message":"准备资料"}]}\n```' }
const work = {
  ...request,
  id: 'w',
  node: 'p',
  sid: 'other',
  source: lead.name,
  text: '准备资料',
  answer: '内部回复',
}
const final = {
  ...request,
  id: 'end',
  source: '协作回传',
  text: JSON.stringify([{ name: peer.name, reply: work.answer }]),
  answer: '# 正式讲解',
}

test('turn preview locates and highlights a literal match inside a long reply', () => {
  const text = '长段落'.repeat(80) + 'Frame[i] <b>说明</b>' + '后续'.repeat(80)
  const snippet = page.turnSnippet(text, 'frame[i]', 85)
  assert.ok(snippet.startsWith('…') && snippet.endsWith('…'))
  assert.match(snippet, /<mark>Frame\[i\]<\/mark> &lt;b&gt;说明&lt;\/b&gt;/)
  assert.equal(page.turnSnippet('提问 <script>', '', 20), '提问 &lt;script&gt;')
  assert.equal(page.turnSnippet('1 < 2', '<', 20), '1 <mark>&lt;</mark> 2')
})

test('WeCom shows the pinned scope and pairing state without saving credentials on the board', () => {
  const result = vm.runInContext(`(() => {
    const saved = store, old = wecom, previousView = view
    try {
      store = newBoard()
      const f = flow()
      f.name = '实验 <A>'
      f.members = [{ id: 'l', name: '工头', lead: true }, { id: 'p', name: '销售员' }]
      wecom = { state: 'off' }
      wecomDialog()
      const setup = overlay.innerHTML
      wecom = { state: 'online', flow: f.key, task: f.task, code: '12345678', detail: '已连接' }
      store.flows.push({ key: 'other', name: '其他工作', members: [], tasks: [] })
      store.work = 'other'
      wecomDialog()
      const pairing = overlay.innerHTML
      wecom.paired = true
      wecomDialog()
      return { setup, pairing, online: overlay.innerHTML, board: JSON.stringify(store) }
    } finally {
      dismissModal()
      store = saved
      wecom = old
      view = previousView
    }
  })()`, page)
  assert.match(result.setup, /name="secret" type="password"/)
  assert.match(result.setup, /连接并配对/)
  assert.match(result.pairing, /配对 12345678/)
  assert.match(result.pairing, /实验 &lt;A&gt;/)
  assert.doesNotMatch(result.pairing, /其他工作/)
  assert.match(result.online, /绑定本群/)
  assert.match(result.online, /开启报警/)
  assert.match(result.online, /异常报警.*仅配对人私聊/)
  assert.match(result.online, /团队看板.*进度 成员名.*工作日志.*今日战报/)
  assert.doesNotMatch(result.online, /12345678|name="secret"/)
  assert.doesNotMatch(result.board, /12345678|secret/)
  assert.match(transcript([{ ...request, via: '企业微信', answer: '已完成' }]), /你 · 企业微信/)
})

function transcript(jobs, expanded = false, member = lead) {
  page.jobs = jobs
  vm.runInContext('records=jobs', page)
  const r = { sid: member === lead ? 's' : 'other' },
    t = { id: 'task', name: '讨论' }
  const view = page.conversation(r, t.id)
  return page.transcript({ n: member, t, r, f: { members: [lead, peer] } }, view, expanded)
}

test('template snapshots preserve directed links, positions and opt-in paths without live data', () => {
  const a = {
    ...lead,
    tool: 'DeepSeek',
    share: true,
    job: '分工',
    folder: 'private',
    docs: 'notes',
    perm: '允许写入',
    x: 0.32,
    y: 0.7,
    to: [],
    runs: { '*': [{ sid: 'old' }] },
  }
  const b = { ...peer, teamId: 'original', to: ['l', 'outside'] }
  const members = page.snapshotTeam([a, b], false)
  const template = { members, withPaths: false }
  const [copied, worker] = page.instantiateTeam(template, 'new')
  assert.notEqual(copied.id, a.id)
  assert.notEqual(copied.id, members[0].id)
  assert.deepEqual([...worker.to], [copied.id])
  assert.equal(copied.teamId, 'new')
  assert.equal(copied.tool, a.tool)
  assert.equal(copied.job, a.job)
  assert.equal(copied.x, a.x)
  assert.equal(copied.y, a.y)
  assert.doesNotMatch(JSON.stringify(template), /private|notes|允许写入|runs|original|outside/)
  assert.equal(copied.folder, '')
  assert.equal(copied.docs, '')
  assert.equal(copied.perm, '只读')
  assert.deepEqual(Object.keys(copied.runs), [])
  const withPaths = page.instantiateTeam({ members: page.snapshotTeam([a], true), withPaths: true })[0]
  assert.equal(withPaths.folder, a.folder)
  assert.equal(withPaths.docs, a.docs)
  assert.equal(withPaths.perm, '只读')
  worker.to.length = 0
  assert.deepEqual([...members[1].to], [members[0].id])
})

test('templates keep the member model and effort without copying task choices', () => {
  const defaults = { id:'lead', tool:'Codex', to:[], codexModel:'small', codexEffort:'low' }
  const template = { members: page.snapshotTeam([defaults], false) }
  const [member] = page.instantiateTeam(template, 'other')
  assert.equal(member.codexModel, 'small')
  assert.equal(member.codexEffort, 'low')
  assert.notEqual(member.id, defaults.id)
})

test('template tasks isolate sessions, follow within the team and preserve pinned windows', () => {
  const original = { id: 'original', name: 'Original' }
  const f = {
    key: 'flow',
    tasks: [original],
    task: original.id,
    members: [
      { ...lead, share: true, to: [], tool: 'Codex', runs: {} },
      { ...peer, share: false, tool: 'DeepSeek', runs: {} },
    ],
  }
  const windows = {}
  page.testBoard = { work: f.key, flows: [f], windows }
  vm.runInContext('store=testBoard;records=[];seed()', page)
  const [boss, worker] = f.members
  const firstSid = boss.runs['*'][0].sid
  windows.pinned = { flow: f.key, node: boss.id, task: original.id, sid: firstSid, follow: false }
  windows.follow = { flow: f.key, node: worker.id, task: original.id, follow: true }
  const template = { members: page.snapshotTeam(f.members, false) }
  page.addTask(f, { name: 'Same team' })
  page.seed()
  const lastOriginal = f.task
  assert.equal(page.resolve('follow').t.id, lastOriginal)
  page.addTask(f, { name: 'Fresh team' }, template)
  page.seed()
  const freshTask = f.tasks[0]
  const [freshLead, freshWorker] = vm.runInContext('membersOf()', page)
  assert.notEqual(freshLead.runs['*'][0].sid, firstSid)
  assert.equal(page.resolve('pinned').r.sid, firstSid)
  assert.equal(page.resolve('pinned').t.id, original.id)
  assert.equal(page.resolve('follow').t.id, lastOriginal)
  assert.equal(worker.runs[f.task], undefined)
  assert.equal(freshWorker.runs[original.id], undefined)
  assert.equal(vm.runInContext('allows(selected(),flow().members[1])', page), false)
  page.addTask(f, { name: 'Another task' })
  page.seed()
  assert.equal(freshTask.teamId, f.tasks[0].teamId)
  assert.equal(f.members.length, 4)
  assert.equal(Object.keys(freshLead.runs).length, 1)
  assert.equal(Object.keys(freshWorker.runs).length, 2)
  page.activateTask(f, original)
  assert.equal(page.resolve('follow').t.id, original.id)
  assert.equal(vm.runInContext('selected()', page), boss)
})

test('an outstanding direct question remains visible after peer traffic', () => {
  const question = { ...request, answer: '请确认', needsReply: true }
  const peerJob = { ...request, id: 'indirect', source: '老师', chain: 'other', answer: '已协作' }
  const html = transcript([question, peerJob])
  assert.match(html, /待你回复/)
  assert.match(html, /data-act="handled"/)
  const n = { ...lead, share: true, runs: { '*': [{ sid: 's' }] } }
  assert.equal(page.status(n, { task: 'task' })[0], '待你回复')
  assert.equal(page.status(n, { task: 'other' })[0], '待命')
  question.needsReply = false
  assert.equal(page.status(n, { task: 'task' })[0], '已回复')
  assert.doesNotMatch(transcript([question]), /待你回复|标为已处理/)
})

test('one question and the final response survive multiple rounds of delegation', () => {
  const jobs = [assign, work, { ...assign, id: 'middle', source: '协作回传', text: final.text }, final]
  const html = transcript(jobs)
  assert.equal(html.match(/请讲课/g).length, 1)
  assert.match(html, /<h1>正式讲解<\/h1>/)
  assert.doesNotMatch(html, /agp|内部回复|准备资料|协作回传/)
  assert.match(html, /data-act="forward"[^>]+data-k="end"/)
  const full = transcript(jobs, true)
  assert.match(full, /准备资料/)
  assert.match(full, /内部回复/)
})

test('recovery status identifies a missing reviewer without exposing internal messages', () => {
  const job = { ...work, status: 'retrying', retryReason: '断网', error: 'private error',
    retryAt: Date.now() / 1000 + 300, attempt: 1 }
  const waiting = transcript([{ ...assign, status: 'waiting' }, job])
  assert.match(waiting, /自动汇总/)
  assert.match(waiting, /老师/)
  assert.match(waiting, /等待重试/)
  assert.doesNotMatch(waiting, /private error|准备资料|内部回复|data-act="retry"/)
  const active = page.recoveryPanel(job)
  assert.match(active, /第 2\/3 次/)
  assert.match(active, /data-act="retryNow" data-k="w:retrying:1"/)
  assert.match(active, /取消重试/)
  const paused = page.recoveryPanel({ ...job, retryAt: null, retryLeft: 272 })
  assert.match(paused, /已暂停 · 04:32/)
  assert.doesNotMatch(paused, /立即重试|data-retry-at/)
  const blocked = page.recoveryPanel({ ...job, status: 'blocked', retryReason: '<check>' })
  assert.match(blocked, /核对后重试/)
  assert.match(blocked, /&lt;check&gt;/)
  assert.doesNotMatch(blocked, /取消重试|立即重试|data-retry-at/)
})

test('a pending summary retries only that round and never offers to dispatch again', () => {
  const html = transcript([assign, work, { ...final, status: 'blocked', answer: '', attempt: 3,
    error: 'failure', retryReason: '已达自动重试上限' }])
  assert.match(html, /待人工处理/)
  assert.match(html, /data-act="retryNow" data-k="end:blocked:3"/)
  assert.doesNotMatch(html, /data-act="retry"|编辑重发|内部回复/)
})

test('old writer errors offer one click retry, but only on the original user session', () => {
  const failed = {
    ...request,
    status: 'failed',
    error: 'thread/resume · thread old already has an active writer',
  }
  const html = transcript([failed])
  assert.match(html, /原会话被占用/)
  assert.match(html, /data-act="retry"/)
  assert.match(html, /data-act="editRetry"/)
  assert.doesNotMatch(html, /active writer|核对后重试/)
  const retried = { ...request, id: 'q2', chain: 'b', answer: 'ready', retryOf: 'q', forkedFrom: 'old' }
  const after = transcript([failed, retried])
  assert.match(after, /新分支/)
  assert.doesNotMatch(after, /data-act="retry"/)
  const recipient = transcript([assign, { ...work, status: 'failed', error: 'failed' }], true, peer)
  assert.doesNotMatch(recipient, /data-act="retry"|data-act="editRetry"/)
})

test('a failed summary retries the user question, not feedback, and warns of repeated work', () => {
  const html = transcript([assign, work, { ...final, status: 'failed', error: 'failed', answer: '' }])
  assert.match(html, /data-act="retry" data-k="q"/)
  assert.match(html, /核对后重试/)
  assert.doesNotMatch(html, /内部回复/)
})

test('peer sessions hide delegated work, including when the sender is named 你', () => {
  const jobs = [
    assign,
    { ...work, source: '你' },
    final,
    { ...work, id: 'question', chain: 'b', source: '你', text: '问老师', answer: '老师直接回答' },
    { ...work, chain: 'c', source: '你', task: 'other', answer: '其他任务' },
  ]
  const html = transcript(jobs, false, peer)
  assert.match(html, /老师直接回答/)
  assert.doesNotMatch(html, /准备资料|内部回复|其他任务|正式讲解/)
  assert.match(transcript(jobs, true, peer), /内部回复/)
})

test('dispatch stays hidden from streaming through failure and manual forwarding', () => {
  for (const status of ['running', 'waiting', 'stopped', 'failed', 'unknown']) {
    const job = {
      ...assign,
      status,
      error: status === 'failed' ? '本轮失败' : '',
      answer: assign.answer.slice(0, -6),
    }
    const html = transcript([job])
    assert.doesNotMatch(html, /agp|准备资料|"send"/)
    if (status === 'failed') assert.match(html, /本轮失败/)
  }
  const manual = { ...request, targets: ['p'], answer: '指定转发' }
  assert.doesNotMatch(transcript([manual, work, final]), /内部回复|指定转发/)
  assert.match(transcript([manual, work, final]), /正式讲解/)
})

test('automatic path repair updates an untouched setting and preserves drafts and dialogs', () => {
  const values = vm.runInContext(`(() => {
    const before = { store, revision, view, query: overlay.querySelector }
    const input = { value: 'old' }
    try {
      overlay.querySelector = () => input
      store = { settings: { codex: 'old', codexModel: 'chosen' } }
      revision = 1
      view = '运行设置'
      const repair = (rev, codex) => sync({ data: {
        kind: 'board', codexRepaired: true, rev, board: { settings: { codex } },
      } })
      repair(2, 'updated')
      const first = input.value
      input.value = 'my draft'
      repair(3, 'latest')
      repair(2, 'stale')
      return [first, input.value, store.settings.codex, store.settings.codexModel, revision, view]
    } finally {
      store = before.store
      revision = before.revision
      view = before.view
      overlay.querySelector = before.query
    }
  })()`, page)
  assert.deepEqual([...values], ['updated', 'my draft', 'latest', 'chosen', 3, '运行设置'])
})

test('Markdown is local, multiline and safe to render as a reply', () => {
  const answer =
    '## 标题\n\n- **重点**\n- `代码`\n\n---\n\n> 引用\n\n|列|\n|---|\n|值|\n\n```cpp\nif (a < b) {}\n```\n\n[文档](https://example.org/)\n\n![图片](https://example.org/p.png)\n\n<button data-act="send">按钮</button>'
  const html = transcript([{ ...request, answer }])
  for (const tag of ['h2', 'ul', 'strong', 'code', 'hr', 'blockquote', 'table', 'pre'])
    assert.ok(html.includes('<' + tag + '>'), tag)
  assert.match(html, /a &lt; b/)
  assert.match(html, /&lt;button/)
  assert.match(html, /data-act="linkAddress"/)
  assert.doesNotMatch(html, /<img|<a |<button data-act="send"/)
})
