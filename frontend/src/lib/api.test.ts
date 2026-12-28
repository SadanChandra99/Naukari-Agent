import { adoptTokenFromUrl, clearToken, getToken, setToken } from './api'

describe('adoptTokenFromUrl', () => {
  afterEach(() => { clearToken(); window.history.replaceState(null, '', '/') })
  it('stores the token from the #fragment and removes it from the address bar', () => {
    window.history.replaceState(null, '', '/#token=abc-123_X')
    adoptTokenFromUrl()
    expect(getToken()).toBe('abc-123_X')
    expect(window.location.hash).toBe('')
  })
  it('does nothing without a token in the address', () => {
    setToken('already-saved')
    adoptTokenFromUrl()
    expect(getToken()).toBe('already-saved')
  })
})
