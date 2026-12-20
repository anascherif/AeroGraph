"use client"

import { Eye, EyeOff, Settings2 } from "lucide-react"
import { useEffect, useState } from "react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import {
  getApiBase,
  getAuthToken,
  getDefaultBase,
  isValidAccessToken,
  setApiBase,
  setAuthToken,
} from "@/lib/aerograph/config"

function isHttpUrl(value: string): boolean {
  try {
    const url = new URL(value)
    return url.protocol === "http:" || url.protocol === "https:"
  } catch {
    return false
  }
}

export function ApiSettings() {
  const [open, setOpen] = useState(false)
  const [base, setBase] = useState("")
  const [token, setToken] = useState("")
  const [showToken, setShowToken] = useState(false)
  const [error, setError] = useState("")
  const [tokenError, setTokenError] = useState("")

  useEffect(() => {
    if (open) {
      setBase(getApiBase())
      setToken(getAuthToken())
      setShowToken(false)
      setError("")
      setTokenError("")
    }
  }, [open])

  function save(e: React.FormEvent) {
    e.preventDefault()
    const trimmed = base.trim()
    if (trimmed && !isHttpUrl(trimmed)) {
      setError("Enter a full address starting with http:// or https://")
      return
    }
    if (!isValidAccessToken(token.trim())) {
      setTokenError("The token can only use letters, digits and - _ . ~ characters, with no spaces.")
      return
    }
    setApiBase(trimmed)
    setAuthToken(token)
    toast.success("Connection settings saved", { description: trimmed || getDefaultBase() })
    setOpen(false)
  }

  function reset() {
    setBase(getDefaultBase())
    setError("")
  }

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={<Button variant="outline" size="icon" aria-label="Connection settings" />}
      >
        <Settings2 aria-hidden />
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[22rem]" aria-labelledby="api-settings-title">
        <form onSubmit={save} className="flex flex-col gap-4" noValidate>
          <div>
            <h2 id="api-settings-title" className="text-base font-bold">
              Connection settings
            </h2>
            <p className="text-sm text-muted-foreground">
              Saved in this browser only.
            </p>
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor="api-base">Server address</Label>
            <Input
              id="api-base"
              value={base}
              onChange={(e) => {
                setBase(e.target.value)
                setError("")
              }}
              placeholder={getDefaultBase()}
              inputMode="url"
              spellCheck={false}
              autoComplete="off"
              aria-invalid={Boolean(error)}
              aria-describedby={error ? "api-base-error" : "api-base-hint"}
              className="font-mono text-sm"
            />
            {error ? (
              <p id="api-base-error" className="text-sm text-danger">
                {error}
              </p>
            ) : (
              <p id="api-base-hint" className="text-sm text-muted-foreground">
                The computer running AeroGraph, for example http://192.168.1.20:8000
              </p>
            )}
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor="api-token">Access token (optional)</Label>
            <div className="flex gap-2">
              <Input
                id="api-token"
                type={showToken ? "text" : "password"}
                value={token}
                onChange={(e) => {
                  setToken(e.target.value)
                  setTokenError("")
                }}
                spellCheck={false}
                autoComplete="off"
                aria-invalid={Boolean(tokenError)}
                aria-describedby="api-token-hint"
                className="font-mono text-sm"
              />
              <Button
                type="button"
                variant="outline"
                size="icon"
                aria-label="Show token"
                aria-pressed={showToken}
                onClick={() => setShowToken((s) => !s)}
              >
                {showToken ? <EyeOff aria-hidden /> : <Eye aria-hidden />}
              </Button>
            </div>
            <p
              id="api-token-hint"
              className={tokenError ? "text-sm text-danger" : "text-sm text-muted-foreground"}
            >
              {tokenError || "Only needed if the server was started with an access token."}
            </p>
          </div>

          <div className="flex items-center justify-between gap-2">
            <Button type="button" variant="ghost" size="sm" onClick={reset}>
              Use default address
            </Button>
            <Button type="submit">Save</Button>
          </div>
        </form>
      </PopoverContent>
    </Popover>
  )
}
