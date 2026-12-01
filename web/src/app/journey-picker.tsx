import Link from "next/link";

import { GROUPS, isRealMode, type PaymentMode, SCENARIOS, type Scenario, whyNot } from "@/lib/scenarios";

// Every journey, grouped A–H. With `onChoose` each is a button (the /demo page); without,
// each links to /demo?scenario=<id> (the home page), and journeys that only play on real
// Razorpay aren't listed. With `mode`, a journey that can't be played in it is greyed out
// with the reason (#305).
export function JourneyPicker({
  onChoose,
  mode,
}: {
  onChoose?: (s: Scenario) => void;
  mode?: PaymentMode;
}) {
  if (SCENARIOS.length === 0) return <p>No journeys in this build.</p>;
  const box =
    "block w-full rounded-md border border-neutral-300 p-3 text-left hover:border-neutral-500 dark:border-neutral-700";
  const greyed =
    "block w-full cursor-not-allowed rounded-md border border-dashed border-neutral-300 p-3 text-left text-neutral-500 dark:border-neutral-700";
  return (
    <>
      {GROUPS.map((group) => {
        const inGroup = SCENARIOS.filter(
          (s) => s.group === group.id && (mode !== undefined || !isRealMode(s.payment_modes[0])),
        );
        return (
          <section key={group.id} className="flex flex-col gap-2">
            <h2 className="font-semibold">
              {group.id}. {group.name}
            </h2>
            {inGroup.length === 0 ? (
              <p className="text-sm text-neutral-500">Coming soon.</p>
            ) : (
              <ul className="flex flex-col gap-2">
                {inGroup.map((s) => {
                  const reason = mode === undefined ? null : whyNot(s, mode);
                  const body = (
                    <>
                      <span className="font-medium">
                        {s.id}. {s.title}
                      </span>
                      {reason !== null && (
                        <span className="mt-1 block text-sm text-neutral-600 dark:text-neutral-400">{reason}</span>
                      )}
                      {reason === null && (
                        <span className="mt-1 block text-sm text-neutral-600 dark:text-neutral-400">{s.story}</span>
                      )}
                    </>
                  );
                  return (
                    <li key={s.id}>
                      {onChoose ? (
                        <button
                          type="button"
                          disabled={reason !== null}
                          onClick={() => onChoose(s)}
                          className={reason === null ? box : greyed}
                        >
                          {body}
                        </button>
                      ) : (
                        <Link href={`/demo?scenario=${s.id}`} className={box}>
                          {body}
                        </Link>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        );
      })}
    </>
  );
}
