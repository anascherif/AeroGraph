import { type DashboardTab, panelHeadingId } from "@/lib/aerograph/nav-context"

interface Props {
  tab: DashboardTab
  title: string
  description: React.ReactNode
  actions?: React.ReactNode
}

/** Title block at the top of each tab panel; its h2 is a focus target. */
export function PanelHeader({ tab, title, description, actions }: Props) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0 max-w-2xl">
        <h2
          id={panelHeadingId(tab)}
          tabIndex={-1}
          className="text-2xl font-bold tracking-tight outline-none focus-visible:underline focus-visible:decoration-primary focus-visible:decoration-2 focus-visible:underline-offset-4 sm:text-3xl"
        >
          {title}
        </h2>
        <p className="mt-1.5 text-pretty text-base text-muted-foreground">{description}</p>
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  )
}
