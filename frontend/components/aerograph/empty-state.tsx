import type { LucideIcon } from "lucide-react"
import { cn } from "@/lib/utils"

interface Props {
  icon: LucideIcon
  title: string
  description: React.ReactNode
  /** "error" uses danger colours and is announced as an alert. */
  tone?: "empty" | "error"
  /** Heading level for the title, to fit the surrounding outline. */
  level?: 2 | 3 | 4
  /** The next step, usually a single button. */
  action?: React.ReactNode
  className?: string
  compact?: boolean
}

/**
 * The one placeholder used by every panel for "nothing here yet" and "this
 * failed". It always says what happened and, where there is one, offers the
 * next thing to do.
 */
export function EmptyState({
  icon: Icon,
  title,
  description,
  tone = "empty",
  level = 3,
  action,
  className,
  compact,
}: Props) {
  const Heading = `h${level}` as "h2" | "h3" | "h4"
  return (
    <div
      role={tone === "error" ? "alert" : undefined}
      className={cn(
        "flex flex-col items-center justify-center gap-3 rounded-2xl border px-6 text-center",
        compact ? "py-8" : "py-14",
        tone === "error"
          ? "border-danger/40 bg-danger/10"
          : "border-dashed border-border bg-card/40",
        className,
      )}
    >
      <span
        className={cn(
          "flex size-14 items-center justify-center rounded-full",
          tone === "error" ? "bg-danger/20 text-danger" : "bg-secondary text-muted-foreground",
        )}
        aria-hidden
      >
        <Icon className="size-7" />
      </span>
      <Heading className="text-lg font-bold">{title}</Heading>
      <div className="max-w-md text-pretty text-base text-muted-foreground">
        {description}
      </div>
      {action && <div className="mt-1 flex flex-wrap justify-center gap-2">{action}</div>}
    </div>
  )
}
