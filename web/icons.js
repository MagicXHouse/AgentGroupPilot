const paths = {
  crown: 'M3 6l5 5 4-8 4 8 5-5-2 11H5L3 6ZM5 21h14',
  shield: 'M12 2 3.5 5v6c0 5.5 4.4 9.1 8.5 11 4.1-1.9 8.5-5.5 8.5-11V5L12 2ZM8.5 11.8l2.4 2.3 4.8-5',
  layers: 'm12 3 10 5-10 5L2 8l10-5ZM2 12l10 5 10-5M2 16l10 5 10-5',
  trim: 'm12 3 10 5-10 5L2 8l10-5ZM2 12l10 5 10-5M2 16l10 5 4-2M18 18h5',
  code: 'M8 6 2 12l6 6m8-12 6 6-6 6M14 3l-4 18',
  review:
    'M14 21H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h9l4 4v3M8 8h5m-5 4h2m11.5 9.5-3.4-3.4M19 15.5a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0Z',
  bot: 'M12 3v4M9 3h3M4 10a3 3 0 0 1 3-3h10a3 3 0 0 1 3 3v7a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3ZM9 12v3m6-3v3M2 12v3m20-3v3',
  graph: 'M9 2h6v6H9zM2 16h6v6H2zM16 16h6v6h-6zM12 8v4m-7 4v-4h14v4',
  grid: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  task: 'M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM7.5 12l3 3 6-6',
  down: 'm6 9 6 6 6-6',
  right: 'm9 6 6 6-6 6',
  arrow: 'M3 12h18m-6-6 6 6-6 6',
  left: 'M21 12H3m6-6-6 6 6 6',
  plus: 'M12 5v14M5 12h14',
  minus: 'M5 12h14',
  close: 'm6 6 12 12M6 18 18 6',
  pop: 'M13 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8M15 3h6v6M21 3 10 14',
  settings:
    'M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0ZM17 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z',
  link: 'M9.5 14.5l5-5M10 6l2-2a5.65 5.65 0 0 1 8 8l-3 3a5.7 5.7 0 0 1-6 1M14 18l-2 2a5.65 5.65 0 0 1-8-8l3-3a5.7 5.7 0 0 1 6-1',
  swap: 'm16 3 4 4-4 4M4 7h16M8 13l-4 4 4 4m12-4H4',
  time: 'M3 12a9 9 0 1 0 2-6M3 3v5h5m4-1v5l3 2',
  fit: 'M3 9V4a1 1 0 0 1 1-1h5m6 0h5a1 1 0 0 1 1 1v5m0 6v5a1 1 0 0 1-1 1h-5m-6 0H4a1 1 0 0 1-1-1v-5M8 8h8v8H8z',
  send: 'M12 20V4m-7 7 7-7 7 7',
  check: 'M4 12l5 5L20 6',
  lock: 'M6 10h12a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2ZM8 10V7a4 4 0 0 1 8 0v3m-4 4v3',
  msg: 'M3 6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H8l-5 3ZM7 9h10M7 13h6',
  two: 'M2 12h20m-5-5 5 5-5 5M7 7l-5 5 5 5',
  folder: 'M3 5a1 1 0 0 1 1-1h5l3 3h8a1 1 0 0 1 1 1v11H3Z',
  pen: 'M4 16 16 4l4 4L8 20H4ZM13 7l4 4M12 20h9',
  box: 'm12 2 9 5v10l-9 5-9-5V7l9-5Zm0 20V12L3 7m9 5 9-5',
  full: 'M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5',
  grip: 'M8 6h.1M8 12h.1M8 18h.1M14 6h.1M14 12h.1M14 18h.1',
}
function icon(key, size = 16) {
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[key] || paths.bot}"/></svg>`
}
const mark = `<svg aria-hidden="true" width="28" height="28" viewBox="0 0 32 32" fill="none"><rect x="1" y="1" width="30" height="30" rx="9" fill="var(--action)"/><path d="M7.5 21 15.8 8l8.4 13H7.5Z" stroke="white" stroke-width="2.4" stroke-linejoin="round"/><circle cx="16" cy="9" r="3.5" fill="white"/><circle cx="8.5" cy="21" r="3.5" fill="white"/><circle cx="23.5" cy="21" r="3.5" fill="white"/><circle cx="15.9" cy="17" r="2.2" fill="#bdbbff"/></svg>`
