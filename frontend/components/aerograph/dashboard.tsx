"use client"

import {
  Brain,
  GitCompareArrows,
  History,
  MessagesSquare,
  Radar,
  ScanSearch,
  ShieldCheck,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { AnnouncerProvider } from "@/lib/aerograph/announcer"
import { adoptLinkToken } from "@/lib/aerograph/config"
import { LiveStreamProvider } from "@/lib/aerograph/live-stream"
import {
  type DashboardTab,
  DashboardNavContext,
  isDashboardTab,
  panelHeadingId,
} from "@/lib/aerograph/nav-context"
import { SafetyProvider } from "@/lib/aerograph/safety-provider"
import { SessionProvider } from "@/lib/aerograph/session-context"
import { VoiceProvider } from "@/lib/aerograph/voice-context"
import { ApiSettings } from "./api-settings"
import { DiffPanel } from "./diff-panel"
import { HealthIndicator } from "./health-indicator"
import { LivePanel } from "./live-panel"
import { MemoryPanel } from "./memory-panel"
import { PanelHeader } from "./panel-header"
import { QueryPanel } from "./query-panel"
import { SafetyBanner } from "./safety-banner"
import { SafetyPanel } from "./safety-panel"
import { SearchPanel } from "./search-panel"
import { SessionControl } from "./session-control"
import { SessionsPanel } from "./sessions-panel"
import { ShortcutsHelp } from "./shortcuts-help"
import { CameraStatus, SessionStatus } from "./status-pills"
import { VoiceButton } from "./voice-button"

const TABS: { value: DashboardTab; label: string; icon: typeof Radar }[] = [
  { value: "live", label: "Live", icon: Radar },
  { value: "sessions", label: "Sessions", icon: History },
  { value: "compare", label: "Compare", icon: GitCompareArrows },
  { value: "ask", label: "Ask", icon: MessagesSquare },
  { value: "search", label: "Search", icon: ScanSearch },
  { value: "memory", label: "Memory", icon: Brain },
  { value: "safety", label: "Safety", icon: ShieldCheck },
]

// Provider order matters: voice reads the safety state (a recording made
// while "Are you okay?" is pending is the spoken answer), and the live
// stream reads both. SafetyProvider is the only one in the tree, so the
// banner and the Safety tab share one events socket.
// Runs when the page's code loads, before any provider connects, so a
// pairing link's token is used from the first request.
if (typeof window !== "undefined") adoptLinkToken()

export function Dashboard() {
  // Next's router, a parent, writes back the address it loaded with (token
  // included) in its own effect, which runs after this one: go a tick later.
  useEffect(() => {
    const timer = setTimeout(adoptLinkToken, 0)
    return () => clearTimeout(timer)
  }, [])
  return (
    <SessionProvider>
      <AnnouncerProvider>
        <SafetyProvider>
          <VoiceProvider>
            <LiveStreamProvider>
              <DashboardShell />
            </LiveStreamProvider>
          </VoiceProvider>
        </SafetyProvider>
      </AnnouncerProvider>
    </SessionProvider>
  )
}

function DashboardShell() {
  const [tab, setTab] = useState<DashboardTab>("live")
  const focusAfterSwitch = useRef(false)

  // The URL hash keeps the open tab across reloads and makes tabs linkable.
  useEffect(() => {
    const fromHash = window.location.hash.slice(1)
    if (isDashboardTab(fromHash)) setTab(fromHash)
  }, [])

  const changeTab = useCallback((next: DashboardTab) => {
    setTab(next)
    window.history.replaceState(null, "", `#${next}`)
  }, [])

  const goTo = useCallback(
    (next: DashboardTab) => {
      focusAfterSwitch.current = true
      changeTab(next)
    },
    [changeTab],
  )

  useEffect(() => {
    if (!focusAfterSwitch.current) return
    focusAfterSwitch.current = false
    document.getElementById(panelHeadingId(tab))?.focus()
  }, [tab])

  const nav = useMemo(() => ({ tab, goTo }), [tab, goTo])

  return (
    <DashboardNavContext.Provider value={nav}>
      <a
        href="#main"
        className="sr-only z-50 rounded-lg bg-primary px-4 py-3 font-semibold text-primary-foreground focus:not-sr-only focus:fixed focus:left-4 focus:top-4"
      >
        Skip to main content
      </a>

      <header className="sticky top-0 z-30 border-b border-border bg-background/95 backdrop-blur supports-[backdrop-filter]:bg-background/80">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-4 gap-y-3 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <span
              className="flex size-10 items-center justify-center rounded-xl bg-primary text-primary-foreground"
              aria-hidden
            >
              <Radar className="size-6" />
            </span>
            <div>
              <h1 className="text-xl font-bold leading-tight">AeroGraph</h1>
              <p className="text-sm text-muted-foreground">Spatial memory companion</p>
            </div>
          </div>

          <div className="order-last flex w-full flex-wrap items-center gap-2 md:order-none md:w-auto md:flex-1 md:justify-center">
            <SessionStatus />
            <CameraStatus />
            <HealthIndicator />
          </div>

          <div className="ml-auto flex items-center gap-2 md:ml-0">
            <VoiceButton />
            <ShortcutsHelp />
            <ApiSettings />
          </div>
        </div>
      </header>

      <main id="main" tabIndex={-1} className="mx-auto max-w-7xl px-4 pb-16 pt-6 outline-none sm:px-6">
        {/* A safety check must be seen and heard whichever tab is open. */}
        <div className="mb-6 empty:hidden">
          <SafetyBanner />
        </div>
        <SessionControl />

        <Tabs
          value={tab}
          onValueChange={(v) => {
            if (isDashboardTab(v)) changeTab(v)
          }}
          className="mt-8"
        >
          <TabsList
            aria-label="Dashboard sections"
            className="grid w-full grid-cols-7 gap-1 rounded-xl p-1 lg:w-auto lg:inline-grid"
          >
            {TABS.map(({ value, label, icon: Icon }) => (
              <TabsTrigger key={value} value={value} className="gap-2 rounded-lg px-2 sm:px-4">
                <Icon className="size-5" aria-hidden />
                <span className="sr-only sm:not-sr-only">{label}</span>
              </TabsTrigger>
            ))}
          </TabsList>

          {/* Panels stay mounted so a typed question, search results or a
              comparison survive switching tabs. */}
          <TabsContent value="live" keepMounted className="mt-8">
            <PanelHeader
              tab="live"
              title="Live view"
              description="What the camera sees right now, updated several times a second."
            />
            <LivePanel visible={tab === "live"} />
          </TabsContent>
          <TabsContent value="sessions" keepMounted className="mt-8">
            <PanelHeader
              tab="sessions"
              title="Sessions"
              description="Every walk you have recorded, with the objects and moments it remembers."
            />
            <SessionsPanel />
          </TabsContent>
          <TabsContent value="compare" keepMounted className="mt-8">
            <PanelHeader
              tab="compare"
              title="What changed?"
              description="Find what is new, missing or moved since an earlier visit to the same place."
            />
            <DiffPanel />
          </TabsContent>
          <TabsContent value="ask" keepMounted className="mt-8">
            <PanelHeader
              tab="ask"
              title="Ask"
              description="Ask about your surroundings by typing or speaking. Answers come from what the camera has seen."
            />
            <QueryPanel />
          </TabsContent>
          <TabsContent value="search" keepMounted className="mt-8">
            <PanelHeader
              tab="search"
              title="Search memories"
              description="Describe a scene in your own words to find moments that looked like it."
            />
            <SearchPanel />
          </TabsContent>
          <TabsContent value="memory" keepMounted className="mt-8">
            <PanelHeader
              tab="memory"
              title="Memory"
              description="The things AeroGraph remembers across walks, and the things taught to it by name."
            />
            <MemoryPanel />
          </TabsContent>
          <TabsContent value="safety" keepMounted className="mt-8">
            <PanelHeader
              tab="safety"
              title="Safety"
              description="Fall and distress monitoring, emergency contacts and past alerts."
            />
            <SafetyPanel />
          </TabsContent>
        </Tabs>
      </main>
    </DashboardNavContext.Provider>
  )
}
