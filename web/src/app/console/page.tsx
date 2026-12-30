import type { Metadata } from "next";

import { ConsoleApp } from "./console-app";

export const metadata: Metadata = {
  title: "Console · AgentPay Guard",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

// Everything here is per signed-in session, held in the page's memory, so the page is a
// Client Component and this server page renders nothing request-specific.
export default function ConsolePage() {
  return <ConsoleApp />;
}
