import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { createAuthSession, fetchAuthConfig, fetchAuthUser, onAuthExpired, setAuthToken } from '../lib/api'

const GOOGLE_SCRIPT_SRC = 'https://accounts.google.com/gsi/client'

const AuthContext = createContext({
  authEnabled: false,
  loading: true,
  user: null,
  token: '',
  signOut: () => {},
})

function decodeJwtPayload(token) {
  try {
    const [, payload] = String(token || '').split('.')
    if (!payload) return null
    const normalized = payload.replace(/-/g, '+').replace(/_/g, '/')
    return JSON.parse(window.atob(normalized))
  } catch {
    return null
  }
}

function loadGoogleScript() {
  return new Promise((resolve, reject) => {
    if (window.google?.accounts?.id) {
      resolve()
      return
    }

    const existing = document.querySelector(`script[src="${GOOGLE_SCRIPT_SRC}"]`)
    if (existing) {
      existing.addEventListener('load', resolve, { once: true })
      existing.addEventListener('error', reject, { once: true })
      return
    }

    const script = document.createElement('script')
    script.src = GOOGLE_SCRIPT_SRC
    script.async = true
    script.defer = true
    script.onload = resolve
    script.onerror = reject
    document.head.appendChild(script)
  })
}

// After Google sign-in (whose ID tokens last an hour) the API issues the
// app's own session token, good for 30 days and renewed at most once a day
// while the app is used. It is kept in this browser (localStorage) so a new
// tab or a restart stays signed in, and cleared on sign-out or expiry.
const TOKEN_STORAGE_KEY = 'stock-monitor.session-token'
const LEGACY_TOKEN_STORAGE_KEY = 'stock-monitor.google-id-token'
// Renew a Google ID token this long before it expires.
const RENEW_BEFORE_EXPIRY_MS = 5 * 60 * 1000
// Renew the app session once it is this old.
const SESSION_RENEW_AFTER_MS = 24 * 60 * 60 * 1000
// setTimeout cannot wait longer than this (about 24.8 days).
const MAX_TIMER_MS = 2 ** 31 - 1
// Ignore a stored token with less than this much time left.
const MIN_REMAINING_MS = 60 * 1000

function tokenExpiresAt(token) {
  const exp = Number(decodeJwtPayload(token)?.exp)
  return Number.isFinite(exp) ? exp * 1000 : 0
}

function isAppSession(token) {
  return decodeJwtPayload(token)?.iss === 'stock-monitor'
}

function sessionAge(token) {
  const iat = Number(decodeJwtPayload(token)?.iat)
  return Number.isFinite(iat) ? Date.now() - iat * 1000 : Infinity
}

function readStoredToken() {
  try {
    window.sessionStorage.removeItem(LEGACY_TOKEN_STORAGE_KEY)
    const token = window.localStorage.getItem(TOKEN_STORAGE_KEY) || ''
    return tokenExpiresAt(token) - Date.now() > MIN_REMAINING_MS ? token : ''
  } catch {
    return ''
  }
}

function storeToken(token) {
  try {
    if (token) window.localStorage.setItem(TOKEN_STORAGE_KEY, token)
    else window.localStorage.removeItem(TOKEN_STORAGE_KEY)
  } catch {
    // Storage can be unavailable (private mode); sign-in still works per page load.
  }
}

export function AuthProvider({ children }) {
  const [config, setConfig] = useState({ enabled: false, client_id: '' })
  const [loading, setLoading] = useState(true)
  const [token, setToken] = useState('')
  const [user, setUser] = useState(null)
  const [error, setError] = useState('')
  const [googleReady, setGoogleReady] = useState(false)
  const signInButtonRef = useRef(null)
  // After an explicit sign-out, wait for a click instead of signing back in.
  const signedOutRef = useRef(false)

  const clearSession = useCallback(() => {
    setToken('')
    setUser(null)
    setAuthToken('')
    storeToken('')
  }, [])

  // Swap the current token for a fresh 30-day app session. If the server
  // cannot issue one, the current token stays in use.
  const renewSession = useCallback(async () => {
    try {
      const session = await createAuthSession()
      if (session?.token) {
        setToken(session.token)
        setAuthToken(session.token)
        storeToken(session.token)
      }
    } catch {
      // Keep the current token; a 401 later returns to the sign-in screen.
    }
  }, [])

  // Accept a token: a Google ID token from the sign-in button or automatic
  // sign-in, or the app session stored in this browser.
  const acceptCredential = useCallback(
    async (credential) => {
      const claims = decodeJwtPayload(credential)
      signedOutRef.current = false
      setToken(credential)
      setAuthToken(credential)
      storeToken(credential)
      try {
        const profile = await fetchAuthUser()
        if (!isAppSession(credential) || sessionAge(credential) > SESSION_RENEW_AFTER_MS) await renewSession()
        setUser({
          email: profile?.email || claims?.email || '',
          name: profile?.name || claims?.name || claims?.email || '',
          picture: profile?.picture || claims?.picture || '',
          role: profile?.role || 'full',
        })
        setError('')
      } catch (err) {
        clearSession()
        setError(err instanceof Error ? err.message : 'Sign-in is not allowed')
      }
    },
    [clearSession, renewSession],
  )

  useEffect(() => {
    let cancelled = false

    async function loadConfig() {
      setLoading(true)
      setError('')
      try {
        const payload = await fetchAuthConfig()
        if (cancelled) return
        const nextConfig = payload || { enabled: false, client_id: '' }
        setConfig(nextConfig)
        const stored = nextConfig.enabled ? readStoredToken() : ''
        if (stored) await acceptCredential(stored)
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Failed to load sign-in settings')
        }
      } finally {
        if (!cancelled) setLoading(false)
      }
    }

    loadConfig()
    return () => {
      cancelled = true
    }
  }, [acceptCredential])

  // A rejected sign-in (401) returns to the sign-in screen instead of leaving
  // the page with empty data.
  useEffect(() => {
    onAuthExpired(() => clearSession())
    return () => onAuthExpired(null)
  }, [clearSession])

  // Load and initialize Google sign-in once. auto_select signs a returning
  // user straight back in without a click when Google allows it.
  useEffect(() => {
    if (!config.enabled || !config.client_id) return undefined

    let cancelled = false

    async function initializeGoogle() {
      try {
        await loadGoogleScript()
        if (cancelled) return
        window.google.accounts.id.initialize({
          client_id: config.client_id,
          auto_select: true,
          callback: (response) => {
            const credential = response?.credential || ''
            if (credential) acceptCredential(credential)
          },
        })
        setGoogleReady(true)
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Failed to initialize Google sign-in')
        }
      }
    }

    initializeGoogle()
    return () => {
      cancelled = true
    }
  }, [config, acceptCredential])

  // Signed out: show the button and offer automatic sign-in.
  useEffect(() => {
    if (!googleReady || token || loading) return
    if (signInButtonRef.current) {
      signInButtonRef.current.innerHTML = ''
      window.google.accounts.id.renderButton(signInButtonRef.current, {
        theme: 'outline',
        size: 'large',
        type: 'standard',
        text: 'signin_with',
        shape: 'rectangular',
      })
    }
    if (!signedOutRef.current) window.google.accounts.id.prompt()
  }, [googleReady, token, loading])

  // Signed in: renew shortly before the token expires, and sign out cleanly
  // if renewal did not happen by the time it does.
  useEffect(() => {
    if (!token) return undefined
    const expiresAt = tokenExpiresAt(token)
    if (!expiresAt) return undefined
    const now = Date.now()
    // App session: renew once it is a day old (for a tab left open), so it
    // keeps rolling forward while the app is used.
    const appSession = isAppSession(token)
    const renewIn = appSession
      ? Math.max(0, SESSION_RENEW_AFTER_MS - sessionAge(token))
      : Math.max(0, expiresAt - RENEW_BEFORE_EXPIRY_MS - now)
    const renewTimer = setTimeout(() => {
      if (appSession) renewSession()
      else if (window.google?.accounts?.id) window.google.accounts.id.prompt()
    }, Math.min(renewIn, MAX_TIMER_MS))
    // Longer than a timer can wait: the server's 401 signs out instead.
    const expireIn = Math.max(0, expiresAt - now)
    const expireTimer = expireIn <= MAX_TIMER_MS ? setTimeout(() => clearSession(), expireIn) : null
    return () => {
      clearTimeout(renewTimer)
      if (expireTimer) clearTimeout(expireTimer)
    }
  }, [token, clearSession, renewSession])

  const value = useMemo(
    () => ({
      authEnabled: Boolean(config.enabled),
      loading,
      token,
      user,
      signOut: () => {
        signedOutRef.current = true
        clearSession()
        if (window.google?.accounts?.id) {
          window.google.accounts.id.disableAutoSelect()
        }
      },
    }),
    [config.enabled, loading, token, user, clearSession],
  )

  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 text-sm text-slate-600">
        Loading sign-in settings...
      </div>
    )
  }

  if (error) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
        <div className="max-w-md rounded-lg border border-red-200 bg-red-50 p-5 text-sm text-red-800">
          {error}
        </div>
      </div>
    )
  }

  if (config.enabled && !token) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
        <div className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-8 text-center shadow-sm">
          <h1 className="text-2xl font-semibold text-slate-900">Stock Monitor</h1>
          <p className="mt-2 text-sm text-slate-600">
            Sign in with an approved Google account to view private portfolio data.
          </p>
          {!config.client_id ? (
            <div className="mt-6 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800">
              Google sign-in is enabled, but no client ID is configured.
            </div>
          ) : (
            <div className="mt-6 flex justify-center" ref={signInButtonRef} />
          )}
        </div>
      </div>
    )
  }

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  return useContext(AuthContext)
}
