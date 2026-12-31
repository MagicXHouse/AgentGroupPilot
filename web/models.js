'use strict'

let canPickModel = false
const modelEntry = (model) => account.models?.find((entry) => entry.model === model)
const localCodex = () => ({
  model: account.model || '',
  effort: account.effort || modelEntry(account.model)?.recommended || '',
})
const withCodex = (base, source) => ({
  model: source?.codexModel || base.model,
  effort: source?.codexEffort || base.effort,
})
const nodeDefaults = () => withCodex(localCodex(), store.settings)
const memberDefaults = (n) => withCodex(nodeDefaults(), n)
const taskChoice = (n, t) => withCodex(memberDefaults(n), t.codexByMember?.[n.id])
const effortNames = { none: '关闭', minimal: '最小', low: '低', medium: '中', high: '高', xhigh: '超高',
  max: '最大', ultra: '超强', persistent: '持续' }
const effortLabel = (v) => Object.hasOwn(effortNames, v) ? effortNames[v] + ' · ' + v : v
const choiceLabel = (choice) => choice.model ? modelName(choice) : choice.effort || '跟随本机设置'

function optionHtml(value, label, selected) {
  return `<option value="${esc(value)}" ${selected === value ? 'selected' : ''}>${esc(label)}</option>`
}
function effortOptions(model, value, inherit) {
  const entry = modelEntry(model)
  const values = entry?.efforts || []
  return optionHtml('', inherit, value) +
    (value && !values.includes(value) ? optionHtml(value, value + ' · 待核对', value) : '') +
    values.map((e) => optionHtml(e, effortLabel(e) + (entry.recommended === e ? '（模型默认）' : ''), value)).join('')
}
function modelFields(scope, value) {
  const model = value?.codexModel || '', effort = value?.codexEffort || ''
  const models = account.models || []
  const local = scope === '本机'
  const parent = local ? localCodex() : scope === '运行设置' ? nodeDefaults() : memberDefaults(value.member)
  const inherit = '跟随' + scope
  const options = models.map((m) => optionHtml(m.model, modelName(m), model)).join('')
  const picker = local
    ? `<input name="codexModel" value="${esc(model)}" placeholder="留空跟随本机" list="codex-model-list" maxlength="256">
       <datalist id="codex-model-list">${options}</datalist>`
    : `<select name="codexModel">${optionHtml('', inherit, model)}
       ${model && !modelEntry(model) ? optionHtml(model, model + ' · 待核对', model) : ''}${options}</select>`
  return `<div id="model-fields" data-scope="${scope}" data-member="${esc(value?.member?.id)}">
    <div class="two">
      <label class="field">Codex 模型${picker}</label>
      <label class="field">推理强度<select name="codexEffort">${effortOptions(model || parent.model, effort, inherit)}</select></label>
    </div>
    <div class="spread"><small>${scope} · ${esc(choiceLabel(parent))}</small>
      ${btn('refreshAccount', account.pending ? '读取中…' : '刷新模型', 'textlink compact')}</div>
    ${models.length || account.pending ? '' : '<small>暂未读到可用模型，请检查 Codex 路径和登录后刷新。</small>'}
  </div>`
}

// Refresh only the model controls. Leave unsaved form fields and chat drafts alone.
function refreshModelFields(changed = false) {
  const box = $('#model-fields', overlay)
  if (!box) return
  const { scope, member } = box.dataset
  const n = member ? getContext(member)?.n : null
  const model = $('[name=codexModel]', box).value.trim()
  const effort = $('[name=codexEffort]', box)
  if (changed) {
    const parent = scope === '本机' ? localCodex() : n ? memberDefaults(n) : nodeDefaults()
    effort.innerHTML = effortOptions(model || parent.model, modelEntry(model)?.recommended || '', '跟随' + scope)
  } else if (!account.pending && (!box.contains(document.activeElement) || document.activeElement.dataset.act === 'refreshAccount')) {
    const hidden = box.hidden
    box.outerHTML = modelFields(scope, { codexModel: model, codexEffort: effort.value, member: n })
    $('#model-fields', overlay).hidden = hidden
  }
}
function validChoice(parent, values) {
  const { model, effort } = withCodex(parent, values)
  const entry = modelEntry(model)
  if (effort && entry && !entry.efforts.includes(effort)) {
    msg(modelName(entry) + ' 不支持 ' + effort + '，请选择其他推理强度')
    return false
  }
  return true
}
function readoutText(n, t, r, old) {
  if (!canPickModel || r.tool !== 'Codex' || old) return sessionModel(r, n)
  const choice = taskChoice(n, t)
  const last = sessionJobs(r, t.id).findLast((j) => j.model)
  if (last && busy(last)) return modelName(last)
  if (!choice.model && !choice.effort && last) return '上轮 ' + modelName(last)
  const changed = last && (choice.model !== last.model || choice.effort !== last.effort)
  return (changed ? '下轮 ' : '') + choiceLabel(choice)
}
function modelReadout(n, t, r, old = false) {
  const label = readoutText(n, t, r, old)
  const value = `<span id="session-model" class="ellipsis" title="${esc(label)}">${esc(label)}</span>`
  if (!canPickModel || r.tool !== 'Codex' || old) return value
  return btn('chooseModel', value + icon('down', 13), 'model-switch', n.id, '切换本任务的模型和推理强度')
}
function setTaskChoices(t, members, values) {
  const { codexModel, codexEffort } = values
  const choices = { ...t.codexByMember }
  for (const member of members) {
    if (codexModel || codexEffort) choices[member.id] = { codexModel, codexEffort }
    else delete choices[member.id]
  }
  if (Object.keys(choices).length) t.codexByMember = choices
  else delete t.codexByMember
}
function chooseModel(k) {
  const c = getContext(k)
  if (!canPickModel || !c || c.old || c.r.tool !== 'Codex') return
  const { n, f, t, r } = c
  const blocked = () => records.some((j) => j.flow === f.key && j.task === t.id && busy(j)) ||
    handoffs?.some((h) => h.flow === f.key && h.task === t.id)
  if (blocked()) return msg('本任务仍在协作或交接，请等结束后再切换模型')
  const team = membersOf(f, t).filter((m) => current(m, t.id).tool === 'Codex')
  const last = sessionJobs(r, t.id).findLast((j) => j.model)
  form('切换模型 · ' + n.name,
    `<div class="box">${kv('当前任务', t.name)}${kv('当前配置', choiceLabel(taskChoice(n, t)))}
      ${last ? kv('上次使用', modelName(last)) : ''}</div>
     ${modelFields('成员', { ...t.codexByMember?.[n.id], member: n })}
     ${team.length > 1 ? tick('allCodex', '同步修改本任务中其余 ' + (team.length - 1) + ' 位 Codex 成员', false) : ''}
     <small>只影响本任务的后续对话、派工和交接。保留原会话和历史。两项都选「跟随成员」可恢复各自默认值。</small>`,
    '保存到本任务',
    (values) => {
      if (blocked()) return msg('请等本任务结束协作或交接后再保存')
      if (getContext(k)?.t !== t) return msg('任务已变化，请重新打开模型设置')
      const targets = values.allCodex ? team : [n]
      if (!targets.every((member) => validChoice(memberDefaults(member), values))) return
      setTaskChoices(t, targets, values)
      dismissModal()
      save()
    },
  )
}
