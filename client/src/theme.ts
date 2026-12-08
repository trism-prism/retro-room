export type Theme = 'dark' | 'light'
const KEY = 'retro-room-theme'

export function currentTheme(): Theme {
  return localStorage.getItem(KEY) === 'light' ? 'light' : 'dark'
}

export function applyTheme(theme: Theme) {
  localStorage.setItem(KEY, theme)
  if (theme === 'light') document.documentElement.dataset.theme = 'light'
  else delete document.documentElement.dataset.theme
}
