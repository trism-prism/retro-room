import { createContext, useContext } from 'react'
import type { Actions } from './actions'
import type { BoardState, BoardStore, View } from './store'

export interface BoardCtx {
  state: BoardState
  view: View
  store: BoardStore
  actions: Actions
  me: string
  isFacilitator: boolean
  /** False while disconnected: every editing control is disabled (EDGE W6). */
  online: boolean
  memberName: (userId: string | null | undefined) => string
}

export const BoardContext = createContext<BoardCtx | null>(null)

export function useBoard(): BoardCtx {
  const ctx = useContext(BoardContext)
  if (!ctx) throw new Error('useBoard outside BoardContext')
  return ctx
}

export function userColor(userId: string): string {
  let h = 0
  for (let i = 0; i < userId.length; i++) h = (h * 31 + userId.charCodeAt(i)) >>> 0
  // Light pastel with dark initials: readable (>= 7:1) for every hue, in both themes.
  return `hsl(${h % 360} 62% 74%)`
}
