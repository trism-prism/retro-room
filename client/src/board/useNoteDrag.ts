/** Native pointer-event drag and drop (no DnD library, per the stack rules). */
import { useCallback, useEffect, useRef, useState } from 'react'
import type { ColumnKey } from '../types'
import type { DropTarget } from './actions'

export interface DragState {
  noteId: string
  x: number
  y: number
  width: number
  offsetX: number
  offsetY: number
  over: string | null
}

const THRESHOLD_PX = 5

function targetAt(x: number, y: number): { key: string; target: DropTarget } | null {
  const el = document.elementFromPoint(x, y)?.closest<HTMLElement>('[data-drop]')
  const key = el?.dataset.drop
  if (!key) return null
  const [kind, id] = key.split(':') as [string, string]
  if (kind === 'note') return { key, target: { kind: 'note', noteId: id } }
  if (kind === 'group') return { key, target: { kind: 'group', groupId: id } }
  if (kind === 'column') return { key, target: { kind: 'column', column: id as ColumnKey } }
  return null
}

export function useNoteDrag(enabled: boolean, onDrop: (noteId: string, target: DropTarget) => void) {
  const [drag, setDrag] = useState<DragState | null>(null)
  const pending = useRef<{ noteId: string; x: number; y: number; rect: DOMRect } | null>(null)
  const dragRef = useRef<DragState | null>(null)
  const cleanup = useRef<() => void>(() => {})
  const onDropRef = useRef(onDrop)
  onDropRef.current = onDrop

  const end = useCallback(() => {
    cleanup.current()
    pending.current = null
    dragRef.current = null
    setDrag(null)
  }, [])

  useEffect(() => {
    if (!enabled) end()
  }, [enabled, end])
  useEffect(() => () => cleanup.current(), [])

  const onPointerDown = useCallback(
    (e: React.PointerEvent<HTMLElement>, noteId: string) => {
      if (!enabled || e.button !== 0) return
      if ((e.target as HTMLElement).closest('button, input, textarea, select, a')) return
      e.preventDefault() // no text selection while dragging
      pending.current = { noteId, x: e.clientX, y: e.clientY, rect: e.currentTarget.getBoundingClientRect() }

      const move = (ev: PointerEvent) => {
        const p = pending.current
        if (!p) return
        if (!dragRef.current) {
          if (Math.hypot(ev.clientX - p.x, ev.clientY - p.y) < THRESHOLD_PX) return
          dragRef.current = {
            noteId: p.noteId,
            x: ev.clientX,
            y: ev.clientY,
            width: p.rect.width,
            offsetX: p.x - p.rect.left,
            offsetY: p.y - p.rect.top,
            over: null,
          }
        }
        ev.preventDefault()
        const over = targetAt(ev.clientX, ev.clientY)?.key ?? null
        dragRef.current = { ...dragRef.current, x: ev.clientX, y: ev.clientY, over }
        setDrag(dragRef.current)
      }
      const up = (ev: PointerEvent) => {
        const d = dragRef.current
        const hit = d ? targetAt(ev.clientX, ev.clientY) : null
        end()
        if (d && hit) onDropRef.current(d.noteId, hit.target)
      }
      // EDGE W5: an abandoned drag (Escape, pointercancel, blur) never sends an op.
      const cancel = () => end()
      const key = (ev: KeyboardEvent) => ev.key === 'Escape' && end()
      window.addEventListener('pointermove', move)
      window.addEventListener('pointerup', up)
      window.addEventListener('pointercancel', cancel)
      window.addEventListener('blur', cancel)
      window.addEventListener('keydown', key)
      cleanup.current = () => {
        window.removeEventListener('pointermove', move)
        window.removeEventListener('pointerup', up)
        window.removeEventListener('pointercancel', cancel)
        window.removeEventListener('blur', cancel)
        window.removeEventListener('keydown', key)
        cleanup.current = () => {}
      }
    },
    [enabled, end],
  )

  return { drag, onPointerDown }
}
