'use strict'

// The file represents definitions only. References are indexes local to this
// file. Two tasks that shared members must still share them after import.
function portableFile(source, workflow, withPaths) {
  const groups = workflow ? [...new Set(source.tasks.map((t) => t.teamId))] : [null]
  const teams = groups.map((key) => workflow ? membersOf(source, { teamId: key }) : source.members)
  const file = {
    format: 'AgentGroupPilot', version: 1, kind: workflow ? 'workflow' : 'team',
    name: source.name,
    teams: teams.map((members) => snapshotTeam(members, withPaths, (i) => i)),
  }
  if (workflow) {
    // A file may request a desk, but cannot grant access to other sessions.
    teams.forEach((members, i) => members.forEach((n, j) => {
      if (isDesk(n)) file.teams[i][j].requestDesk = true
    }))
    file.goal = source.goal
    file.currentTask = source.tasks.findIndex((t) => t.id === source.task)
    file.tasks = source.tasks.map((t) => {
      const team = groups.indexOf(t.teamId), overrides = []
      teams[team].forEach((n, member) => {
        const choice = t.codexByMember?.[n.id]
        if (choice) overrides.push({ member, codexModel: choice.codexModel, codexEffort: choice.codexEffort })
      })
      return { no: t.no, name: t.name, goal: t.goal, team, overrides }
    })
  }
  return file
}

// Validate the entire file before previewing it. External keys, live sessions,
// permissions and integration settings never enter the board, even on hand edits.
function readPortable(text) {
  let file
  try { file = JSON.parse(text.trim()) } catch { throw Error('无法解析 JSON，请选择完整的导出文件。') }
  function check(ok, reason = '文件中的配置不完整或格式有误。') {
    if (!ok) throw Error(reason)
  }
  function string(value, length = 24000) {
    check(typeof value === 'string' && value.length <= length && !/[\0\uD800-\uDFFF]/u.test(value))
    return value
  }
  function name(value) {
    const result = string(value, 128).trim()
    check(result && !/[\r\n]/.test(result), '工作流、任务和成员需要有效名称。')
    return result
  }
  function model(item) {
    const values = {}
    for (const k of ['codexModel', 'codexEffort', 'deepseekModel']) {
      if (item[k] === undefined || item[k] === '') continue
      values[k] = string(item[k], 256)
      check(!/[\r\n]/.test(values[k]), '模型名称无效。')
    }
    if (values.codexEffort) check(Object.hasOwn(effortNames, values.codexEffort), '推理强度无效。')
    return values
  }
  const index = (i, list) => Number.isInteger(i) && i >= 0 && i < list.length
  check(file?.format === 'AgentGroupPilot', '请选择 AgentGroupPilot 导出的工作流或团队模板。')
  check(file.version === 1, '暂不支持此文件版本，请核对两台机器的应用版本。')
  check(['workflow', 'team'].includes(file.kind))
  check(Array.isArray(file.teams) && file.teams.length && file.teams.length <= 500)
  const result = { name: name(file.name), kind: file.kind, withPaths: false }
  result.teams = file.teams.map((team) => {
    check(Array.isArray(team) && team.length <= 100, '每支团队最多导入 100 名成员。')
    const names = new Set()
    return team.map((n, i) => {
      check(n?.id === i && ['Codex', 'DeepSeek'].includes(n.tool), '成员编号或工具无效。')
      check(typeof n.lead === 'boolean' && typeof n.share === 'boolean')
      check(Array.isArray(n.to) && n.to.every((j) => j !== i && index(j, team)) &&
        new Set(n.to).size === n.to.length, '团队中存在无效或重复的通信连线。')
      const member = {
        id: i, name: name(n.name), job: string(n.job), tool: n.tool, ...model(n),
        lead: n.lead, share: n.share, to: n.to,
        color: typeof n.color === 'string' && Object.hasOwn(themes, n.color) ? n.color : 'generic',
        folder: string(n.folder === undefined ? '' : n.folder, 1024),
        docs: string(n.docs === undefined ? '' : n.docs, 256 * 1024),
      }
      if (file.kind === 'workflow' && !member.lead && n.requestDesk === true) {
        check(member.to.length === 1 && team[member.to[0]]?.lead === true,
          '只读联络员只能指定一位工头作为传话对象。')
        member.requestDesk = true
      }
      check(!names.has(member.name), '同一团队里有重名成员。')
      names.add(member.name)
      if (member.folder || member.docs) result.withPaths = true
      for (const k of ['x', 'y']) {
        if (n[k] === undefined) continue
        check(Number.isFinite(n[k]) && n[k] >= 0 && n[k] <= 1, '成员的画布位置无效。')
        member[k] = n[k]
      }
      return member
    })
  })
  if (file.kind === 'team') {
    check(result.teams.length === 1 && result.teams[0].length, '模板应包含一支非空团队。')
    return result
  }
  result.goal = string(file.goal)
  check(Array.isArray(file.tasks) && file.tasks.length <= 500 && index(file.currentTask, file.tasks),
    '请检查任务数量和当前任务，最多可导入 500 个任务。')
  result.currentTask = file.currentTask
  result.tasks = file.tasks.map((t) => {
    check(index(t?.team, result.teams) && Array.isArray(t.overrides), '任务没有对应的团队或模型配置。')
    check(/^T-[0-9]+$/.test(string(t.no, 32)), '任务编号无效。')
    const seen = new Set()
    const overrides = t.overrides.map((o) => {
      check(index(o?.member, result.teams[t.team]) && !seen.has(o.member), '任务中的成员引用无效。')
      seen.add(o.member)
      const { codexModel, codexEffort } = model(o)
      return { member: o.member, codexModel, codexEffort }
    })
    return { no: t.no, name: name(t.name), goal: string(t.goal), team: t.team, overrides }
  })
  check(new Set(result.tasks.map((t) => t.team)).size === result.teams.length, '存在未关联任务的团队。')
  return result
}

function createPortableCopy(file, name, withPaths, allowDesk = false) {
  if (file.kind === 'team') {
    return { id: uid(), name, withPaths, members: snapshotTeam(file.teams[0], withPaths) }
  }
  const groups = file.teams.map(() => uid())
  const teams = file.teams.map((members, i) => instantiateTeam({ members, withPaths }, groups[i]))
  if (allowDesk === true) file.teams.forEach((members, i) => members.forEach((n, j) => {
    if (n.requestDesk && !n.lead) teams[i][j].observeTeam = true
  }))
  const tasks = file.tasks.map(({ no, name, goal, team, overrides }) => {
    const t = { id: uid(), no, name, goal, teamId: groups[team] }
    if (overrides.length) {
      t.codexByMember = {}
      for (const { member, ...choice } of overrides) t.codexByMember[teams[team][member].id] = choice
    }
    return t
  })
  return { key: uid(), name, goal: file.goal, task: tasks[file.currentTask].id, tasks, members: teams.flat() }
}

function portableDialog(action, key) {
  if (!home || !hw.workflowFiles) return msg('请在当前工作结束后重启新版应用，再从主画布导入或导出。')
  if (action === 'importWorkflow') {
    if (view === 'menu') dismissModal()
    return post(action)
  }
  const workflow = action === 'exportWorkflow'
  const source = workflow ? flow() : action === 'exportTemplate' ? templateById(key) :
    { name: taskOf().name, members: membersOf() }
  if (!source) return msg('未找到要导出的工作流或模板')
  const paths = source.members.some((m) => m.folder || m.docs)
  const summary = workflow ? source.tasks.length + ' 项任务 · ' + new Set(source.tasks.map((t) => t.teamId)).size + ' 支团队 · ' : ''
  form(
    workflow ? '导出当前工作流' : '导出团队模板',
    field(workflow ? '工作流名称' : '模板名称', 'name', source.name) +
      `<div class="box"><strong>${summary}${source.members.length} 名成员</strong>
      <p class="fine">${workflow ? '包含工作流和任务目标、团队分配、' : '仅包含'}成员配置、工作定位、通信连线和画布位置。</p></div>` +
      (source.studio || source.liaison ? '<p class="fine">导入后将作为普通工作流使用。制片和联络台功能需要在新机器上单独配置。</p>' : '') +
      (paths ? tick('withPaths', '附带工作目录和必读资料路径（仅路径，不复制文件）', false) : '') +
      '<p class="fine">JSON 文件为明文，分享前请检查文字中的私密信息。不会导出聊天、账号、本机授权、企微绑定或自动化设置。</p>',
    '选择保存位置',
    ({ name, withPaths }) => {
      if (!name) return msg('请填写名称')
      try {
        const file = portableFile(source, workflow, !!withPaths)
        file.name = name
        const contents = JSON.stringify(file, null, 2)
        readPortable(contents) // Never offer a file this version cannot import.
        post('exportWorkflow', { caption: name, contents })
      } catch (err) { msg('导出失败　' + err.message) }
    },
  )
}

function portablePreview(file) {
  if (file.kind === 'team') return teamPreview(file.teams[0])
  const tasks = file.tasks.map((t, i) => {
    const choices = t.overrides.map((o) => [file.teams[t.team][o.member].name, o.codexModel, o.codexEffort]
      .filter(Boolean).join(' · '))
    return `<details><summary>${esc(t.name)} · 团队 ${t.team + 1}${i === file.currentTask ? ' · 当前' : ''}</summary>
      <p class="bodycopy">${esc([t.goal, ...choices].join('\n'))}</p></details>`
  })
  const teams = file.teams.map((members, i) => `<details><summary>团队 ${i + 1} · ${members.length} 名成员</summary>
    ${members.length ? teamPreview(members) : '<small>空白团队</small>'}</details>`)
  return `<div class="box portable-preview"><strong>${tasks.length} 项任务 · ${teams.length} 支团队</strong>
    <p class="bodycopy">${esc(file.goal)}</p>${tasks.join('')}<div class="rule"></div>${teams.join('')}</div>`
}

let pendingImport = null

function receiveWorkflowFile(packet) {
  if (packet.error) return msg(packet.error)
  if (packet.op === 'exportWorkflow') {
    if (view === '导出当前工作流' || view === '导出团队模板') dismissModal()
    return msg('已导出，可在另一台电脑上导入此文件')
  }
  let file
  try { file = readPortable(packet.contents) } catch (err) { return msg(err.message) }
  const workflow = file.kind === 'workflow'
  const desks = file.teams.flat().filter((n) => n.requestDesk)
  const exists = (name) => (workflow ? store.flows : store.teamTemplates || []).some((item) => item.name === name)
  // Respect the input's UTF-16 maxlength without splitting an emoji.
  const base = (limit) => file.name.slice(0, limit).replace(/[\uD800-\uDBFF]$/, '').trimEnd()
  let name = base(32)
  for (let i = 2; exists(name); i++) {
    const suffix = '（' + i + '）'
    name = base(32 - suffix.length) + suffix
  }
  form(
    workflow ? '导入工作流' : '导入团队模板',
    field(workflow ? '新工作流名称' : '新模板名称', 'name', name) +
      '<p class="fine">请先核对来源、目标和工作定位。成员使用全新会话，默认只读，导入后不会自动执行任务。</p>' +
      portablePreview(file) +
      (desks.length ? tick('allowDesk', '启用只读联络员（' + desks.map((n) => n.name).join('、') +
        '），允许将本任务成员状态和最近答复摘要交给联络员的模型，且仅向指定工头传话', false) : '') +
      (file.withPaths ? tick('withPaths', '我已核对本机路径，保留工作目录和必读资料路径', false) +
        '<small>默认清空路径。保留后，必读文件可能在发送消息时交给模型。</small>' :
        '<small>文件不含目录和资料路径，可在成员配置里补充。</small>'),
    workflow ? '新建工作流' : '加入团队模板',
    ({ name, withPaths, allowDesk }) => {
      if (!name || exists(name)) return msg('请填写未使用的名称')
      const item = createPortableCopy(file, name, file.withPaths && !!withPaths, allowDesk)
      if (workflow) {
        store.flows.push(item)
        store.work = item.key
        editing = false
        connect = ''
      } else (store.teamTemplates ??= []).unshift(item)
      pendingImport = { rev: revision + 1, workflow, key: workflow ? item.key : item.id }
      dismissModal()
      save()
    },
  )
}

function confirmPortableSave(packet) {
  if (!pendingImport || packet.rev < pendingImport.rev) return
  const { workflow, key } = pendingImport
  pendingImport = null
  if (workflow && packet.board.flows.some((f) => f.key === key)) msg('已导入工作流，可在成员配置中核对目录和权限')
  if (!workflow && packet.board.teamTemplates?.some((t) => t.id === key)) msg('模板已导入，新建任务或工作流时可直接选择')
}
