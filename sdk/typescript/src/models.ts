/** What the SDK takes and returns: plain data, no dependencies. */

/** An amount in integer minor units (paise, cents) and an ISO currency. Never a float. */
export interface Money {
  readonly minor: number;
  readonly currency: string;
}

export interface Merchant {
  readonly id: string;
  readonly name: string;
  /** Four digits, as a string. */
  readonly mcc: string;
}

export interface LineItem {
  readonly description: string;
  readonly quantity: number;
  readonly unit_amount: Money;
}

export type PayStatus =
  /** A Payment was created: the money is moving. */
  | "paid"
  /** Still waiting for the Payer to approve; call `resume` later. */
  | "pending"
  /** The Payer said no. */
  | "declined"
  /** The approval window passed without an answer. */
  | "expired"
  /** The policy said no, or an approval was blocked: see reasonCodes. */
  | "blocked";

/** The whole outcome of `Guard.pay`, in one place. */
export interface PayResult {
  readonly status: PayStatus;
  /** The Decision's outcome: allow, step_up or block. */
  readonly outcome: string;
  readonly reasonCodes: readonly string[];
  readonly decisionId: string;
  readonly paymentId: string | null;
  readonly paymentStatus: string | null;
  readonly intentId: string | null;
  readonly paid: boolean;
}

/** The API's JSON answers, as the SDK reads them; other fields are passed through. */
export type Json = Record<string, unknown>;

/** Make sure an amount is whole minor units before it goes anywhere. */
export function money(minor: number, currency: string): Money {
  if (!Number.isSafeInteger(minor)) {
    throw new TypeError(`Money is integer minor units (paise, cents), not ${minor}.`);
  }
  return { minor, currency };
}
