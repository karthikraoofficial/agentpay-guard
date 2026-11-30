// Razorpay's test Checkout, opened from Asha's phone in real card mode (#301, ADR-0035).
// The card details go to Razorpay's own frame: this page never sees them. Whether the card
// was registered is read from Razorpay by the Guard's API, never taken from the browser.
import type { Card } from "@/lib/runner-api";

type Options = {
  key: string;
  order_id: string;
  customer_id: string;
  recurring: boolean;
  name: string;
  description: string;
  handler: () => void;
};

declare global {
  interface Window {
    Razorpay?: new (options: Options) => { open: () => void };
  }
}

const SCRIPT = "https://checkout.razorpay.com/v1/checkout.js";
let loading: Promise<void> | null = null;

// Loaded on the first press only, so no other journey calls Razorpay.
function load(): Promise<void> {
  if (window.Razorpay) return Promise.resolve();
  loading ??= new Promise<void>((resolve, reject) => {
    const script = document.createElement("script");
    script.src = SCRIPT;
    script.onload = () => resolve();
    script.onerror = () => {
      loading = null;
      script.remove();
      reject(new Error("Razorpay Checkout didn't load"));
    };
    document.head.append(script);
  });
  return loading;
}

export async function openCheckout(
  registration: NonNullable<Card["registration"]>,
  onPaid: () => void,
): Promise<boolean> {
  try {
    await load();
  } catch {
    return false;
  }
  if (!window.Razorpay) return false;
  new window.Razorpay({
    key: registration.key_id,
    order_id: registration.registration_id,
    customer_id: registration.customer_ref,
    recurring: true,
    name: "AgentPay Guard demo",
    description: "Add a test card for ShopBot",
    handler: onPaid,
  }).open();
  return true;
}
