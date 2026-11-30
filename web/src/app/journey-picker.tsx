import Link from "next/link";

import { GROUPS, isRealCard, isRealUpi, SCENARIOS, type Scenario } from "@/lib/scenarios";

// Every journey, grouped A–H. With `onChoose` each is a button (the /demo page); without,
// each links to /demo?scenario=<id> (the home page). Real journeys are listed only with
// `realCard` and `realUpi`, i.e. when the Demo runner reports Razorpay (#301, #304).
export function JourneyPicker({
  onChoose,
  realCard = false,
  realUpi = false,
}: {
  onChoose?: (s: Scenario) => void;
  realCard?: boolean;
  realUpi?: boolean;
}) {
  if (SCENARIOS.length === 0) return <p>No journeys in this build.</p>;
  const box =
    "block w-full rounded-md border border-neutral-300 p-3 text-left hover:border-neutral-500 dark:border-neutral-700";
  return (
    <>
      {GROUPS.map((group) => {
        const inGroup = SCENARIOS.filter(
          (s) => s.group === group.id && (realCard || !isRealCard(s)) && (realUpi || !isRealUpi(s)),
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
                  const body = (
                    <>
                      <span className="font-medium">
                        {s.id}. {s.title}
                      </span>
                      {(isRealCard(s) || isRealUpi(s)) && (
                        <span className="ml-2 rounded-full border border-violet-600 px-2 py-0.5 text-xs text-violet-700 dark:text-violet-300">
                          Real Razorpay test mode
                        </span>
                      )}
                      <span className="mt-1 block text-sm text-neutral-600 dark:text-neutral-400">{s.story}</span>
                    </>
                  );
                  return (
                    <li key={s.id}>
                      {onChoose ? (
                        <button type="button" onClick={() => onChoose(s)} className={box}>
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
