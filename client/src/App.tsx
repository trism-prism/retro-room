import { useState, type ReactNode } from 'react'
import { Link, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from './auth'
import { AuthPage } from './pages/AuthPage'
import { BoardPage } from './pages/BoardPage'
import { RetroListPage } from './pages/RetroListPage'
import { Wordmark } from './Logo'
import { applyTheme, currentTheme } from './theme'

function RequireAuth({ children }: { children: ReactNode }) {
  const { user, loading, error, retry } = useAuth()
  const location = useLocation()
  if (loading) return <div className="center muted">Loading…</div>
  if (error)
    return (
      <div className="center">
        <p className="error">{error}</p>
        <button onClick={retry}>Retry</button>
      </div>
    )
  if (!user) return <Navigate to={`/login?next=${encodeURIComponent(location.pathname)}`} replace />
  return <>{children}</>
}

function ThemeToggle() {
  const [theme, setTheme] = useState(currentTheme)
  const next = theme === 'dark' ? 'light' : 'dark'
  return (
    <button
      className="ghost small"
      onClick={() => {
        applyTheme(next)
        setTheme(next)
      }}
      aria-label={`Switch to ${next} theme`}
    >
      {theme === 'dark' ? '☀ Light' : '☾ Dark'}
    </button>
  )
}

function TopBar() {
  const { user, logout } = useAuth()
  return (
    <nav className="topbar">
      <Link to="/" className="brand" aria-label="retro-room, your retros">
        <Wordmark />
      </Link>
      <span className="topbar-user">
        <ThemeToggle />
        {user && (
          <>
            <span className="muted handle">@{user.username}</span>
            <button className="ghost small" onClick={() => void logout()}>
              Log out
            </button>
          </>
        )}
      </span>
    </nav>
  )
}

const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' })

/** Shown to demo guests on every page: what's simulated, and when it all goes away. */
function SandboxBanner() {
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  if (!user?.guest || !user.expires_at) return null
  const hours = Math.max(1, Math.round((Date.parse(user.expires_at) - Date.now()) / 3_600_000))
  return (
    <aside className="sandbox-banner" aria-label="About this demo">
      <span>
        <strong>Demo retro.</strong> The other two people here are simulated teammates. This retro is deleted{' '}
        {rtf.format(hours, 'hour')}.
      </span>
      <button
        className="link small"
        onClick={async () => {
          await logout()
          navigate('/signup')
        }}
      >
        Sign up to run your own
      </button>
    </aside>
  )
}

export function App() {
  return (
    <>
      <TopBar />
      <SandboxBanner />
      <Routes>
        <Route path="/login" element={<AuthPage mode="login" />} />
        <Route path="/signup" element={<AuthPage mode="signup" />} />
        <Route
          path="/"
          element={
            <RequireAuth>
              <RetroListPage />
            </RequireAuth>
          }
        />
        <Route
          path="/retro/:id"
          element={
            <RequireAuth>
              <BoardPage />
            </RequireAuth>
          }
        />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </>
  )
}
