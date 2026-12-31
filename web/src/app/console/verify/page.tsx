import type { Metadata } from "next";

import { ConsoleApp } from "../console-app";

export const metadata: Metadata = {
  title: "Signing in · AgentPay Guard",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

// The emailed sign-in link lands here with its token in the URL fragment, which only the
// browser reads. The console trades it for a session and moves to /console at once.
export default function VerifyPage() {
  return <ConsoleApp />;
}
