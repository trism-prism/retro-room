/** Remaining timer ms on the server's clock: local now + measured offset (EDGE T1). Null when no timer. */
export function remainingMs(endsAt: string | null, localNowMs: number, offsetMs: number): number | null {
  return endsAt ? Date.parse(endsAt) - (localNowMs + offsetMs) : null
}

/** EDGE T3: the countdown only ever changes what is shown; reaching zero sends nothing. */
export function timerLabel(remaining: number | null): string {
  if (remaining === null) return 'No timer'
  if (remaining <= 0) return "Time's up"
  const total = Math.ceil(remaining / 1000)
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}
