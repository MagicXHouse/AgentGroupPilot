'use strict'

// The bridge is intentionally separate from the serializable board and templates.
let wecom = null
let codeTimer

function wecomLabel() {
  const labels = {
    off: '未连接', connecting: '连接中', retry: '重连中', error: '连接异常',
    paused: '已暂停', warning: '请检查', online: wecom?.paired ? '已配对' : '待配对',
  }
  return labels[wecom?.state] || '设置'
}

function updateWecom(value) {
  wecom = value
  clearTimeout(codeTimer)
  if (wecom?.code) {
    codeTimer = setTimeout(() => {
      wecom.code = ''
      if (view === '企业微信') wecomDialog()
    }, 1000 * wecom.remaining)
  }
  const status = $('#wecom-state')
  if (status) {
    status.textContent = wecomLabel()
    status.classList.toggle('on', wecom?.state === 'online' && !!wecom.paired)
  }
  if (view === '企业微信') wecomDialog()
}

function wecomDialog() {
  if (!wecom) return msg('请重启 AgentGroupPilot 后连接企业微信')
  const w = wecom
  const f = w.flow ? flow(w.flow) : flow()
  const t = f && taskOf(f, w.task || f.liaison?.task || f.task)
  const members = t ? membersOf(f, t) : []
  const desk = t && taskDesk(f, t)
  const scope = t
    ? `<div class="box"><strong>${esc(f.name)} · ${esc(t.no)}</strong><span>${esc(t.name)}</span>
       <small>${members.map(m => esc(m.name)).join('、')} · 切换画布不改变绑定</small></div>`
    : '<div class="err">绑定的任务已不可用，请解除绑定。</div>'
  const control = (action, label, cls = 'button') => btn('wecomAction', label, cls, action)
  const close = btn('close', '关闭', 'ghost')
  if (!w.flow && w.state !== 'error') {
    const valid = members.filter(m => m.lead).length === 1
    dialog('企业微信', `<div class="fine">将当前任务接到一个专用智能机器人。请先在企微确认当前企业。</div>
      ${scope}
      ${desk ? `<div class="box">仅绑定 ${esc(desk.name)}，只接收配对人私聊。查进度不会叫醒同事，明确转达可让指定工头派工。安全拦截后的接手需要本人确认。</div>` : ''}
      ${valid ? '' : '<div class="err">团队需要有且仅有一位工头。</div>'}
      <div class="fine">在工作台打开「智能机器人」，手动创建，选择 API 模式 → 使用长连接。保存后填入下方两项。</div>
      <label class="field">Bot ID<input name="bot" autocomplete="off" maxlength="256" placeholder="专用机器人的 Bot ID"></label>
      <label class="field">Secret<input name="secret" type="password" maxlength="1024" autocomplete="new-password" placeholder="长连接专用密钥"></label>
      ${desk ? '' : tick('notify', '将本任务电脑端的待回复问题私发给我', true)}
      ${tick('alerts', '私聊通知任务异常与恢复（不调用模型）', true)}
      <small>凭据由当前 Windows 账户加密保存在本机。配对人可使用上述成员的目录权限和模型额度。不要复用已连接其他服务的机器人。</small>`,
      close + (valid ? control('connect', '连接并配对', 'primary') : ''), 'wecom-dialog')
    return
  }
  const online = ['online', 'warning'].includes(w.state)
  let content = scope + `<div class="row"><span class="status ${online ? 'ok' : 'warn'}">${wecomLabel()}</span><span class="fine">${esc(w.detail)}</span></div>`
  if (w.studio && flow(w.studio))
    content += `<div class="box"><strong>${esc(flow(w.studio).name)} · 仅配对人私聊</strong>
      <span>发送「制片 帮助」或「制片 做一期视频」。未加前缀的消息仍然发给原团队。</span></div>`
  if (online && !w.paired)
    content += `<div class="box"><strong>在企微里私聊机器人，发送下面一行</strong>
      <div class="wecom-code">${w.code ? '配对 ' + esc(w.code) : '配对码已过期'}</div>
      <div class="spread"><small>10 分钟有效，请勿转发或发到群里。</small>${control('code', '换一个码', 'textlink')}</div></div>`
  if (w.paired && w.desk)
    content += `<div class="box"><strong>${esc(desk?.name || '请核对联络员')} · 仅配对人私聊</strong>
      <span>直接问进度，或发「转告工头姓名，具体要求」。发「待交接」查看申请并获取新编号。</span>
      <small>回复「同意接手 编号」只批准此次新会话盘点，不重发被拦截的请求。</small></div>`
  else if (w.paired && w.liaison && f?.foreman && f.foreman === f.liaison?.node)
    content += `<div class="box"><strong>狗腿子 · 制片工头 · 仅配对人私聊</strong>
      <span>直接聊就行。「他们按我说的改了吗？」查窗口记录，没人会被打断。</span>
      <small>「找个懂剪辑的看看前三秒」由工头选人。也可以点名多人，工头分头交代，再整理意见和分歧。</small>
      <div class="fine">成员只做调研、分析和提方案。实际改片先和你核对，再交总导演。沿用预算和剧本、成片两次审核。</div>
      <div class="fine">想看片、分镜或封面，直接问就行。发「帮助」看例子。</div>
      <div class="spread"><span>导演回报与新版送审预览</span>${control('notify', w.notify ? '关闭推送' : '开启推送', 'textlink')}</div></div>`
  else if (w.paired && w.liaison)
    content += `<div class="box"><strong>狗腿子 · 独立联络员 · 仅配对人私聊</strong>
      <span>直接问「目前整体进度如何」或「编剧在干嘛」。查询读取当前会话记录，不会叫醒制作组。</span>
      <small>直接说想法即可。狗腿子会判断由谁回答，拿不准先问你。要明确联系总导演，可发「传话 第一期准备讲什么？」</small></div>
      <div class="fine">「评委上次怎么说」「审核状态」只查记录。「帮我问问逻辑评委，人物动机合理吗？」单独问本人，只读答复不算审核。</div>
      <div class="fine">可查「工作日志」「预算」「待审批」。发「传话 做一期视频」先核对预算，发「传话 确认开工」才制作。</div>
      <div class="fine">手机私聊「看看人物形象」「看看分镜」「看看目前的画面」「看封面」「看成片」「看送审包」，无需传话。发「帮助」查看示例。</div>
      <div class="spread"><span>总导演转达、请示及新版送审预览</span>${control('notify', w.notify ? '关闭推送' : '开启推送', 'textlink')}</div>`
  else if (w.paired)
    content += `<div class="box"><strong>已绑定一个企微账号 · ${w.grouped ? '已绑定一个群' : '仅私聊'}</strong>
      ${w.grouped ? control('ungroup', '解除群绑定', 'textlink') : '<span>如需群聊，在个人团队内部群添加机器人，由配对人 @机器人 发送「绑定本群」。</span>'}
      <small>仅接收配对人的指令。群内提问的答复群成员可见，待决定事项只发私聊。</small></div>
      <div class="fine">私聊查进展不调用模型。发「团队看板」「进度 成员名」「工作日志」或「今日战报」。</div>
      <div class="fine">私聊直接问工头，有待决定的问题也能接着问。只有一项等你决定时发「拍板 你的意见」，多项发「待审批」选一项。</div>
      <div class="fine">单独提问发「成员名，问题」。支持「帮助」「进度」「查看余额」「停止协作」。</div>
      <div class="spread"><span>电脑端待回复私聊推送</span>${control('notify', w.notify ? '关闭推送' : '开启推送', 'textlink')}</div>`
  if (w.paired)
    content += `<div class="box"><div class="spread"><strong>异常报警 · 仅配对人私聊</strong>
      ${control('alerts', w.alerts ? '关闭报警' : '开启报警', 'textlink')}</div>
      <small>仅限绑定团队。等待重试、卡住、失败和恢复时发送，不调用模型，不附原始报错或对话。</small>
      ${w.alerts && online ? control('testAlert', '测试报警') : ''}</div>`
  content += '<small>保持电脑开机、联网并打开主画布。暂停连接不会停止已经派出的任务。</small>'
  const toggle = !w.flow ? '' : !w.enabled || w.state === 'error'
    ? control('resume', '重新连接', 'primary') : control('pause', '暂停连接')
  dialog('企业微信', content, control('forget', '解除绑定', 'ghost') + toggle + close, 'wecom-dialog')
}

function wecomAction(action) {
  if (action === 'forget') {
    dialog('解除企业微信绑定', '本机将移除机器人凭据和配对记录。企微里的机器人、已发送的消息和本地工作流都会保留。',
      btn('wecom', '返回', 'ghost') + btn('wecomAction', '确认解除', 'button', 'clear'))
    return
  }
  if (action === 'connect') {
    const { bot, secret, notify, alerts } = readInputs()
    if (!bot || !secret) return msg('请填写 Bot ID 和 Secret')
    $('[name=secret]', overlay).value = ''
    const desk = taskDesk(flow(), taskOf())
    command('wecom', { action, flow: flow().key, task: flow().task, bot, secret, notify, alerts,
      ...(desk ? { desk: desk.id } : {}) })
    return
  }
  if (action === 'clear') dismissModal()
  command('wecom', { action, notify: !wecom.notify, alerts: !wecom.alerts })
}
