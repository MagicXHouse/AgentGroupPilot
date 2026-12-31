'use strict'
const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const vm = require('node:vm')

function fixture() {
  const read = (file) => readFileSync(join(__dirname, '..', 'web', file), 'utf8')
  const stub = { addEventListener() {}, querySelector() { return null } }
  const overlay = { ...stub }, notice = {}, posts = []
  const bridge = { ...stub, postMessage(p) { posts.push(structuredClone(p)) } }
  const page = vm.createContext({
    URLSearchParams, structuredClone, crypto: require('node:crypto').webcrypto,
    location: { search: '' }, window: { ...stub, chrome: { webview: bridge } },
    document: { ...stub, querySelector: (s) => ({ '#root': stub, '#overlay': overlay, '#notice': notice }[s]) },
    setTimeout() {}, clearTimeout() {},
  })
  const run = (source) => vm.runInContext(source, page)
  for (const [, src] of read('desktop.html').matchAll(/<script src="([^"]+)"/g))
    vm.runInContext(read(src), page, { filename: src })
  run(`render = () => {}
    hw.workflowFiles = true
    store = newBoard()
    starter()
    const original = flow(), [chief, qa, reviewer] = original.members
    original.studio = { token: 'secret' }
    original.liaison = { key: 'secret' }
    store.settings.codex = 'secret'
    store.windows.pinned = binding(chief)
    Object.assign(chief, { perm: '全局读写', observeTeam: true, folder: 'D:/source', docs: 'D:/notes.md',
      codexModel: 'm1', codexEffort: 'medium', x: 0.2, y: 0.6 })
    current(chief).note = 'secret'
    current(chief).provider = 'secret'
    reviewer.deepseekModel = 'd1'
    qa.to.push(reviewer.id)
    const shared = taskOf()
    shared.codexByMember = { [qa.id]: { codexModel: 'm2', codexEffort: 'high', token: 'secret' } }
    const tpl = { id: uid(), name: '评审', withPaths: true, members: snapshotTeam(original.members, true) }
    store.teamTemplates = [tpl]
    addTask(original, { name: '第二轮', goal: '复核' })
    addTask(original, { name: '独立任务', goal: '独立讨论' }, tpl)
    original.task = shared.id
    seed()
    countRounds()
    const click = (act, k) => action({dataset: {act, k}})
    const receive = (contents) => sync({data: {kind: 'workflowFile', op: 'importWorkflow', contents}})
    const packed = (withPaths = false) => JSON.stringify(portableFile(original, true, withPaths))
  `)
  posts.length = 0
  return { run, page, posts, overlay, notice }
}

test('round trip keeps shared and separate teams, directed contacts, positions and per-task models', () => {
  const { run, posts, overlay, notice } = fixture()
  const before = run('JSON.stringify(original)')
  run("click('exportWorkflow'); sheet({name: original.name})")
  const exported = posts.pop()
  assert.equal(exported.op, 'exportWorkflow')
  assert.doesNotMatch(exported.contents, /secret|observeTeam|全局读写|runs|windows|D:|studio|liaison/)
  for (const id of run('[qa.id, chief.id, shared.id, current(chief).sid]')) assert.ok(!exported.contents.includes(id))
  run('receive(packed())')
  assert.match(overlay.innerHTML, /我的工作流（2）/)
  assert.match(overlay.innerHTML, /3 项任务 · 2 支团队/)
  assert.equal(posts.length, 0)
  run("sheet({name:original.name})")
  assert.equal(run('store.flows.length'), 1)
  run("sheet({name:'副本'})")
  assert.deepEqual(posts.map((p) => p.cmd), ['save'])
  assert.equal(run('JSON.stringify(original)'), before)
  const { board, rev } = posts[0]
  const f = board.flows[1], [independent, second, first] = f.tasks
  assert.equal(f.task, first.id)
  assert.equal(first.teamId, second.teamId)
  assert.notEqual(independent.teamId, first.teamId)
  const [lead, qa, reviewer] = f.members.filter((n) => n.teamId === first.teamId)
  assert.deepEqual(qa.to, [lead.id, reviewer.id])
  assert.deepEqual(reviewer.to, [lead.id])
  assert.deepEqual([lead.x, lead.y, lead.codexModel, lead.codexEffort, reviewer.deepseekModel], [0.2, 0.6, 'm1', 'medium', 'd1'])
  assert.deepEqual(first.codexByMember[qa.id], { codexModel: 'm2', codexEffort: 'high' })
  assert.deepEqual(Object.keys(lead.runs), ['*'])
  assert.notEqual(qa.runs[first.id][0].sid, qa.runs[second.id][0].sid)
  assert.notEqual(board.windows.pinned.sid, lead.runs['*'][0].sid)
  assert.equal(board.windows.pinned.flow, 'team')
  assert.ok(f.members.every((n) => n.perm === '只读' && !n.docs && !n.folder))
  assert.equal(new Set(f.members.map((n) => n.id)).size, 6)
  assert.doesNotMatch(notice.textContent, /已导入/)
  run(`sync({data:{kind:'board',board:store,rev:${rev + 1}}})`)
  assert.match(notice.textContent, /已导入/)
})

test('a portable desk keeps its only contact and asks for observation access on import', () => {
  const { run, overlay } = fixture()
  run(`Object.assign(reviewer, {observeTeam:true,perm:'只读',to:[chief.id],name:'狗腿子'})
    const data = packed()
    receive(data)`)
  assert.match(overlay.innerHTML, /启用只读联络员/)
  assert.doesNotMatch(overlay.innerHTML, /name="allowDesk" checked/)
  const imported = run(`[false,true].map(consent => {
    const f=createPortableCopy(readPortable(data),'desk',false,consent)
    const n=f.members.find(m=>m.name==='狗腿子')
    return [isDesk(n),n.perm,n.to.length,n.to[0]===f.members.find(m=>m.teamId===n.teamId && m.lead).id]
  })`)
  assert.deepEqual(structuredClone(imported),[[false,'只读',1,true],[true,'只读',1,true]])
})

test('template files work without an active workflow, paths require opt-in on both sides', () => {
  const { run, posts, overlay } = fixture()
  run("click('exportTeam'); sheet({name:'当前团队'})")
  assert.doesNotMatch(posts.pop().contents, /D:|tasks|m2|withPaths/)
  run("click('exportTemplate', tpl.id); sheet({name:tpl.name,withPaths:true})")
  const packet = posts.pop()
  assert.match(packet.contents, /D:\/notes.md/)
  run('store.flows = []; store.work = ""; const data = JSON.stringify(portableFile(tpl,false,true)); receive(data)')
  assert.match(overlay.innerHTML, /评审（2）/)
  assert.match(overlay.innerHTML, /D:\/notes.md/)
  assert.doesNotMatch(overlay.innerHTML, /name="withPaths" checked/)
  run("sheet({name:'无路径'}); receive(data); sheet({name:'带路径',withPaths:true})")
  const { board } = posts.at(-1)
  const [kept, stripped] = board.teamTemplates
  assert.equal(kept.members[0].folder, 'D:/source')
  assert.equal(kept.members[0].docs, 'D:/notes.md')
  assert.equal(stripped.withPaths, false)
  assert.ok(!('docs' in stripped.members[0]))
  assert.deepEqual(kept.members[1].to, [kept.members[0].id, kept.members[2].id])
  assert.equal(board.flows.length, 0)
  assert.doesNotMatch(JSON.stringify(kept), /perm|runs|secret/)
})

test('malformed and incompatible files, cancel and host errors leave the board untouched', () => {
  const { run, page, posts, notice } = fixture()
  const before = run('JSON.stringify(store)')
  for (const change of [
    (v) => { v.version++ }, (v) => { v.currentTask = -1 }, (v) => { v.tasks[0].team = 8 },
    (v) => { v.tasks[0].no = '<img>' }, (v) => { v.teams[0][0].codexEffort = 'invalid' },
    (v) => { v.tasks[2].overrides[0].member = 99 }, (v) => { v.teams[0][1].to = [3] },
    (v) => { v.teams[1][0].share = 'false' }, (v) => { v.teams[1][1].name = v.teams[1][0].name },
    (v) => { v.teams[0][0].tool = 'unknown' }, (v) => { v.teams[0][0].x = '0.7' },
  ]) {
    const invalid = JSON.parse(run('packed()'))
    change(invalid)
    page.invalid = JSON.stringify(invalid)
    run('receive(invalid)')
    assert.equal(run('sheet'), null)
  }
  run("receive('{'); receive('{}'); receive(packed()); dismissModal()")
  run("sync({data:{kind:'workflowFile', error:'文件超过 4 MB'}})")
  assert.match(notice.textContent, /4 MB/)
  assert.equal(run('JSON.stringify(store)'), before)
  assert.equal(posts.length, 0)
  run("hw.workflowFiles = false; click('importWorkflow')")
  assert.match(notice.textContent, /重启/)
  assert.equal(posts.length, 0)
})

test('untrusted additions cannot grant access, import active state, or inject preview HTML', () => {
  const { run, page, overlay, posts } = fixture()
  const data = JSON.parse(run('packed(true)'))
  Object.assign(data.teams[0][0], { perm: '全局读写', observeTeam: true, runs: { injected: 1 }, job: '<img src=x>' })
  data.tasks[0].name = '<svg>'
  data.settings = { codex: 'injected' }
  data.key = 'team'
  data.tasks[0].id = 'injected'
  page.raw = '\ufeff' + JSON.stringify(data)
  run('receive(raw)')
  assert.doesNotMatch(overlay.innerHTML, /<img|<svg>/)
  assert.match(overlay.innerHTML, /&lt;img/)
  run("sheet({name:'新流程', withPaths:true})")
  const f = posts[0].board.flows[1]
  assert.notEqual(f.key, 'team')
  assert.equal(f.members[0].folder, 'D:/source')
  assert.doesNotMatch(JSON.stringify(f), /全局读写|injected|observeTeam/)
  assert.equal(posts[0].board.settings.codex, 'secret')
})

test('import from an empty canvas stays reversible if another window saves first', () => {
  const { run, posts, notice } = fixture()
  run(`const blank = JSON.stringify(portableFile(newBoard().flows[0], true, false))
    store = newBoard()
    store.flows = []
    store.work = ''
    const initial = copy(store)
    click('importWorkflow')`)
  assert.deepEqual(posts.pop(), { op: 'importWorkflow' })
  run("receive(blank); sheet({name:'空白副本'})")
  assert.equal(run('flow().members.length'), 0)
  assert.equal(run('taskOf().no'), 'T-001')
  run("sync({data:{kind:'reset',board:initial,rev:revision,message:'配置已变更'}})")
  assert.equal(run('store.flows.length'), 0)
  assert.equal(run('pendingImport'), null)
  assert.equal(notice.textContent, '配置已变更')
})
