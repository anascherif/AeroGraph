"use client"

import { Trash2 } from "lucide-react"
import { useId, useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { useAnnounce } from "@/lib/aerograph/announcer"
import { deleteSession } from "@/lib/aerograph/client"
import type { SessionSummary } from "@/lib/aerograph/types"

interface DeleteSessionProps {
  session: SessionSummary
  recording: boolean
  /** Called after the server deleted the session. */
  onDeleted: (sessionId: string) => void
}

/** Two-step delete: the first press asks, the second deletes for good. */
export function DeleteSession({ session, recording, onDeleted }: DeleteSessionProps) {
  const announce = useAnnounce()
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const triggerRef = useRef<HTMLButtonElement>(null)
  const hintId = useId()

  const keep = () => {
    setConfirming(false)
    // The trigger is rendered again on the next frame; focus it there.
    requestAnimationFrame(() => triggerRef.current?.focus())
  }

  const remove = async () => {
    setBusy(true)
    setError("")
    try {
      await deleteSession(session.session_id)
      announce(`Deleted the ${session.location_name} session.`)
      onDeleted(session.session_id)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setConfirming(false)
    } finally {
      setBusy(false)
    }
  }

  if (confirming) {
    return (
      <div
        role="group"
        aria-label={`Delete the ${session.location_name} session?`}
        className="flex w-full flex-col gap-3 rounded-xl border border-danger/40 bg-danger/5 p-4"
      >
        <p className="text-base">
          Delete everything this session remembers about <strong>{session.location_name}</strong>?
          This cannot be undone.
        </p>
        <div className="flex flex-wrap gap-2">
          <Button variant="destructive" onClick={() => void remove()} disabled={busy} autoFocus>
            <Trash2 aria-hidden />
            {busy ? "Deleting…" : "Delete permanently"}
          </Button>
          <Button variant="outline" onClick={keep} disabled={busy}>
            Keep it
          </Button>
        </div>
      </div>
    )
  }

  return (
    <div className="flex flex-col items-end gap-1">
      <Button
        ref={triggerRef}
        variant="outline"
        onClick={() => setConfirming(true)}
        disabled={recording}
        aria-describedby={recording ? hintId : undefined}
      >
        <Trash2 className="text-danger" aria-hidden />
        Delete session
      </Button>
      {recording && (
        <p id={hintId} className="text-sm text-muted-foreground">
          Stop recording to delete it.
        </p>
      )}
      {error && (
        <p role="alert" className="text-sm text-danger">
          {error}
        </p>
      )}
    </div>
  )
}
