"use client"

import { useCallback } from "react"
import useSWR, { useSWRConfig } from "swr"
import {
  getHealth,
  getMemoryObjects,
  getMemoryPlaces,
  getPersonalItems,
  getSessionObjects,
  getSessionScenes,
  listSessions,
} from "./client"
import { useApiConfig } from "./config"

// Every SWR key holds a resource name and the current connection key, so
// changing the backend URL or token starts from a clean cache instead of
// showing data from the previous server.

export function useHealth() {
  const { key } = useApiConfig()
  const { data, error, isLoading } = useSWR(["health", key], getHealth, {
    refreshInterval: 5000,
    shouldRetryOnError: true,
    dedupingInterval: 2000,
  })
  return { health: data, error, isLoading, reachable: !error && !!data }
}

export function useSessions() {
  const { key } = useApiConfig()
  return useSWR(["sessions", key], listSessions, { refreshInterval: 10000 })
}

/** Returns a function that refetches the session list wherever it is shown. */
export function useRefreshSessions() {
  const { mutate } = useSWRConfig()
  return useCallback(
    () => mutate((k) => Array.isArray(k) && k[0] === "sessions"),
    [mutate],
  )
}

/** Pass `live` for a session still recording, so new data keeps arriving. */
export function useSessionObjects(sessionId: string | null, live = false) {
  const { key } = useApiConfig()
  return useSWR(
    sessionId ? ["objects", key, sessionId] : null,
    () => getSessionObjects(sessionId as string),
    { refreshInterval: live ? 5000 : 0 },
  )
}

export function useSessionScenes(sessionId: string | null, live = false) {
  const { key } = useApiConfig()
  return useSWR(
    sessionId ? ["scenes", key, sessionId] : null,
    () => getSessionScenes(sessionId as string),
    { refreshInterval: live ? 5000 : 0 },
  )
}

export function useMemoryPlaces() {
  const { key } = useApiConfig()
  return useSWR(["memory-places", key], getMemoryPlaces, { refreshInterval: 15000 })
}

export function useMemoryObjects(place: string | null) {
  const { key } = useApiConfig()
  return useSWR(place ? ["memory-objects", place, key] : null, () => getMemoryObjects(place!), {
    refreshInterval: 15000,
  })
}

export function usePersonalItems() {
  const { key } = useApiConfig()
  return useSWR(["memory-personal", key], getPersonalItems, { refreshInterval: 15000 })
}
