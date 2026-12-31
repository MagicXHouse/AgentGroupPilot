'use strict'

// Project only reusable configuration. Both saving and applying a template
// allocate fresh IDs, including the endpoints of directed permissions.
// Portable files use team-local indexes in place of machine-specific IDs.
function snapshotTeam(members, withPaths, newId = uid) {
  const ids = new Map(members.map((n, i) => [n.id, newId(i)]))
  return members.map((n) => ({
    id: ids.get(n.id),
    name: n.name,
    tool: n.tool,
    ...(n.codexModel ? { codexModel: n.codexModel } : {}),
    ...(n.codexEffort ? { codexEffort: n.codexEffort } : {}),
    ...(n.deepseekModel ? { deepseekModel: n.deepseekModel } : {}),
    lead: n.lead,
    share: n.share,
    job: n.job,
    color: n.color,
    x: n.x,
    y: n.y,
    to: n.to.filter((id) => id !== n.id && ids.has(id)).map((id) => ids.get(id)),
    ...(withPaths ? { folder: n.folder || '', docs: n.docs || '' } : {}),
  }))
}

function instantiateTeam(template, teamId) {
  if (!template) return []
  return snapshotTeam(template.members, template.withPaths).map((member) => ({
    folder: '',
    docs: '',
    ...member,
    teamId,
    perm: '只读',
    runs: {},
  }))
}

function addTask(f, fields, template) {
  const t = {
    ...fields,
    id: uid(),
    no: 'T-' + String(f.tasks.length + 1).padStart(3, '0'),
    teamId: template ? uid() : taskOf(f).teamId,
  }
  if (template) f.members.push(...instantiateTeam(template, t.teamId))
  f.tasks.unshift(t)
  activateTask(f, t)
}

function templateById(key) {
  return store.teamTemplates?.find((item) => item.id === key)
}

function templateLibrary() {
  const members = membersOf()
  const templates = store.teamTemplates || []
  const list = templates
    .map(
      (item) =>
        `<div class="layoutrow"><div class="grow">
      <strong class="ellipsis">${esc(item.name)}</strong>
      ${narrowTitle(item.members.map((n) => n.name).join('、'), 'fine')}
      <small>${item.members.length} 名成员 · ${item.withPaths ? '含资料路径' : '不含路径'}</small>
    </div>${btn('useTemplate', '新建任务', 'minor compact', item.id)}
    ${ib('exportTemplate', 'download', '导出模板「' + item.name + '」', item.id)}
    ${ib('deleteTemplate', 'trash', '删除模板「' + item.name + '」', item.id)}</div>`,
    )
    .join('')
  dialog(
    '团队模板',
    `<div class="spread"><h3>当前团队 · ${members.length} 名成员</h3>
      ${members.length ? `<div class="row">${btn('exportTeam', icon('download', 15) + '导出', 'button compact')}${btn('saveTemplate', icon('save', 15) + '保存为模板', 'primary compact')}</div>` : '<small>添加成员后可保存</small>'}</div>
      <p class="fine">保存成员配置、工作定位、通信权限和画布位置。新建任务或工作流时都可以套用。</p>
      <div class="rule"></div><h3>我的模板 · ${templates.length}</h3>
      <div class="saved template-list">${list || '<div class="box fine">还没有模板。保存当前团队，下次就能直接用这套分工。</div>'}</div>`,
    btn('importWorkflow', icon('upload', 15) + '导入工作流或模板') + btn('close', '关闭'),
  )
}

function saveTeamTemplate() {
  const members = membersOf()
  if (!members.length) return
  form(
    '保存团队模板',
    field('模板名称', 'name', '', 0, '例如 架构评审组') +
      teamPreview(members) +
      tick('withPaths', '一并保存工作目录和必读资料路径', false) +
      '<small>保存到本机后可导出。套用时所有成员默认只读，使用新会话，不带入旧任务、聊天记录或交接摘要。</small>',
    '保存模板',
    ({ name, withPaths }) => {
      if (!name) return msg('请填写模板名称')
      const templates = (store.teamTemplates ??= [])
      if (templates.some((item) => item.name === name)) return msg('已有同名模板，请换个名称')
      templates.unshift({ id: uid(), name, withPaths, members: snapshotTeam(members, withPaths) })
      persist()
      templateLibrary()
      msg('团队模板已保存')
    },
  )
  $('[name=name]', overlay).focus()
}

function confirmTemplateDelete(key) {
  const template = templateById(key)
  if (!template) return
  dialog(
    '删除团队模板',
    `<p class="bodycopy">确定删除「${esc(template.name)}」吗？已创建的任务、成员和会话都会保留。</p>`,
    btn('templates', '取消', 'ghost') + btn('removeTemplate', '删除模板', 'danger', key),
  )
}

function teamPreview(members) {
  const rows = members
    .map((n) => {
      const peers = members
        .filter((m) => allows(n, m))
        .map((m) => m.name)
        .join('、')
      const contacts = n.lead ? '全体成员' : peers || '仅可回复'
      const model = n.tool === 'Codex' ? [n.codexModel, n.codexEffort].filter(Boolean).join(' · ') : n.deepseekModel
      const paths = [n.folder && '工作目录　' + n.folder, n.docs && '必读资料\n' + n.docs].filter(Boolean)
      return `<div class="row">${av(n, 'sm')}<div class="grow">
        <strong>${esc(n.name)}</strong> <small>${n.lead ? '工头' : '打工仔'} · ${esc(n.tool)} · ${n.share ? '跨任务共用' : '每个任务独立'}</small>
        ${model ? `<div class="fine">模型设置　${esc(model)}</div>` : ''}
        <div class="fine">主动联系对象　${esc(contacts)}</div>
        <details><summary>工作定位${paths.length ? '和资料路径' : ''}</summary><p class="bodycopy">${esc([n.job, ...paths].join('\n\n'))}</p></details>
        </div></div>`
    })
    .join('')
  return `<div class="box team-preview">${rows}</div>`
}

function teamPicker(group, key) {
  const options = (store.teamTemplates || []).map(
    (item) =>
      `<option value="${esc(item.id)}" ${item.id === key ? 'selected' : ''}>${esc(item.name)} · ${item.members.length} 人</option>`,
  )
  return `<label class="field">团队模板<select name="template">
    <option value="">${group ? '空白团队' : '沿用当前团队'}</option>${options.join('')}
    </select></label><div id="team-summary" aria-live="polite"></div>`
}

function initTeamPicker(group) {
  const picker = $('[name=template]', overlay)
  picker.onchange = () => {
    const template = templateById(picker.value)
    const hint = group ? '创建后可在画布添加成员。' : '共用当前成员和连线，按每个成员的会话范围继续工作。'
    $('#team-summary').innerHTML = template
      ? `<p class="fine">创建独立团队，所有成员使用新会话，默认只读。${template.withPaths ? '会沿用模板中的工作目录和必读资料路径。' : '工作目录和必读资料留空。'}</p>` +
        teamPreview(template.members)
      : `<p class="fine">${hint}${store.teamTemplates?.length ? '' : '可在画布的「团队模板」里保存常用分工。'}</p>`
  }
  picker.onchange()
}
