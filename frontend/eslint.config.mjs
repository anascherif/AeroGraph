import nextVitals from "eslint-config-next/core-web-vitals"
import nextTs from "eslint-config-next/typescript"

const config = [
  ...nextVitals,
  ...nextTs,
  {
    rules: {
      // Most hits read localStorage or browser state after hydration, which
      // has to happen in an effect. Tracked in docs/ROADMAP.md.
      "react-hooks/set-state-in-effect": "warn",
    },
  },
  {
    ignores: [".next/**", "node_modules/**", "next-env.d.ts", "components/ui/**"],
  },
]

export default config
