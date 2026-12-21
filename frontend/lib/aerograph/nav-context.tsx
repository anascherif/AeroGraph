"use client"

import { createContext, useContext } from "react"

const DASHBOARD_TABS = [
  "live",
  "sessions",
  "compare",
  "ask",
  "search",
  "memory",
  "safety",
] as const

export type DashboardTab = (typeof DASHBOARD_TABS)[number]

export function isDashboardTab(value: unknown): value is DashboardTab {
  return typeof value === "string" && (DASHBOARD_TABS as readonly string[]).includes(value)
}

/** Id of each tab's h2, which receives focus after programmatic navigation. */
export function panelHeadingId(tab: DashboardTab): string {
  return `panel-${tab}-heading`
}

interface DashboardNav {
  tab: DashboardTab
  /** Switch tabs and move keyboard focus to the new panel's heading. */
  goTo: (tab: DashboardTab) => void
}

export const DashboardNavContext = createContext<DashboardNav | null>(null)

export function useDashboardNav(): DashboardNav {
  const ctx = useContext(DashboardNavContext)
  if (!ctx) throw new Error("useDashboardNav must be used within the Dashboard")
  return ctx
}
