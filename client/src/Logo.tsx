/** The mark: two notes on a desk, the front one marker yellow with a folded corner. */
export function Mark({ className = 'mark' }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 32 32" aria-hidden="true" focusable="false">
      <rect x="3" y="7" width="18" height="18" rx="3" transform="rotate(-8 12 16)" fill="var(--col-blue)" opacity="0.9" />
      <path d="M11 6h15a3 3 0 0 1 3 3v11l-8 8h-10a3 3 0 0 1-3-3V9a3 3 0 0 1 3-3z" fill="var(--accent)" />
      <path d="M29 20h-6a2 2 0 0 0-2 2v6z" fill="var(--accent-text)" opacity="0.28" />
      <path d="M13 12h11M13 16h8" stroke="var(--accent-text)" strokeWidth="2" strokeLinecap="round" opacity="0.6" />
    </svg>
  )
}

export function Wordmark() {
  return (
    <>
      <Mark />
      <span>
        retro<span className="dot">·</span>room
      </span>
    </>
  )
}
