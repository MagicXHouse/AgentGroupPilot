"""Codex settings are resolved for a task and member, never for a window or thread."""


def selection(settings, task, member):
    override = task.get('codexByMember', {}).get(member['id'], {})
    return {key: override.get(key) or member.get(key) or settings.get(key) or ''
            for key in ('codexModel', 'codexEffort')}


def catalog(peer):
    """Return only choices the local CLI exposes in its normal model picker."""
    entries = {}
    params = dict(limit=100, includeHidden=False)
    cursors = set()
    while True:
        page = peer.call('model/list', params)
        for item in page['data']:
            model = item.get('model')
            if item.get('hidden') or not isinstance(model, str) or not model:
                continue
            efforts = [o['reasoningEffort'] for o in item.get('supportedReasoningEfforts', [])
                       if isinstance(o.get('reasoningEffort'), str)]
            default = item.get('defaultReasoningEffort')
            entries[model] = dict(model=model, efforts=efforts, default=bool(item.get('isDefault')),
                                  recommended=default if default in efforts else '')
        cursor = page.get('nextCursor')
        if not cursor or cursor in cursors:
            return list(entries.values())
        cursors.add(cursor)
        params = dict(params, cursor=cursor)


def for_turn(peer, model, effort, resume):
    # Codex can otherwise reuse a previous task's overrides on a shared thread.
    if not resume and not effort:
        return model, ''
    explicit = bool(effort)
    if not model or not effort:
        local = peer.call('config/read', dict(includeLayers=False, excludeOrigins=True))['config']
        model = model or local.get('model') or ''
        effort = effort or local.get('model_reasoning_effort') or ''
    if explicit or not model or not effort:
        choices = catalog(peer)
        if not model:
            model = next((m['model'] for m in choices if m['default']), '')
        choice = next((m for m in choices if m['model'] == model), None)
        if explicit and (not choice or effort not in choice['efforts']):
            raise ValueError('当前 Codex 不支持所选模型或推理强度，未发送。请刷新模型列表并重新选择。')
        if choice and not effort:
            effort = choice['recommended']
        if not model:
            raise ValueError('无法确认本机 Codex 默认模型，未发送。请指定模型后重试。')
    return model, effort
