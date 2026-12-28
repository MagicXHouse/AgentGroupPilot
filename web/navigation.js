'use strict'

// Derive previews and search results from the visible conversation only.
// In particular, a final answer can belong to a private feedback job.
function turnSnippet(text, query, length) {
  const index = query ? text.toLowerCase().indexOf(query.toLowerCase()) : -1
  const start = Math.max(0, index - 22)
  const end = Math.max(start + length, index + query.length + 12)
  const body =
    index < 0
      ? esc(text.slice(start, end))
      : esc(text.slice(start, index)) +
        '<mark>' +
        esc(text.slice(index, index + query.length)) +
        '</mark>' +
        esc(text.slice(index + query.length, end))
  return (start ? '…' : '') + body + (end < text.length ? '…' : '')
}

const turnNav = (() => {
  let rows = [],
    log,
    rail,
    ticks,
    card,
    observer,
    current = -1,
    pinnedPosition
  const clean = (el) => el?.innerText.replace(/\s+/g, ' ').trim() || ''

  function contents(row) {
    const reply = row.el.nextElementSibling
    return {
      title: clean($('.bubble, .prose', row.el)) || row.request.source,
      body: clean($('.prose', reply)) || clean($('.failed-message, .err, .fine', reply)) || '等待回复…',
    }
  }

  function bookmarkButton(row) {
    const saved = !!row.request.bookmarked,
      label = saved ? '取消书签' : '添加书签'
    return `<button type="button" class="ico turn-bookmark" data-bookmark="${row.index}" aria-pressed="${saved}" title="${label}" aria-label="${label}">${icon('bookmark', 16)}</button>`
  }

  function summary(row, query = '') {
    const { title, body } = contents(row)
    return `<div class="turn-entry"><button type="button" class="turn-go" data-jump="${row.index}">
      <small>第 ${row.index + 1} 轮　·　${stamp(row.request)}</small>
      <strong>${turnSnippet(title, query, 90)}</strong><span>${turnSnippet(body, query, 120)}</span>
      </button>${bookmarkButton(row)}</div>`
  }

  function closePreview() {
    if (card) card.hidden = true
  }
  function preview(index) {
    const row = rows[index]
    if (!row) return
    card.innerHTML = summary(row)
    card.hidden = false
    const y = row.tick.getBoundingClientRect().top - rail.getBoundingClientRect().top
    card.style.top =
      clamp(y + 7 - card.offsetHeight / 2, 0, Math.max(0, rail.clientHeight - card.offsetHeight)) + 'px'
  }
  function refreshBookmarks(jobId) {
    const row = rows.find((row) => row.request.id === jobId)
    if (!row) return
    row.tick.classList.toggle('saved', !!row.request.bookmarked)
    if ($('#only-saved')?.checked) results()
    for (const button of $$(`[data-bookmark="${row.index}"]`)) {
      button.setAttribute('aria-pressed', String(row.request.bookmarked))
      button.title = row.request.bookmarked ? '取消书签' : '添加书签'
      button.setAttribute('aria-label', button.title)
    }
  }

  function select(index) {
    const old = rows[current]?.tick
    if (old) {
      old.removeAttribute('aria-current')
      old.tabIndex = -1
    }
    current = index
    const tick = rows[index].tick
    tick.tabIndex = 0
    tick.setAttribute('aria-current', 'location')
    if (!ticks.matches(':hover')) {
      const y = tick.offsetTop - ticks.scrollTop
      if (y < 0 || y + tick.offsetHeight > ticks.clientHeight)
        ticks.scrollTop = tick.offsetTop - ticks.clientHeight / 2
    }
  }
  function follow() {
    if (!rows.length || !log.isConnected || log.scrollTop === pinnedPosition) return
    pinnedPosition = undefined
    const bottom = log.scrollHeight - log.clientHeight - log.scrollTop < 2
    let lo = 0,
      hi = rows.length
    const line = log.scrollTop + Math.min(90, log.clientHeight * 0.24)
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1
      if (rows[mid].el.offsetTop <= line) lo = mid
      else hi = mid
    }
    const index = bottom ? rows.length - 1 : lo
    if (index !== current) select(index)
  }

  function jump(index) {
    const row = rows[index]
    if (!row) return
    const query = $('#turn-query')?.value.trim().toLowerCase()
    if ($('#turn-query')) dismissModal()
    closePreview()
    let target = $('.bubble,.prose', row.el)
    let top = row.el.offsetTop - 14
    if (query && !clean(target).toLowerCase().includes(query)) {
      const answer = row.el.nextElementSibling
      const hit = $$('h1,h2,h3,h4,h5,h6,p,li,pre,td,th,.failed-message,.err', answer).find((el) =>
        clean(el).toLowerCase().includes(query),
      )
      if (hit) {
        target = hit
        top = log.scrollTop + hit.getBoundingClientRect().top - log.getBoundingClientRect().top - 32
      }
    }
    log.scrollTop = top
    pinnedPosition = log.scrollTop
    select(index)
    target?.animate([{ backgroundColor: '#e3e0ff' }, {}], { duration: 1250 })
  }

  function activate(e) {
    const bookmark = e.target.closest('[data-bookmark]')
    if (bookmark) {
      const row = rows[Number(bookmark.dataset.bookmark)]
      if (!canBookmark) return msg('重启 AgentGroupPilot 后可保存书签')
      command('bookmark', { jobId: row.request.id, value: !row.request.bookmarked })
      return
    }
    const button = e.target.closest('[data-jump]')
    if (button) jump(Number(button.dataset.jump))
  }

  function results() {
    const query = $('#turn-query').value.trim()
    const list = $('#turn-results')
    const onlySaved = $('#only-saved').checked
    const found = rows.filter((row) => {
      if (onlySaved && !row.request.bookmarked) return false
      if (!query) return true
      const { title, body } = contents(row)
      return [title, body].some((s) => s.toLowerCase().includes(query.toLowerCase()))
    })
    list.innerHTML =
      found.map((row) => summary(row, query)).join('') ||
      `<div class="fine">${onlySaved && !query ? '还没有书签，点击对话旁的书签图标即可标记。' : '当前对话中没有匹配项'}</div>`
    $('#turn-count').textContent = found.length + ' / ' + rows.length
    const initial = found.findIndex((row) => row.index === current)
    const active = $$('.turn-entry', list)[query || initial < 0 ? 0 : initial]
    if (active) {
      active.classList.add('chosen')
      active.scrollIntoView({ block: 'nearest' })
    }
  }

  function search() {
    if (!rows.length) return msg('当前会话还没有对话')
    closePreview()
    if ($('#turn-query')) return $('#turn-query').select()
    dialog(
      '定位对话',
      `<label class="field"><input id="turn-query" type="search" aria-label="搜索提问和回复" placeholder="搜索提问和回复" autocomplete="off"></label>
      <div class="spread"><label class="chk"><input id="only-saved" type="checkbox">只看书签</label><small id="turn-count" aria-live="polite"></small></div>
      <div id="turn-results"></div>`,
      '',
      'turn-dialog',
    )
    const input = $('#turn-query'),
      list = $('#turn-results')
    list.onclick = activate
    input.oninput = results
    $('#only-saved').onchange = results
    input.onkeydown = (e) => {
      if (e.isComposing || !['ArrowDown', 'ArrowUp', 'Enter'].includes(e.key)) return
      e.preventDefault()
      const chosen = $('.chosen', list)
      if (!chosen) return
      if (e.key === 'Enter') return $('[data-jump]', chosen).click()
      const next = e.key === 'ArrowDown' ? chosen.nextElementSibling : chosen.previousElementSibling
      if (next) {
        chosen.classList.remove('chosen')
        next.classList.add('chosen')
        next.scrollIntoView({ block: 'nearest' })
      }
    }
    results()
    input.focus()
  }

  function mount(container, turns) {
    observer?.disconnect()
    const previous = rows[current]?.request.id
    const hovered =
      card && !card.hidden ? rows[Number($('[data-jump]', card).dataset.jump)]?.request.id : null
    current = -1
    rows = []
    log = container
    card = null
    if (!turns.length) return
    rail = document.createElement('nav')
    rail.className = 'turn-nav'
    rail.setAttribute('aria-label', '对话导航')
    rail.innerHTML = `<button type="button" class="ico find-turn" aria-label="定位对话" title="定位对话 (Ctrl+F)">${icon('search', 16)}</button>
      <div class="turn-ticks"></div>
      <button type="button" class="ico last-turn" aria-label="回到最新消息" title="回到最新消息">${icon('bottom', 16)}</button>
      <div class="turn-card" hidden></div>`
    log.before(rail)
    ticks = $('.turn-ticks', rail)
    card = $('.turn-card', rail)
    const anchors = $$('.reading > .human,.reading > .internal', log)
    ticks.innerHTML = turns
      .map(
        ({ request }, i) =>
          `<button type="button" class="turn-tick${request.bookmarked ? ' saved' : ''}" tabindex="-1" data-jump="${i}" aria-label="第 ${i + 1} 轮　${esc(request.text.slice(0, 48))}"></button>`,
      )
      .join('')
    rows = turns.map(({ request }, index) => ({
      request,
      index,
      el: anchors[index],
      tick: ticks.children[index],
    }))
    $('.find-turn', rail).onclick = search
    $('.last-turn', rail).onclick = () => {
      closePreview()
      pinnedPosition = undefined
      log.scrollTop = log.scrollHeight
      follow()
    }
    rail.onclick = activate
    rail.onpointerleave = closePreview
    rail.onfocusout = (e) => {
      if (!rail.contains(e.relatedTarget)) closePreview()
    }
    ticks.onpointerover = (e) => preview(Number(e.target.dataset.jump))
    ticks.addEventListener('focusin', ticks.onpointerover)
    ticks.onscroll = () => {
      if (ticks.contains(document.activeElement) && document.activeElement.matches(':focus-visible'))
        preview(Number(document.activeElement.dataset.jump))
      else closePreview()
    }
    ticks.onkeydown = (e) => {
      const i = Number(e.target.dataset.jump)
      const dest = { ArrowUp: i - 1, ArrowDown: i + 1, Home: 0, End: rows.length - 1 }[e.key]
      if (dest !== undefined) {
        e.preventDefault()
        rows[clamp(dest, 0, rows.length - 1)].tick.focus()
      }
    }
    log.onscroll = follow
    observer = new ResizeObserver(follow)
    observer.observe(log)
    const last = rows.find((row) => row.request.id === previous)
    if (pinnedPosition !== undefined && last) select(last.index)
    else pinnedPosition = undefined
    const hover = rows.find((row) => row.request.id === hovered)
    if (hover) preview(hover.index)
    requestAnimationFrame(follow)
  }
  return { mount, search, refreshBookmarks }
})()
