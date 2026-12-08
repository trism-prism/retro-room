/** Screen-reader announcements for changes made by other people (WCAG 4.1.3). Derived by diffing successive
 * states, so the protocol is untouched. Own actions aren't announced: their result is already in focus. */
import { useEffect, useRef, useState } from 'react'
import { PHASE_LABELS } from '../types'
import type { BoardState, View } from './store'

export function useAnnouncer(state: BoardState | null, view: View): string {
  const [message, setMessage] = useState('')
  const prev = useRef<{ state: BoardState; online: Set<string> } | null>(null)

  useEffect(() => {
    if (!state) return
    const online = new Set(view.presence.map((p) => p.user_id))
    const before = prev.current
    prev.current = { state, online }
    if (!before) return
    const me = state.me.user_id
    const name = (id: string | null | undefined) => state.members.find((m) => m.user_id === id)?.username ?? 'Someone'
    const said: string[] = []

    if (before.state.board.phase !== state.board.phase) said.push(`The retro moved to ${PHASE_LABELS[state.board.phase]}.`)
    const added = Object.values(state.notes).filter((n) => !before.state.notes[n.id] && n.author_id !== me)
    if (added.length === 1) said.push(`${name(added[0]!.author_id)} added a note.`)
    else if (added.length > 1) said.push(`${added.length} notes added.`)
    const actions = Object.values(state.actionItems).filter((a) => !before.state.actionItems[a.id] && a.created_by !== me)
    for (const a of actions.slice(0, 2)) said.push(`New action item: ${a.text}.`)
    for (const id of online) if (!before.online.has(id) && id !== me) said.push(`${name(id)} joined.`)
    for (const id of before.online) if (!online.has(id) && id !== me) said.push(`${name(id)} left.`)
    if (!before.state.board.timer_ends_at && state.board.timer_ends_at) said.push('Timer started.')
    if (before.state.board.facilitator_id !== state.board.facilitator_id)
      said.push(state.board.facilitator_id === me ? 'You are now the facilitator.' : `${name(state.board.facilitator_id)} is now the facilitator.`)

    if (said.length) setMessage(said.join(' '))
  }, [state, view.presence])

  return message
}
