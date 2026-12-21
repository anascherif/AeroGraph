import type { Metadata } from "next"
import { PhoneApp } from "@/components/aerograph/phone-mode"

export const metadata: Metadata = {
  title: "AeroGraph — Walk",
  description: "Phone mode: this phone's camera watches the way, and you ask by voice.",
}

export default function PhonePage() {
  return <PhoneApp />
}
