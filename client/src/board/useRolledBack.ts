import { useEffect, useState } from 'react'
import { useBoard } from './context'

/** True for a moment after an optimistic op on `id` was rejected, so the card plays its snap-back animation. */
export function useRolledBack(id: string): boolean {
  const { view } = useBoard()
  const at = view.rolledBack[id] ?? 0
  const [active, setActive] = useState(false)
  useEffect(() => {
    if (!at || Date.now() - at > 1000) return
    setActive(false)
    const start = requestAnimationFrame(() => setActive(true)) // restart the animation on repeat rejections
    const stop = setTimeout(() => setActive(false), 700)
    return () => {
      cancelAnimationFrame(start)
      clearTimeout(stop)
    }
  }, [at])
  return active
}
