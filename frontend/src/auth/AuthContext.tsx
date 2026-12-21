import { createContext, useContext, useMemo, useState, type ReactNode } from 'react'

const TOKEN_KEY = 'vaultline_access_token'
const USER_KEY = 'vaultline_username'

type AuthContextValue = {
  token: string | null
  username: string | null
  signIn: (token: string, username: string) => void
  signOut: () => void
}

const AuthContext = createContext<AuthContextValue | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState(() => sessionStorage.getItem(TOKEN_KEY))
  const [username, setUsername] = useState(() => sessionStorage.getItem(USER_KEY))

  const value = useMemo<AuthContextValue>(() => ({
    token,
    username,
    signIn(nextToken, nextUsername) {
      sessionStorage.setItem(TOKEN_KEY, nextToken)
      sessionStorage.setItem(USER_KEY, nextUsername)
      setToken(nextToken)
      setUsername(nextUsername)
    },
    signOut() {
      sessionStorage.removeItem(TOKEN_KEY)
      sessionStorage.removeItem(USER_KEY)
      setToken(null)
      setUsername(null)
    },
  }), [token, username])

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const context = useContext(AuthContext)
  if (!context) throw new Error('useAuth must be used inside AuthProvider')
  return context
}
