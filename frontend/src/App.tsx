import { useEffect, useState } from 'react'
import { BrowserRouter, NavLink, Navigate, Route, Routes } from 'react-router-dom'
import { adoptTokenFromUrl, api, clearToken, getToken, onUnauthorized, setToken } from './lib/api'
import { ToastProvider } from './components/ui'
import { usePoll } from './lib/usePoll'
import Dashboard from './pages/Dashboard'
import Settings from './pages/Settings'
import ProfileForm from './pages/ProfileForm'
import RunPage from './pages/RunPage'
import Results from './pages/Results'
import Questions from './pages/Questions'
import Visibility from './pages/Visibility'

function useDark(): [boolean, () => void] {
  const [dark, setDark] = useState(() => localStorage.getItem('theme') === 'dark' || (!localStorage.getItem('theme') && matchMedia('(prefers-color-scheme: dark)').matches))
  useEffect(() => { document.documentElement.classList.toggle('dark', dark); localStorage.setItem('theme', dark ? 'dark' : 'light') }, [dark])
  return [dark, () => setDark((d) => !d)]
}

function TokenGate({ onDone }: { onDone: () => void }) {
  const [t, setT] = useState('')
  const [err, setErr] = useState('')
  const submit = async (e: React.FormEvent) => {
    e.preventDefault(); setToken(t)
    try { await api.profiles(); onDone() } catch (x) { clearToken(); setErr((x as Error).message) }
  }
  return (
    <main className="mx-auto mt-24 max-w-md p-4">
      <form onSubmit={submit} className="card space-y-3">
        <h1 className="text-xl font-bold">Welcome to Naukri Agent</h1>
        <p className="text-sm text-slate-600 dark:text-slate-300">Paste the access token printed in the terminal window (it is also saved as <code>API_TOKEN</code> in <code>.env</code>). You only need to do this once.</p>
        <label className="label" htmlFor="tok">Access token</label>
        <input id="tok" className="input" value={t} onChange={(e) => setT(e.target.value)} autoFocus />
        {err && <p className="error" role="alert">{err}</p>}
        <button className="btn-primary w-full" disabled={!t.trim()}>Continue</button>
      </form>
    </main>
  )
}

function Shell({ dark, toggleDark }: { dark: boolean; toggleDark: () => void }) {
  const { data: inbox } = usePoll(() => api.questions(), 10000)
  const link = ({ isActive }: { isActive: boolean }) => `rounded-md px-3 py-2 text-sm font-medium ${isActive ? 'bg-indigo-600 text-white' : 'hover:bg-slate-200 dark:hover:bg-slate-700'}`
  return (
    <>
      <header className="border-b border-slate-200 bg-white dark:border-slate-700 dark:bg-slate-800">
        <nav className="mx-auto flex max-w-6xl items-center gap-2 p-3" aria-label="Main">
          <span className="mr-4 text-lg font-bold">Naukri Agent</span>
          <NavLink to="/" end className={link}>Dashboard</NavLink>
          <NavLink to="/run" className={link}>Run</NavLink>
          <NavLink to="/results" className={link}>Results</NavLink>
          <NavLink to="/questions" className={link}>Needs your input{inbox && inbox.open > 0 ? ` (${inbox.open})` : ''}</NavLink>
          <NavLink to="/settings" className={link}>Settings</NavLink>
          <button className="btn-secondary ml-auto" onClick={toggleDark} aria-label="Toggle dark mode">{dark ? '☀ Light' : '☾ Dark'}</button>
        </nav>
      </header>
      <main className="mx-auto max-w-6xl p-4">
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/users/new" element={<ProfileForm />} />
          <Route path="/users/:name/edit" element={<ProfileForm />} />
          <Route path="/users/:name/visibility" element={<Visibility />} />
          <Route path="/questions" element={<Questions />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="/run" element={<RunPage />} />
          <Route path="/results" element={<Results />} />
          <Route path="*" element={<Navigate to="/" />} />
        </Routes>
      </main>
    </>
  )
}

export default function App() {
  const [dark, toggleDark] = useDark()
  const [authed, setAuthed] = useState(() => { adoptTokenFromUrl(); return !!getToken() })
  useEffect(() => onUnauthorized(() => { clearToken(); setAuthed(false) }), [])
  return (
    <ToastProvider>
      {authed ? <BrowserRouter><Shell dark={dark} toggleDark={toggleDark} /></BrowserRouter> : <TokenGate onDone={() => setAuthed(true)} />}
    </ToastProvider>
  )
}
