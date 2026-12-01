// The Scenario catalogue, as scripts/sync-scenarios.mjs copied it from demo/scenarios/
// after checking each file against demo/scenario.schema.json. Only the fields the page
// reads are typed here; the schema is the full format.
import data from "@/data/scenarios.json";

export type ChatLine = { speaker: "asha" | "shopbot" | "dealhunter"; text: string };

// Who says a chat line: Asha, ShopBot, or (B6) DealHunter, an Agent she never authorised.
export const SPEAKER_NAMES: Record<ChatLine["speaker"], string> = {
  asha: "Asha",
  shopbot: "ShopBot",
  dealhunter: "DealHunter",
};

// How a run is paid (#305): a card or one-time UPI, simulated or on Razorpay's test mode.
export type PaymentMode = "simulated_card" | "simulated_upi" | "real_card" | "real_upi";

export const MODE_NAMES: Record<PaymentMode, string> = {
  simulated_card: "Simulated card",
  simulated_upi: "Simulated UPI",
  real_card: "Real card (Razorpay test mode)",
  real_upi: "Real UPI (Razorpay test mode)",
};

export const PAYMENT_MODES = Object.keys(MODE_NAMES) as PaymentMode[];

export type Scenario = {
  id: string;
  title: string;
  group: string;
  playlists: string[];
  payment_modes: PaymentMode[];
  story: string;
  steps: unknown[];
  what_to_notice: string;
};

export const SCENARIOS: Scenario[] = (data as { scenarios: Scenario[] }).scenarios.map((s) => ({
  ...s,
  playlists: s.playlists ?? [],
  payment_modes: s.payment_modes ?? ["simulated_card"],
}));

const MODE_REASONS = (data as { mode_reasons: Record<string, Partial<Record<PaymentMode, string>>> }).mode_reasons;

// Why the Scenario can't be played in a mode, in one line; null if it can.
export function whyNot(s: Scenario, mode: PaymentMode): string | null {
  if (s.payment_modes.includes(mode)) return null;
  return MODE_REASONS[s.id]?.[mode] ?? "Not in this Payment mode.";
}

// Played through Razorpay's test mode: offered only when the API reaches it.
export const isRealMode = (mode: PaymentMode) => mode === "real_card" || mode === "real_upi";

// The groups in docs/demo-journeys.md.
export const GROUPS: { id: string; name: string }[] = [
  { id: "A", name: "The everyday yes" },
  { id: "B", name: "Hard limits (always a block)" },
  { id: "C", name: "Warning signs (ask Asha first)" },
  { id: "D", name: "Does the cart match what Asha asked for?" },
  { id: "E", name: "Asking Asha (step-up consent)" },
  { id: "F", name: "Paying, and when the payment goes wrong" },
  { id: "G", name: "Disputes" },
  { id: "H", name: "Refunds, proof, and keeping the business informed" },
];
