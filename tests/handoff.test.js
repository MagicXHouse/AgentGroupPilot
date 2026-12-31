'use strict'
const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const vm = require('node:vm')

const read = (name) => readFileSync(join(__dirname, '..', 'web', name), 'utf8')
const h = {
  id: 'candidate', left: 'a', right: 'b', existing: true, sid: 'old', name: '评委', number: 1,
  oldTool: 'Codex', tool: 'DeepSeek', flow: 'team', task: 'first', node: 'n', stage: '原会话答疑',
  limit: 3, messages: [{ new: false, text: '进展' }, { new: true, text: '问题 <img>' }],
}
const rect = [0.1, 0.1, 0.9, 0.9]
function fixture(wid = 'main') {
  const posts = []
  const stub = { addEventListener() {}, querySelector() { return null } }
  const root = { ...stub, addEventListener(type, fn) { this[type] = fn } }, overlay = { ...stub }, notice = {}, log = {}
  const bridge = { ...stub, postMessage: (p) => posts.push(structuredClone(p)) }
  const page = vm.createContext({
    URLSearchParams, structuredClone, crypto: require('node:crypto').webcrypto,
    location: { search: '?window=' + wid }, window: { ...stub, chrome: { webview: bridge } },
    document: { ...stub, querySelector: (s) => ({ '#root': root, '#overlay': overlay, '#notice': notice, '.exchange-log': log }[s] || null) },
    setTimeout() {}, clearTimeout() {}, h, rect,
  })
  const run = (source) => vm.runInContext(source, page)
  for (const [, src] of read('desktop.html').matchAll(/<script src="([^"]+)"/g))
    vm.runInContext(read(src), page, { filename: src })
  run(`handoffs = []
    store = newBoard()
    const member = { id: 'n', name: '评委', share: true, lead: true, runs: { '*': [
      { num: 1, tool: 'Codex', sid: 'old', rounds: 2 },
    ] } }
    flow().members = [member]
    store.windows.a = binding(member)
    revision = 7
    hw = { screens: [{ w: 1920, h: 1080 }], slots: [{ id: 'a', screen: 0, r: rect }] }
    records = [{ id: 'prior', flow: 'team', node: 'n', sid: 'old', task: 'first', chain: 'x', source: '你',
      status: 'done', text: '上次提问', answer: 'prior', provider: 'p' }]
  `)
  return { run, posts, overlay, root }
}

test('hot update is explicitly scoped, keeps settings untouched and can roll back once', () => {
  const { run, posts, overlay } = fixture()
  run("runtimes()")
  assert.doesNotMatch(overlay.innerHTML,/hot-update/)
  run("canUpdate=true; runtimes()")
  assert.match(overlay.innerHTML,/检查改动/)
  const n=posts.length
  run("action({dataset:{act:'hotUpdate',k:'inspect'}})")
  assert.deepEqual(posts.at(-1), {op:'pilot',cmd:'hotUpdate',flow:'team',action:'inspect'})
  run("hotAction('inspect')")
  assert.equal(posts.length,n+1)
  const panel=run(`const reply={kind:'hotUpdate',target:'main',flow:'team',rev:7,version:'abc',token:'checked',
      changes:{flow:['workflow.py'],desk:['foreman.py'],wecom:['wecom.py']},restart:['engine.py']}
    sync({data:reply})
    updatePanel(flow(),updateInfo)`)
  assert.match(panel,/全部更新/)
  assert.match(panel,/狗腿子/)
  assert.match(panel,/engine\.py/)
  run("hotAction('desk')")
  assert.deepEqual(posts.at(-1), {op:'pilot',cmd:'hotUpdate',flow:'team',action:'apply',
    group:'desk',token:'checked',rev:7,version:'abc'})
  run("sync({data:{...reply,applied:'apply',version:'def',prior:'abc'}}); hotAction('undo')")
  assert.deepEqual(posts.at(-1), {op:'pilot',cmd:'hotUpdate',flow:'team',action:'undo',rev:7,version:'def'})
  run("sync({data:{...reply,busy:'工作中'}}); hotAction('flow')")
  assert.equal(posts.length,n+3)
  assert.doesNotMatch(run('updatePanel(flow(),updateInfo)'),/全部更新/)
  run("sync({data:{...reply,flow:'another'}}); hotAction('flow')")
  assert.equal(posts.length,n+3)
  assert.equal(run("revision"),7)
})

test('workflow actions target this board only and require confirmation to stop', () => {
  const { run, posts, overlay } = fixture()
  assert.equal(run('flowControls(flow())'), '')
  run(`flowModes = {}
    const clickFlow = (act, k = 'team') => action({dataset:{act,k}})
    records = [{ flow:'team', chain:'first', status:'running' },
               { flow:'team', chain:'first', status:'waiting' },
               { flow:'other', chain:'other', status:'running' }]`)
  assert.match(run('flowControls(flow())'), /1 组/)
  run("clickFlow('pauseFlow')")
  assert.equal(posts.at(-1).cmd, 'pauseFlow')
  assert.match(run("flowModes.team = 'paused'; flowControls(flow())"), /等本轮完成/)
  assert.match(run("records[0].status = 'paused'; flowControls(flow())"), /已暂停/)
  run("clickFlow('resumeFlow')")
  assert.equal(posts.at(-1).cmd, 'resumeFlow')
  const n = posts.length
  run("clickFlow('stopFlow')")
  assert.match(overlay.innerHTML, /所有任务/)
  assert.equal(posts.length, n)
  run("clickFlow('confirmStopFlow', 'other')")
  assert.equal(posts.length, n)
  run("clickFlow('stopFlow'); clickFlow('confirmStopFlow')")
  assert.deepEqual(posts.at(-1), { op: 'pilot', cmd: 'stopFlow', flow: 'team' })
})

test('resume requests are scoped to the observed attempt and blocked jobs require confirmation', () => {
  const { run, posts, overlay } = fixture()
  run(`Object.assign(records[0], { id:'j', flow:'team', node:'n', status:'retrying', attempt:1 })
    controlRetry('retryNow', 'j:retrying:1')`)
  assert.deepEqual(posts.at(-1), { op:'pilot', cmd:'retryNow', jobId:'j', status:'retrying', attempt:1, confirmed:false })
  const n = posts.length
  run(`records[0].status = 'blocked'
    controlRetry('retryNow', 'j:retrying:1')
    controlRetry('retryNow', 'j:blocked:1')`)
  assert.equal(posts.length, n)
  assert.match(overlay.innerHTML, /确认重试本轮/)
  run('sheet({})')
  assert.deepEqual(posts.at(-1), { op:'pilot', cmd:'retryNow', jobId:'j', status:'blocked', attempt:1, confirmed:true })
})

function draft(overlay) {
  return overlay.innerHTML.match(/<textarea[^>]*name="note"[^>]*>([\s\S]*?)<\/textarea>/)[1]
}

test('a takeover draft uses only local work for this task and member, without sending anything', () => {
  const { run, posts, overlay } = fixture()
  const start = posts.length
  run(`records.push(...[
      {task:'side'}, {sid:'older'}, {flow:'other'}, {node:'sibling'}, {chatOnly:true}
    ].map(fields=>({...records[0], text:'hidden-req', answer:'hidden-answer', ...fields})))
    records.push({...records[0], id:'j', chain:'branch', source:'上游', text:'完成布局修复',
      answer:'刚开始核对版本', status:'blocked', canTakeover:true, attempt:2, tool:'Codex',
      checkpoints:[
        {at:100, attempt:1, kind:'files', text:'src/layout.js'},
        {at:101, attempt:1, kind:'progress', text:'证据见 logs/check.txt <tag>'},
        {at:102, attempt:2, kind:'partial', text:'刚开始核对版本'}
      ]})
    transfer('n')`)
  const note = draft(overlay)
  assert.match(note, /T-001.*评委.*上游/)
  assert.match(note, /本轮派工\n完成布局修复/)
  assert.match(note, /prior/)
  assert.match(note, /src\/layout.js/)
  assert.match(note, /logs\/check.txt &lt;tag&gt;/)
  assert.match(note, /中断片段.*核对版本/)
  assert.equal(note.split('刚开始核对版本').length, 2)
  assert.match(note, /避免重复执行/)
  assert.doesNotMatch(note, /hidden|<tag>/)
  assert.match(overlay.innerHTML, /已自动保存 3 条/)
  assert.equal(posts.length, start)
  run("sheet({note:'   '})")
  assert.equal(posts.length, start)
  run("sheet({note:'  只核对 logs/check.txt  '})")
  assert.deepEqual(posts.at(-1), { op:'pilot', cmd:'takeover', jobId:'j', rev:7, sid:'old',
    status:'blocked', attempt:2, note:'只核对 logs/check.txt', confirmed:true })
})

test('a draft from legacy history is marked partial, cannot be submitted after a new attempt', () => {
  const { run, posts, overlay } = fixture()
  const start = posts.length
  run(`Object.assign(records[0], {id:'j', source:'上游', text:'核对版本', answer:'版本 v12 待测',
      status:'unknown', attempt:1, tool:'Codex'})
    restorable = {j:['parent']}
    transfer('n')`)
  assert.match(draft(overlay), /中断片段.*版本 v12 待测/)
  run(`records[0]={...records[0],attempt:2}; sheet({note:'outdated'})`)
  assert.equal(posts.length, start)
})

test('repeat takeover respects the last approved scope and excludes removed text and raw routing', () => {
  const { run, overlay } = fixture()
  run(`records[0].text='旧的范围'
    records[0].sid='archived'
    records.push({...records[0],id:'j',sid:'old',takeoverOf:'prior',source:'上游',text:'只核对图表',
      status:'blocked',canTakeover:true,attempt:1,answer:'\x60\x60\x60agp\\n{"send":[]}'})
    transfer('n')`)
  assert.match(draft(overlay), /只核对图表/)
  assert.doesNotMatch(draft(overlay), /旧的范围|agp|send|prior/)
  assert.equal(draft(overlay), '只核对图表')
  run(`records[1].checkpoints=[{at:200,kind:'progress',text:'图表 1 已核对'}]; transfer('n')`)
  assert.match(draft(overlay), /^只核对图表\n\n本轮进度.*\n.*图表 1 已核对/)
})

test('manual fallback with no provider uses the current goal, without another shared task or stale confirmation', () => {
  const { run, posts, overlay } = fixture()
  const start = posts.length
  run(`records=[]
    Object.assign(current(member),{origin:'side',note:'另一项任务'})
    transfer('n')`)
  assert.match(overlay.innerHTML, /确认接手并对照/)
  assert.match(draft(overlay), /第一次讨论/)
  assert.doesNotMatch(draft(overlay), /另一项任务|undefined/)
  run(`records.push({id:'newer',sid:'old',task:'first'})
    sheet({note:'outdated',tool:'Codex'})`)
  assert.equal(posts.length, start)
  assert.equal(run('current(member).sid'), 'old')
})

test('long assignments are marked incomplete and clipped progress is included only once', () => {
  const { run, overlay } = fixture()
  run(`const longText = '开头'+'x'.repeat(1000)+'结尾'
    Object.assign(records[0],{source:'上游',text:'先核实'+'x'.repeat(6800)+'不要写入',answer:longText,
      status:'blocked',canTakeover:true,attempt:1,
      checkpoints:[{at:200,kind:'partial',text:handoffExcerpt(longText,800)}]})
    transfer('n')`)
  assert.match(draft(overlay), /先核实[\s\S]+不要写入/)
  assert.match(draft(overlay), /不执行未明确的操作/)
  assert.equal(draft(overlay).split('开头').length, 2)
  assert.ok(draft(overlay).length < 24000)
})

test('manual takeover keeps flagged text out of a fresh request and refuses unconfirmed work', () => {
  const { run, posts, overlay } = fixture()
  run(`Object.assign(records[0], { id: 'j', flow: 'team', node: 'n', source: '上游', text: 'old <script>',
    status: 'blocked', canTakeover: true, retryReason: '内容安全', attempt: 2, tool: 'Codex',
    checkpoints:[{at:10,attempt:2,kind:'partial',text:'private fragment'}] })
    transfer('n')`)
  assert.match(overlay.innerHTML, /确认接手并继续/)
  assert.match(overlay.innerHTML, /old &lt;script&gt;/)
  assert.match(draft(overlay), /仅核对已有成果/)
  assert.doesNotMatch(draft(overlay), /old|script|private fragment|prior/)
  const start = posts.length
  run("sheet({note:'new'}); sheet({note:'  ',confirmed:true})")
  assert.equal(posts.length, start)
  run("sheet({note:'new',confirmed:true})")
  assert.deepEqual(posts.at(-1), { op:'pilot', cmd:'takeover', jobId:'j', rev:7, sid:'old',
    status:'blocked', attempt:2, note:'new', confirmed:true })
})

test('desktop liaison shows a scoped request and cannot approve without a fresh human confirmation', () => {
  const { run, posts, overlay } = fixture()
  run(`const desk = {name:'狗腿子',id:'d',to:['n'],lead:false,observeTeam:true,perm:'只读',
      runs:{first:[{sid:'ds'}]}}
    flow().members.push(desk)
    Object.assign(records[0], {status:'blocked',canTakeover:true,attempt:1,
      text:'PRIVATE_PROMPT',error:'PRIVATE_ERROR',retryReason:'内容安全',
      deskFault:{desk:'d', request:true, cause:'模型安全检查拦截', count:2,files:1}})
    offerTakeover('prior')`)
  assert.match(run("deskNotices(flow(),taskOf(),desk)"), /狗腿子.*评委[\s\S]*审核交接/)
  assert.doesNotMatch(run("recoveryPanel(records[0])"), /核对后重试/)
  assert.match(overlay.innerHTML, /2 条进度.*1 条/)
  assert.doesNotMatch(overlay.innerHTML, /PRIVATE|textarea/)
  const start = posts.length
  run("sheet({});revision++;sheet({confirmed:true})")
  assert.equal(posts.length, start)
  run("offerTakeover('prior');sheet({confirmed:true})")
  assert.deepEqual(posts.at(-1),{op:'pilot',cmd:'deskTakeover',jobId:'prior',sid:'old',desk:'d',
    status:'blocked',attempt:1,rev:8,confirmed:true})
  assert.equal(run("records[0].status='stopped';deskNotices(flow(),taskOf(),desk)"),'')
})

test('desktop offers only private pairing when a task has a read-only liaison', () => {
  const { run, overlay } = fixture()
  run(`flow().members.push({name:'狗腿子',id:'d',to:['n'],lead:false,observeTeam:true,perm:'只读'})
    wecom={state:'off'};wecomDialog()`)
  assert.match(overlay.innerHTML,/仅绑定 狗腿子/)
  run("wecom={state:'online',flow:'team',task:'first',paired:true,desk:'d',alerts:true};wecomDialog()")
  assert.match(overlay.innerHTML,/同意接手 编号/)
  assert.doesNotMatch(overlay.innerHTML,/绑定本群|单独提问/)
})

test('after restart the parent links to the missing review instead of replaying the original request', () => {
  const { run, posts } = fixture()
  run(`Object.assign(records[0], {id:'root', flow:'team', node:'parent', status:'stopped', error:'stopped'})
    records.push({id:'j', flow:'team', task:'first', sid:'old', node:'n', chain:'x', status:'stopped', attempt:2})
    restorable = { j:['parent'] }`)
  assert.equal(run("jobState(records[1])[0]"), '可恢复')
  const html = run('failurePanel(records[0],records[0],true)')
  assert.match(html, /新会话接手/)
  assert.doesNotMatch(html, /data-act="retry"/)
  assert.doesNotMatch(run('recoveryPanel(records[1])'), /retryNow/)
  const start = posts.length
  run("offerTakeover('j'); revision++; sheet({note:'new',confirmed:true})")
  assert.equal(posts.length, start)
})

test('right-click acts on the pointed node, confirms impact and only closes matching panes after success', () => {
  const { root, run, posts, overlay } = fixture()
  const popup = {style:{},offsetWidth:204,offsetHeight:160}
  const confirm = {}
  const cancel = {focus() {}}
  overlay.querySelector = s => s === '.mfoot' ? {querySelector:()=>cancel} : confirm
  overlay.querySelectorAll = () => []
  run(`canDeleteNode=true; render=()=>{}
    globalThis.innerWidth=1000; globalThis.innerHeight=760
    member.name='评委<img>'; flow().selected='other'
    flow().tasks.push({id:'shared'},{id:'independent',teamId:'new'})
    flow().members.push({...member,id:'other',lead:false,teamId:undefined})
    store.windows.b={...store.windows.a,node:'other'}
    hw.slots.push({id:'b',screen:0,r:rect})
    const click=(act,k='n')=>action({dataset:{act,k}})`)
  run("document.querySelector = s => s==='.popup' ? root.popup : null")
  root.popup = popup
  let prevented = 0
  const rightClick = () => root.contextmenu({target:{closest:()=>({dataset:{node:'n'}})},
    clientX:995,clientY:759,preventDefault(){prevented++}})
  const count = posts.length
  rightClick()
  assert.equal(prevented,1)
  assert.match(overlay.innerHTML,/评委&lt;img&gt;/)
  assert.match(overlay.innerHTML,/data-act="deleteNode" data-k="n"/)
  assert.equal(popup.style.left,'786px')
  assert.equal(popup.style.top,'590px')
  run("click('deleteNode')")
  assert.match(overlay.innerHTML,/2 个任务/)
  assert.match(overlay.innerHTML,/1 个独立窗口/)
  assert.match(overlay.innerHTML,/没有工头/)
  run("click('close')")
  assert.equal(posts.length,count)
  assert.equal(run("flow().selected"),'other')
  rightClick()
  run("click('deleteNode'); click('confirm')")
  assert.equal(posts.length,count+1)
  assert.deepEqual(posts.at(-1),{op:'pilot',cmd:'deleteNode',flow:'team',task:'first',node:'n',rev:7,confirmed:true})
  assert.equal(run("person('n').name"),'评委<img>')
  run(`const board=copy(store)
    board.flows[0].members.shift()
    board.flows[0].removedNames={n:member.name}
    delete board.windows.a
    sync({data:{kind:'nodeDeleted',board,flow:'team',node:'n',closed:['a'],rev:8}})`)
  assert.deepEqual(posts.filter(p=>p.op==='close'),[{op:'close',id:'a'}])
  assert.equal(run('revision'),8)
  assert.match(run('logs().join("")'),/评委&lt;img&gt;（已删除）/)
  overlay.querySelector=()=>({dataset:{}})
  run("showRecord('prior')")
  assert.match(overlay.innerHTML,/上次提问/)
  assert.doesNotMatch(overlay.innerHTML,/data-act="openRecord"/)
})

test('node deletion is unavailable during team work or handoff, including paused jobs', () => {
  const { run, posts, overlay } = fixture()
  run("canDeleteNode=true; records[0].status='paused'; confirmDeleteNode(flow(),member)")
  assert.match(overlay.innerHTML,/暂时无法删除/)
  run("records[0].status='done'; handoffs=[h]; confirmDeleteNode(flow(),member)")
  assert.doesNotMatch(overlay.innerHTML,/data-act="confirm"/)
  assert.equal(posts.some(p=>p.cmd==='deleteNode'),false)
})

test('access choices keep Codex history, exclude plain document edits and preserve pinned windows', () => {
  const { run, posts } = fixture()
  run(`member.perm='只读'; member.folder='D:/work'; member.docs='new.md'
    canSwitchAccess=true`)
  assert.equal(run("accessPlan(member, 'D:/work', '只读')"), null)
  assert.equal(run("accessPlan(member, 'D:/next', '允许写入').mustStart"), false)
  assert.equal(run("accessPlan(member, 'D:/work', globalAccess).mustStart"), false)
  run(`const plan=accessPlan(member, 'D:/next', '允许写入')
    newAccessSessions(member, 'first', plan.fresh)
    persist(undefined,{node:'n',mode:'keep',confirmed:true})`)
  assert.deepEqual(posts.at(-1).accessChange, {node:'n',mode:'keep',confirmed:true})
  assert.equal(run('current(member).sid'), 'old')
  assert.equal(run('resolve("a").old'), false)
  run("newAccessSessions(member, 'first')")
  assert.equal(run('resolve("a").old'), true)
  assert.equal(run('current(member).note'), '')
})

test('DeepSeek remembers the original write directory across read-only moves and only rotates affected sessions', () => {
  const { run } = fixture()
  run(`canSwitchAccess=true; member.perm='只读'; member.folder='D:/A'
    current(member).tool='DeepSeek'`)
  assert.equal(run("accessPlan(member, 'D:/A', '允许写入').mustStart"), false)
  assert.equal(run("accessPlan(member, 'D:/B', '允许写入').mustStart"), true)
  assert.equal(run("accessPlan(member, 'D:/B', '只读').mustStart"), false)
  assert.equal(run("accessPlan(member, 'D:/B', globalAccess).mustStart"), false)
  run("member.folder='D:/B'; dshRoots={old:'D:/A'}")
  assert.equal(run("accessPlan(member, 'D:/B', '允许写入').mustStart"), true)
  assert.equal(run("accessPlan(member, 'd:/a/', '允许写入').mustStart"), false)
  run(`member.runs.other=[{sid:'kept',tool:'Codex',verified:true}]
    const plan=accessPlan(member, 'D:/B', '允许写入')
    newAccessSessions(member, 'first', plan.fresh)`)
  assert.equal(run('plan.mustStart'), false)
  assert.equal(run('member.runs.other.length'), 1)
  assert.equal(run('current(member).num'), 2)
})

test('node settings confirm a directory change and hold saves while a teammate is working', () => {
  const { run, posts, overlay } = fixture()
  run(`canSwitchAccess=true
    Object.assign(member,{perm:'只读',folder:'D:/A',to:[],tool:'Codex',job:'review'})
    member.runs.empty=[{sid:'unused',tool:'Codex'}]
    const fields = {name:member.name,job:member.job,folder:member.folder,perm:member.perm,docs:'',
                    accessMode:'keep',role:'工头',scope:'跨任务共用',tool:'DeepSeek'}
    const controls=Object.entries(fields).map(([name,value])=>({name,value,options:[{}],dataset:{}}))
    const dom = Object.fromEntries(controls.map(c=>['[name='+c.name+']',c]))
    dom['#docs']=dom['[name=docs]']
    overlay.querySelectorAll=()=>controls
    const query=s=>dom[s]??={querySelector:query,dataset:{},style:{},classList:{add(){}}}
    document.querySelector=overlay.querySelector=query
    render=()=>{}
    configure(member)`)
  assert.match(overlay.innerHTML,/保留原会话与上下文/)
  assert.equal(run("query('#access-choice').hidden"),true)
  run(`const folder=query('[name=folder]'); folder.value='D:/B'; folder.oninput()
    records.push({flow:'team',node:'other',task:'first',status:'waiting'})
    const confirmEdit=()=>action({dataset:{act:'confirm'}})`)
  assert.equal(run("query('#access-choice').hidden"),false)
  assert.equal(run("query('[data-act=confirm]').textContent"),'确认更改并保存')
  const before=posts.length
  run("confirmEdit()")
  assert.equal(posts.length,before)
  assert.equal(run("member.folder"),'D:/A')
  run("records.pop(); confirmEdit()")
  assert.deepEqual(posts.at(-1).accessChange,{node:'n',mode:'keep',confirmed:true})
  assert.equal(run("member.folder"),'D:/B')
  assert.equal(run("current(member).tool"),'Codex')
  assert.equal(run("member.runs.empty[0].tool"),'DeepSeek')
})

test('an older host still archives used sessions when changing full access', () => {
  const { run } = fixture()
  run(`member.perm='只读'; member.to=[]; member.tool='Codex'
    member.runs.unused=[{sid:'empty',tool:'Codex',note:''}]
    switchGlobalAccess(member,globalAccess,'first')
    member.perm=globalAccess`)
  assert.equal(run('resolve("a").old'), true)
  assert.equal(run('resolve("a").r.sid'), 'old')
  assert.equal(run('current(member).note'), '')
  assert.equal(run('member.runs.unused.length'), 1)
  assert.match(run('accessBadge(member)'), /全局读写/)
  assert.equal(run("instantiateTeam({members:[member],withPaths:true},'new')[0].perm"), '只读')
  run(`current(member).note='work'; switchGlobalAccess(member,'只读','first')`)
  assert.equal(run('current(member).num'), 3)
  assert.equal(run('current(member).note'), '')
})

test('a paused pane sends only explicit read-only chat even with an outdated checkbox', () => {
  const { run, posts } = fixture('a')
  run(`flowModes = { team: 'paused' }
    document.querySelector = (s) => s === '#say' ? {value:'discuss'} : {checked:true}
    doSend()`)
  assert.equal(posts.at(-1).cmd, 'send')
  assert.equal(posts.at(-1).auto, false)
  assert.equal(posts.at(-1).chatOnly, true)
  run(`flowModes.team = 'running'; doSend()`)
  assert.equal(posts.at(-1).auto, true)
  assert.equal(posts.at(-1).chatOnly, false)
})

test('a pinned pane chooses for its own task, including only Codex members when requested', () => {
  const { run, posts, overlay } = fixture('a')
  run(`canPickModel = true
    account = {model:'large', effort:'high', models:[
      {model:'large', efforts:['low', 'high']}, {model:'small', efforts:['low'], recommended:'low'},
    ]}
    const f = flow(), task = taskOf()
    f.members.push({ ...member, id:'peer', runs:{'*': [{sid:'p',tool:'Codex'}]} },
      { ...member, id:'deep', runs:{'*': [{sid:'d', tool:'DeepSeek'}]} })
    f.tasks.push({id:'next',name:'Other'})
    f.task = 'next'
    render = () => {}
    chooseModel(member.id)`)
  assert.match(overlay.innerHTML, /本任务中其余 1 位 Codex 成员/)
  assert.match(overlay.innerHTML, /第一次讨论/)
  run("sheet({codexModel:'small',codexEffort:'low',allCodex:true})")
  assert.equal(posts.at(-1).cmd, 'save')
  assert.deepEqual(Object.keys(posts.at(-1).board.flows[0].tasks[0].codexByMember), ['n', 'peer'])
  assert.equal(run('taskChoice(member,task).model'), 'small')
  assert.equal(run('taskChoice(member,taskOf()).model'), 'large')
  assert.equal(run('current(member).sid'), 'old')
  run("chooseModel('n'); sheet({codexModel:'',codexEffort:'',allCodex:true})")
  assert.equal(run('task.codexByMember'), undefined)
  assert.equal(run('taskChoice(member,task).effort'), 'high')
})

test('the model picker respects metadata, effort compatibility, busy turns and archived windows', () => {
  const { run, overlay } = fixture()
  run(`canPickModel = true
    account = {model:'small', effort:'low', models:[{model:'small', efforts:['low']}, {model:'<tag>',efforts:[]}]}
    member.codexEffort = 'low'
    records[0].model = 'previous'
    records[0].flow = 'team'
    records[0].status = 'paused'
    chooseModel('n')`)
  assert.equal(overlay.innerHTML, undefined)
  assert.doesNotMatch(run('modelReadout(member,taskOf(),current(member),true)'), /chooseModel/)
  assert.doesNotMatch(run("modelReadout(member,taskOf(),{tool:'DeepSeek'})"), /chooseModel/)
  run("records[0].status = 'done'; chooseModel('n')")
  assert.match(overlay.innerHTML, /&lt;tag&gt;/)
  assert.doesNotMatch(overlay.innerHTML, /<tag>|value="high"/)
  assert.match(run('modelReadout(member,taskOf(),current(member))'), /下轮 small · low/)
  run("sheet({codexModel:'small',codexEffort:'high'})")
  assert.equal(run('taskOf().codexByMember'), undefined)
})

test('an automatic handoff asks the engine first, while manual mode still offers an editable summary', () => {
  const { run, posts, overlay } = fixture()
  run("transfer('n')")
  assert.match(overlay.innerHTML, /开始对话交接/)
  assert.match(overlay.innerHTML, /手动接手/)
  assert.match(draft(overlay), /上次提问[\s\S]*prior/)
  run("sheet({ tool: 'DeepSeek', note: 'review' })")
  assert.equal(posts.at(-1).cmd, 'handoff')
  assert.equal(posts.at(-1).original, 'a')
  assert.equal(run('current(member).sid'), 'old')
  run("transfer('n', true)")
  assert.match(overlay.innerHTML, /交接摘要 · 可修改/)
  assert.match(overlay.innerHTML, /prior/)
})

test('switching to manual keeps exactly the edited draft and never imports feedback JSON', () => {
  const { run, posts, overlay } = fixture()
  const start = posts.length
  run(`records[0].source='协作回传'
    records[0].text='[{"name":"另一位","reply":"未公开内容"}]'
    transfer('n')`)
  assert.doesNotMatch(draft(overlay), /未公开内容|另一位/)
  overlay.querySelector = (s) => s === '[name=note]' ? { value:'改好的一句话' } : null
  run("transfer('n', true)")
  assert.equal(draft(overlay), '改好的一句话')
  assert.equal(posts.length, start)
})

test('the two panes identify their roles, escape messages and can cancel from either side', () => {
  for (const [wid, role] of [['a', '移交方'], ['b', '接手方']]) {
    const { run, root, posts } = fixture(wid)
    run('handoffEvent(h); render()')
    assert.match(root.innerHTML, new RegExp('评委 · ' + role))
    assert.match(root.innerHTML, /交接中/)
    assert.match(root.innerHTML, /原会话答疑/)
    assert.match(root.innerHTML, /问题 &lt;img&gt;/)
    assert.doesNotMatch(root.innerHTML, /id="say"/)
    run("action({dataset:{act:'cancelHandoff',k:h.id}})")
    assert.equal(posts.at(-1).cmd, 'cancelHandoff')
    assert.equal(posts.at(-1).id, h.id)
  }
})

test('only the main pane pairs, restores and closes windows, including cancellation', () => {
  for (const success of [true, false]) {
    const { run, posts } = fixture()
    run('handoffEvent(h); handoffEvent(h)')
    assert.equal(posts.filter((x) => x.op === 'place').length, 1)
    assert.deepEqual(posts.at(-1).slots.map((x) => x.id), ['a', 'b'])
    assert.equal(run("status(member)[0]"), '交接中')
    if (success) {
      run(`const target = copy(store)
        target.flows[0].members[0].runs['*'].push({ sid: 'candidate', num: 2, tool: 'DeepSeek' })
        target.windows.b = { ...target.windows.a, sid: 'candidate' }
        finishHandoff({ handoff: h, board: target, rev: 8, error: '' })`)
      assert.equal(run("resolve('a').old"), true)
      assert.equal(run("resolve('b').old"), false)
    } else run("finishHandoff({ handoff: h, cancelled: true, error: 'cancelled' })")
    assert.equal(run("current(person('n')).sid"), success ? 'candidate' : 'old')
    assert.deepEqual(posts.at(-2).slots[0].r, rect)
    assert.equal(posts.at(-2).id, success ? 'b' : 'a')
    assert.equal(posts.at(-1).id, success ? 'a' : 'b')
    assert.equal(posts.at(-1).op, 'close')
  }
})
