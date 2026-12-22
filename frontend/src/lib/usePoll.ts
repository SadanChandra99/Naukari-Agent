import { useCallback, useEffect, useRef, useState } from 'react'

/** Poll an async loader every `ms` (pauses while the tab is hidden). */
export function usePoll<T>(load: () => Promise<T>, ms = 3000): { data: T | undefined; error: string; reload: () => void } {
  const [data, setData] = useState<T>()
  const [error, setError] = useState('')
  const fn = useRef(load)
  fn.current = load
  const reload = useCallback(() => { fn.current().then((d) => { setData(d); setError('') }).catch((e: Error) => setError(e.message)) }, [])
  useEffect(() => {
    reload()
    const t = setInterval(() => { if (!document.hidden) reload() }, ms)
    return () => clearInterval(t)
  }, [reload, ms])
  return { data, error, reload }
}
