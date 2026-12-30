import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'

const TOKEN_KEY = 'vaultline_access_token'
const USER_KEY = 'vaultline_username'

type AuthSession = {
  token: string | null
  username: string | null
  expiresAt: number | null
}

type AuthContextValue = {
  token: string | null
  username: string | null
  signIn: (token: string, username: string, expiresAtSeconds?: number) => void
  signOut: () => void
}

const AuthContext = createContext<AuthContextValue | null>(null)

function tokenExpiration(token: string): number | null {
  try {
    const payloadPart = token.split('.')[1]
    if (!payloadPart) return null
    const base64 = payloadPart.replace(/-/g, '+').replace(/_/g, '/')
    const payload = JSON.parse(window.atob(base64.padEnd(Math.ceil(base64.length / 4) * 4, '='))) as { exp?: unknown }
    return typeof payload.exp === 'number' && Number.isFinite(payload.exp) ? payload.exp * 1000 : null
  } catch {
    return null
  }
}

function clearStoredSession() {
  sessionStorage.removeItem(TOKEN_KEY)
  sessionStorage.removeItem(USER_KEY)
}

function readStoredSession(): AuthSession {
  const token = sessionStorage.getItem(TOKEN_KEY)
  const username = sessionStorage.getItem(USER_KEY)
  const expiresAt = token ? tokenExpiration(token) : null
  if (!token || !expiresAt || expiresAt <= Date.now()) {
    clearStoredSession()
    return { token: null, username: null, expiresAt: null }
  }
  return { token, username, expiresAt }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<AuthSession>(readStoredSession)

  const signIn = useCallback((nextToken: string, nextUsername: string, expiresAtSeconds?: number) => {
    const expiresAt = tokenExpiration(nextToken) ?? (expiresAtSeconds ? expiresAtSeconds * 1000 : null)
    if (!expiresAt || expiresAt <= Date.now()) {
      clearStoredSession()
      setSession({ token: null, username: null, expiresAt: null })
      return
    }
    sessionStorage.setItem(TOKEN_KEY, nextToken)
    sessionStorage.setItem(USER_KEY, nextUsername)
    setSession({ token: nextToken, username: nextUsername, expiresAt })
  }, [])

  const signOut = useCallback(() => {
    clearStoredSession()
    setSession({ token: null, username: null, expiresAt: null })
  }, [])

  useEffect(() => {
    if (!session.token || !session.expiresAt) return

    let timer = 0
    const checkExpiry = () => {
      const remaining = session.expiresAt! - Date.now()
      if (remaining <= 0) {
        signOut()
        return
      }
      timer = window.setTimeout(checkExpiry, Math.min(remaining, 2_147_000_000))
    }
    const checkWhenActive = () => {
      if (document.visibilityState === 'visible' && Date.now() >= session.expiresAt!) signOut()
    }

    checkExpiry()
    window.addEventListener('focus', checkWhenActive)
    document.addEventListener('visibilitychange', checkWhenActive)
    return () => {
      window.clearTimeout(timer)
      window.removeEventListener('focus', checkWhenActive)
      document.removeEventListener('visibilitychange', checkWhenActive)
    }
  }, [session.token, session.expiresAt, signOut])

  const value = useMemo<AuthContextValue>(() => ({
    token: session.token,
    username: session.username,
    signIn,
    signOut,
  }), [session, signIn, signOut])

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const context = useContext(AuthContext)
  if (!context) throw new Error('useAuth must be used inside AuthProvider')
  return context
}
