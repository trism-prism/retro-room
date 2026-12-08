import { useState, type ReactNode } from 'react'
import { Link, Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { useAuth } from './auth'
import { AuthPage } from './pages/AuthPage'
import { BoardPage } from './pages/BoardPage'
import { RetroListPage } from './pages/RetroListPage'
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
      className="link"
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
      <Link to="/" className="brand">
        retro-room
      </Link>
      <span className="topbar-user">
        <ThemeToggle />
      {user && (
        <span className="topbar-user">
          <span className="muted">@{user.username}</span>
          <button className="link" onClick={() => void logout()}>
            Log out
          </button>
        </span>
      )}
      </span>
    </nav>
  )
}

export function App() {
  return (
    <>
      <TopBar />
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
