"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type ReactNode } from "react";

import { openCheckout } from "@/lib/razorpay-checkout";
import { OUTCOME_TEXT, reasonText } from "@/lib/reason-codes";
import { FACT_TEXT } from "@/lib/review-api";
import {
  demoStatus,
  nextStep,
  startRun,
  REAL_UPI_APPROVES,
  REAL_UPI_DECLINES,
  UPI_APPROVES,
  UPI_DECLINES,
  verifyRun,
  type Card,
  type ConsentStatus,
  type DisputeView,
  type Failure,
  type IntentVerdict,
  type Json,
  type PackCheck,
  type ReceivedWebhook,
  type Verification,
} from "@/lib/runner-api";
import { PLAYLISTS, playlistById, playlistScenarios, type Playlist } from "@/lib/playlists";
import {
  isRealMode,
  MODE_NAMES,
  type PaymentMode,
  PAYMENT_MODES,
  SCENARIOS,
  SPEAKER_NAMES,
  type Scenario,
  whyNot,
} from "@/lib/scenarios";

import { JourneyPicker } from "../journey-picker";

const STEP_PAUSE_MS = 1200; // between turns while playing
const POLL_MS = 2000; // while a step waits on the worker or a person
const MAX_POLLS = 120; // about four minutes, for the worker
const HUMAN_POLLS = 330; // about eleven minutes: past a Consent request's 10-minute TTL
const STATUS_POLL_MS = 10000; // how often the page checks for a simulated rail outage
const NEXT_JOURNEY_PAUSE_MS = 2500; // in a playlist, before the next journey starts

type Pane = "chat" | "phone" | "inspector";

type Run = {
  scenario: Scenario;
  mode: PaymentMode;
  runId: string | null;
  steps: number;
  cards: Card[];
  next: number;
  busy: boolean;
  waiting: Card | null;
  playing: boolean;
  // A fast-forward stopped Play: pressing it carries on playing.
  resume: boolean;
  failure: Failure | null;
  // Playlist mode (#287): the playlist and which of its journeys this is.
  playlist: { playlist: Playlist; index: number } | null;
};

const ACTOR = {
  agent: "ShopBot",
  tenant: "Wallet app",
  payer: "Asha",
  reviewer: "Reviewer",
  visitor: "Demo control",
  webhooks: "Wallet app's systems",
} as const;

const sleep = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms));

function failureText(failure: Failure): string {
  switch (failure.kind) {
    case "busy":
      return failure.seconds > 120
        ? `The demo is busy. Try again in ${Math.ceil(failure.seconds / 60)} minutes.`
        : `The demo is busy. Try again in ${failure.seconds} seconds.`;
    case "gone":
      return "This run has ended (it expired, or the demo restarted). Start it again.";
    case "failed":
      return `A step failed: ${failure.detail}`;
    case "unreachable":
      return "We couldn't reach the demo. Check your connection and try again.";
  }
}

export function DemoStudio() {
  return (
    <>
      <OutageBanner />
      <Studio />
    </>
  );
}

// A simulated rail outage affects every visitor, so every open page says so (ADR-0032).
function OutageBanner() {
  const [outage, setOutage] = useState(false);

  useEffect(() => {
    let live = true;
    const check = async () => {
      const status = await demoStatus();
      if (live) setOutage(status.rail_outage);
    };
    void check();
    const timer = window.setInterval(() => void check(), STATUS_POLL_MS);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, []);

  if (!outage) return null;
  return (
    <p role="status" className="border-b border-amber-300 bg-amber-50 px-4 py-2 text-center text-sm dark:border-amber-800 dark:bg-amber-950">
      A visitor is running a simulated bank outage. Payments are refused for up to a minute, and
      Decisions still work.
    </p>
  );
}

function Studio() {
  const [run, setRun] = useState<Run | null>(null);
  const [pane, setPane] = useState<Pane>("chat");
  // Bumped when the visitor leaves a run, so its loops stop.
  const generation = useRef(0);
  // The run as the async loops see it; every change goes through `update` or `choose`.
  const current = useRef<Run | null>(null);

  useEffect(() => () => void (generation.current += 1), []);

  function update(gen: number, change: Partial<Run>) {
    if (gen !== generation.current) return;
    setRun((r) => (r ? { ...r, ...change } : r));
    if (current.current) current.current = { ...current.current, ...change };
  }

  // Without a mode, the Scenario's own first one: a playlist plays each journey as written.
  function choose(scenario: Scenario | null, playlist: Run["playlist"] = null, mode?: PaymentMode) {
    generation.current += 1;
    setPane("chat");
    const fresh: Run | null =
      scenario && {
        scenario,
        mode: mode ?? scenario.payment_modes[0],
        runId: null,
        steps: scenario.steps.length + 1,
        cards: [],
        next: 0,
        busy: false,
        waiting: null,
        playing: false,
        resume: false,
        failure: null,
        playlist,
      };
    current.current = fresh;
    setRun(fresh);
  }

  // A playlist from its first journey, playing at once.
  function startPlaylist(playlist: Playlist) {
    const first = playlistScenarios(playlist)[0];
    if (!first) return;
    choose(first, { playlist, index: 0 });
    void play();
  }

  // The next journey of the playlist, if there is one.
  function nextInPlaylist(): { scenario: Scenario; playlist: NonNullable<Run["playlist"]> } | null {
    const at = current.current?.playlist;
    if (!at) return null;
    const scenario = playlistScenarios(at.playlist)[at.index + 1];
    return scenario ? { scenario, playlist: { playlist: at.playlist, index: at.index + 1 } } : null;
  }

  // /demo?playlist=pitch plays that playlist (the home page's "Try the demo"), and
  // /demo?scenario=A1 opens that journey, with &mode=simulated_upi in that Payment mode.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const playlist = playlistById(params.get("playlist"));
    const scenario = SCENARIOS.find((s) => s.id === params.get("scenario"));
    // After the first render, which prerendered the picker without the URL.
    const opened = window.setTimeout(() => {
      if (playlist) startPlaylist(playlist);
      else if (scenario) {
        const asked = PAYMENT_MODES.find((m) => m === params.get("mode"));
        choose(scenario, null, asked && whyNot(scenario, asked) === null ? asked : undefined);
      }
    }, 0);
    return () => window.clearTimeout(opened);
    // Once, on arrival.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // One turn: start the run if needed, then run the next step, polling while it waits.
  // Returns false when the run can't go on (finished, failed or left).
  async function turn(gen: number, press = false, upiAddress: string | null = null): Promise<boolean> {
    const r = current.current;
    if (!r || r.busy || gen !== generation.current) return false;
    if (r.cards.at(-1)?.finished) return false;
    update(gen, { busy: true, failure: null });
    let runId = r.runId;
    if (runId === null) {
      const started = await startRun(r.scenario.id, r.mode);
      if (!started.ok) {
        update(gen, { busy: false, failure: started.failure, playing: false });
        return false;
      }
      // A runner from before #305 ignores the mode: never show a run as one it isn't.
      if ((started.data.payment_mode ?? r.scenario.payment_modes[0]) !== r.mode) {
        const failure: Failure = { kind: "failed", detail: "this demo can't play that Payment mode yet" };
        update(gen, { busy: false, failure, playing: false });
        return false;
      }
      runId = started.data.run_id;
      update(gen, { runId, steps: started.data.steps });
    }
    for (let polls = 0; ; polls += 1) {
      // Only the first ask carries the press or the address; a retry of this loop just reads.
      const answer = await nextStep(runId, r.next, press && polls === 0, polls === 0 ? upiAddress : null);
      if (gen !== generation.current) return false;
      if (!answer.ok) {
        update(gen, { busy: false, waiting: null, failure: answer.failure, playing: false });
        return false;
      }
      const card = answer.data;
      if (!card.waiting) {
        // Asha has answered: at phone width, go back to the chat, which carries on.
        if ((card.actor === "payer" || card.registration) && window.matchMedia("(max-width: 767px)").matches) setPane("chat");
        const cards = [...(current.current?.cards ?? []), card];
        update(gen, { cards, next: r.next + 1, busy: false, waiting: null });
        if (card.finished) update(gen, { playing: false });
        return !card.finished;
      }
      if (card.fast_forward || card.upi) {
        // The visitor's turn: Play stops here until they press the button (or, on UPI,
        // approve or decline on Asha's phone), then carries on.
        update(gen, { busy: false, waiting: card, playing: false, resume: r.playing });
        if (card.upi && window.matchMedia("(max-width: 767px)").matches) setPane("phone");
        return false;
      }
      update(gen, { waiting: card });
      // Asha answers on her phone: at phone width, show it.
      if ((card.link || card.registration) && window.matchMedia("(max-width: 767px)").matches) setPane("phone");
      if (polls >= (card.actor === "payer" ? HUMAN_POLLS : MAX_POLLS)) break;
      await sleep(POLL_MS);
      if (gen !== generation.current) return false;
    }
    update(gen, {
      busy: false,
      waiting: null,
      playing: false,
      failure: { kind: "failed", detail: "still waiting after a few minutes" },
    });
    return false;
  }

  async function play() {
    const gen = generation.current;
    update(gen, { playing: true, resume: false });
    while (current.current?.playing && gen === generation.current) {
      if (!(await turn(gen))) break;
      await sleep(STEP_PAUSE_MS);
    }
    const finished = current.current?.cards.at(-1)?.finished ?? false;
    update(gen, { playing: false });
    // In a playlist, a journey that ended as it should leads on to the next one.
    const next = finished ? nextInPlaylist() : null;
    if (next && gen === generation.current) {
      await sleep(NEXT_JOURNEY_PAUSE_MS);
      if (gen !== generation.current) return;
      choose(next.scenario, next.playlist);
      void play();
    }
  }

  // The visitor presses a fast-forward. If it stopped Play, Play carries on after it.
  async function press() {
    const gen = generation.current;
    const resume = current.current?.resume ?? false;
    const ok = await turn(gen, true);
    if (resume && ok && gen === generation.current) void play();
  }

  // Asha answers a one-time UPI step on her phone. If it stopped Play, Play carries on.
  async function answerUpi(address: string) {
    const gen = generation.current;
    const resume = current.current?.resume ?? false;
    const ok = await turn(gen, false, address);
    if (resume && ok && gen === generation.current) void play();
  }

  if (run === null) return <Picker onChoose={(s, mode) => choose(s, null, mode)} onPlaylist={startPlaylist} />;
  const upNext = run.playlist ? playlistScenarios(run.playlist.playlist)[run.playlist.index + 1] : undefined;

  const finished = run.cards.at(-1)?.finished ?? false;
  const decision = [...run.cards].reverse().find((c) => c.decision)?.decision ?? null;
  // The latest Payer step: still waiting on Asha, or answered.
  const asking =
    [...run.cards, ...(run.waiting ? [run.waiting] : [])].reverse().find((c) => c.link || c.upi || c.registration) ?? null;

  return (
    <main className="mx-auto flex w-full max-w-7xl flex-1 flex-col gap-4 px-4 py-6">
      <header className="flex flex-col gap-2">
        <button type="button" onClick={() => choose(null)} className="self-start text-sm underline">
          ← All journeys
        </button>
        {run.playlist && (
          <PlaylistProgress playlist={run.playlist.playlist} index={run.playlist.index} />
        )}
        <h1 className="text-xl font-semibold">
          {run.scenario.id}. {run.scenario.title}{" "}
          <span
            className={`ml-1 inline-block rounded-full border px-2 py-0.5 align-middle text-xs font-normal ${
              isRealMode(run.mode)
                ? "border-violet-600 text-violet-700 dark:text-violet-300"
                : "border-neutral-400 text-neutral-600 dark:text-neutral-400"
            }`}
          >
            {MODE_NAMES[run.mode]}
          </span>
        </h1>
        <p className="max-w-3xl text-sm text-neutral-700 dark:text-neutral-300">{run.scenario.story}</p>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={run.busy || run.playing || finished}
            onClick={() => void turn(generation.current)}
            className="rounded-md border border-neutral-300 px-3 py-1.5 text-sm disabled:opacity-40 dark:border-neutral-700"
          >
            {run.cards.length === 0 ? "Start: first turn" : "Next turn"}
          </button>
          {run.playing ? (
            <button
              type="button"
              onClick={() => update(generation.current, { playing: false })}
              className="rounded-md bg-neutral-900 px-3 py-1.5 text-sm text-white dark:bg-neutral-100 dark:text-neutral-900"
            >
              Pause
            </button>
          ) : (
            <button
              type="button"
              disabled={run.busy || finished}
              onClick={() => void play()}
              className="rounded-md bg-neutral-900 px-3 py-1.5 text-sm text-white disabled:opacity-40 dark:bg-neutral-100 dark:text-neutral-900"
            >
              Play
            </button>
          )}
          <span className="text-xs text-neutral-500 tabular-nums">
            Turn {Math.min(run.cards.length, run.steps)} of {run.steps}
          </span>
          {finished && upNext && run.playlist && !run.playing && (
            <button
              type="button"
              onClick={() => {
                choose(upNext, { playlist: run.playlist!.playlist, index: run.playlist!.index + 1 });
                void play();
              }}
              className="rounded-md border border-sky-700 px-3 py-1.5 text-sm text-sky-800 dark:text-sky-300"
            >
              Next: {upNext.id} →
            </button>
          )}
        </div>
        {run.failure && (
          <p role="alert" className="rounded-md border border-amber-300 bg-amber-50 p-2 text-sm dark:border-amber-800 dark:bg-amber-950">
            {failureText(run.failure)}
          </p>
        )}
      </header>

      <nav className="grid grid-cols-3 gap-1 md:hidden" aria-label="Panes">
        {(["chat", "phone", "inspector"] as const).map((p) => (
          <button
            key={p}
            type="button"
            onClick={() => setPane(p)}
            aria-pressed={pane === p}
            className={`rounded-md border px-2 py-1.5 text-sm capitalize ${
              pane === p
                ? "border-neutral-900 bg-neutral-900 text-white dark:border-neutral-100 dark:bg-neutral-100 dark:text-neutral-900"
                : "border-neutral-300 dark:border-neutral-700"
            }`}
          >
            {p === "inspector" ? "Guard inspector" : p}
          </button>
        ))}
      </nav>

      <div className="grid min-w-0 gap-4 md:grid-cols-[minmax(0,1.5fr)_minmax(0,0.8fr)_minmax(0,1fr)]">
        <section className={`${pane === "chat" ? "" : "hidden"} min-w-0 md:block`} aria-label="Chat">
          <h2 className="mb-2 text-sm font-semibold text-neutral-500">Chat: Asha and ShopBot</h2>
          <Chat
            cards={run.cards}
            realUpi={run.mode === "real_upi"}
            waiting={run.waiting}
            busy={run.busy}
            onPress={() => void press()}
          />
          {finished && <Ending scenario={run.scenario} card={run.cards.at(-1)!} />}
        </section>
        <section className={`${pane === "phone" ? "" : "hidden"} min-w-0 md:block`} aria-label="Phone">
          <h2 className="mb-2 text-sm font-semibold text-neutral-500">Asha&apos;s phone</h2>
          <Phone card={asking} busy={run.busy} realUpi={run.mode === "real_upi"} onUpi={(address) => void answerUpi(address)} />
        </section>
        <section className={`${pane === "inspector" ? "" : "hidden"} min-w-0 md:block`} aria-label="Guard inspector">
          <h2 className="mb-2 text-sm font-semibold text-neutral-500">Guard inspector</h2>
          <Inspector key={decision?.audit_record_id ?? "none"} decision={decision} runId={run.runId} />
          {finished && (
            <p className="mt-3 rounded-md border border-sky-300 bg-sky-50 p-3 text-sm dark:border-sky-800 dark:bg-sky-950">
              <span className="font-semibold">What to notice: </span>
              {run.scenario.what_to_notice}
            </p>
          )}
        </section>
      </div>
    </main>
  );
}

function Picker({
  onChoose,
  onPlaylist,
}: {
  onChoose: (s: Scenario, mode: PaymentMode) => void;
  onPlaylist: (p: Playlist) => void;
}) {
  const [instrument, setInstrument] = useState<"card" | "upi">("card");
  const [onRealRail, setOnRealRail] = useState(false);
  // Real modes appear only once the runner says Razorpay is set up (#301, #304).
  const [real, setReal] = useState({ card: false, upi: false });
  useEffect(() => {
    let live = true;
    void demoStatus().then((status) => {
      if (live) setReal({ card: status.real_card, upi: status.real_upi });
    });
    return () => {
      live = false;
    };
  }, []);
  const mode: PaymentMode = `${onRealRail && real[instrument] ? "real" : "simulated"}_${instrument}`;
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <header className="flex flex-col gap-2">
        <h1 className="text-2xl font-semibold">AgentPay Guard demo</h1>
        <p className="text-neutral-700 dark:text-neutral-300">
          Asha uses ShopBot, an AI shopping assistant. Before ShopBot pays, it asks AgentPay Guard.
          Pick a journey and watch it play: the conversation is scripted, but every call to the
          Guard is real, and so is every Decision and Audit record. No real money moves.
        </p>
        <p className="text-sm">
          <Link href="/how-it-works" className="underline">
            How it works
          </Link>{" "}
          ·{" "}
          <Link href="/ops" className="underline">
            Ops console
          </Link>
        </p>
      </header>
      {PLAYLISTS.length > 0 && (
        <section className="flex flex-col gap-2" aria-label="Playlists">
          <h2 className="font-semibold">Playlists</h2>
          <ul className="flex flex-col gap-2">
            {PLAYLISTS.map((p) => (
              <li key={p.id}>
                <button
                  type="button"
                  onClick={() => onPlaylist(p)}
                  className="w-full rounded-md border border-sky-300 bg-sky-50 p-3 text-left hover:border-sky-500 dark:border-sky-800 dark:bg-sky-950"
                >
                  <span className="font-medium">▶ {p.title}</span>{" "}
                  <span className="text-sm text-neutral-600 dark:text-neutral-400">
                    ({p.length}; {p.journeys.join(" → ")})
                  </span>
                  <span className="mt-1 block text-sm text-neutral-600 dark:text-neutral-400">{p.story}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
      <section className="flex flex-col gap-3" aria-label="Payment mode">
        <h2 className="font-semibold">How Asha pays</h2>
        <div className="flex flex-wrap gap-x-8 gap-y-3">
          <Choice
            legend="With"
            name="instrument"
            value={instrument}
            options={[
              ["card", "Card"],
              ["upi", "UPI"],
            ]}
            onPick={(v) => setInstrument(v)}
          />
          {real[instrument] && (
            <Choice
              legend="Money moves on"
              name="rail"
              value={onRealRail ? "real" : "simulated"}
              options={[
                ["simulated", "Simulated rail"],
                ["real", "Real Razorpay test mode"],
              ]}
              onPick={(v) => setOnRealRail(v === "real")}
            />
          )}
        </div>
        <p className="text-sm text-neutral-600 dark:text-neutral-400" aria-live="polite">
          {SCENARIOS.filter((s) => whyNot(s, mode) === null).length} of {SCENARIOS.length} journeys play on{" "}
          {MODE_NAMES[mode]}. The Guard decides the same way in every mode.
        </p>
      </section>
      <JourneyPicker onChoose={(s) => onChoose(s, mode)} mode={mode} />
    </main>
  );
}

// One either/or choice, as a row of radio buttons.
function Choice<T extends string>({
  legend,
  name,
  value,
  options,
  onPick,
}: {
  legend: string;
  name: string;
  value: T;
  options: [T, string][];
  onPick: (value: T) => void;
}) {
  return (
    <fieldset className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
      <legend className="mb-1 text-neutral-600 dark:text-neutral-400">{legend}</legend>
      {options.map(([id, label]) => (
        <label key={id} className="flex cursor-pointer items-center gap-2 py-1">
          <input type="radio" name={name} checked={value === id} onChange={() => onPick(id)} />
          {label}
        </label>
      ))}
    </fieldset>
  );
}

// Playlist mode: which journey of the playlist is playing, and the ones around it.
function PlaylistProgress({ playlist, index }: { playlist: Playlist; index: number }) {
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm" aria-label="Playlist progress">
      <span className="font-medium">
        {playlist.title}: journey {index + 1} of {playlist.journeys.length}
      </span>
      <ol className="flex flex-wrap gap-1">
        {playlist.journeys.map((id, i) => (
          <li
            key={id}
            aria-current={i === index ? "step" : undefined}
            className={`rounded-full border px-2 py-0.5 text-xs tabular-nums ${
              i === index
                ? "border-sky-700 bg-sky-700 text-white"
                : i < index
                  ? "border-emerald-600 text-emerald-700 dark:text-emerald-400"
                  : "border-neutral-300 text-neutral-500 dark:border-neutral-700"
            }`}
          >
            {i < index ? "✓ " : ""}
            {id}
          </li>
        ))}
      </ol>
    </div>
  );
}

function Chat({
  cards,
  waiting,
  busy,
  realUpi,
  onPress,
}: {
  cards: Card[];
  realUpi: boolean;
  waiting: Card | null;
  busy: boolean;
  onPress: () => void;
}) {
  if (cards.length === 0 && !waiting) {
    return <p className="text-sm text-neutral-500">Press Play, or take it one turn at a time.</p>;
  }
  return (
    <ol className="flex flex-col gap-3">
      {cards.map((card) => (
        <li key={card.step} className="flex flex-col gap-2">
          {card.chat.map((line, i) => (
            <p
              key={i}
              className={`max-w-[85%] rounded-2xl px-3 py-2 text-sm ${
                line.speaker === "asha"
                  ? "self-end bg-sky-100 dark:bg-sky-900"
                  : "self-start bg-neutral-100 dark:bg-neutral-800"
              }`}
            >
              <span className="block text-xs font-semibold">{SPEAKER_NAMES[line.speaker]}</span>
              {line.text}
            </p>
          ))}
          {card.call && <CallCard card={card} />}
          {typeof card.call?.response.tampered_seq === "number" && <TamperResult response={card.call.response} />}
          {card.registration && <RegistrationCharge registration={card.registration} />}
          {card.call && "rail_order_id" in card.call.response && <RailOrder order={card.call.response} />}
          {!realUpi && card.call?.name === "create_payment" && card.call.response.rail === "razorpay" && (
            <RealPayment payment={card.call.response} />
          )}
          {realUpi && card.call && <RealUpi response={card.call.response} />}
          {card.refused && <Refused code={card.refused} />}
          {card.intent && <CartCheck intent={card.intent} />}
          {card.dispute && <DisputeCard dispute={card.dispute} />}
          {card.pack_check && <PackCheckCard check={card.pack_check} />}
          {card.webhooks && <WebhooksCard events={card.webhooks} />}
          {card.decision && <Verdict decision={card.decision} />}
          {card.actor === "payer" && card.consent && <Answer consent={card.consent} />}
        </li>
      ))}
      {waiting?.fast_forward && (
        <li className="flex flex-col gap-2">
          {waiting.chat.map((line, i) => (
            <p key={i} className="max-w-[85%] self-start rounded-2xl bg-neutral-100 px-3 py-2 text-sm dark:bg-neutral-800">
              <span className="block text-xs font-semibold">{SPEAKER_NAMES[line.speaker]}</span>
              {line.text}
            </p>
          ))}
          <button
            type="button"
            disabled={busy}
            onClick={onPress}
            className="self-center rounded-full bg-sky-700 px-4 py-2 text-sm font-medium text-white hover:bg-sky-800 disabled:opacity-50"
          >
            {waiting.switch ? "⚡" : "⏩"} {waiting.fast_forward}
          </button>
          <p className="text-center text-xs text-neutral-500">
            {waiting.switch
              ? "A Demo control forces this failure, on pretend money. No record is edited."
              : "A Demo control ends this timer now. No clock moves and no record is edited."}
          </p>
        </li>
      )}
      {waiting && !waiting.fast_forward && (
        <li className="text-sm text-neutral-500" aria-live="polite">
          {waiting.registration
            ? "Waiting for Asha to add her card in Razorpay Checkout, on her phone…"
            : waiting.call && "rail_order_id" in waiting.call.response
            ? "Waiting for Razorpay to list the order (about 25 seconds)…"
            : waiting.actor === "payer"
            ? "Waiting for Asha to approve or decline on her phone…"
            : waiting.actor === "reviewer"
              ? "Waiting for the reviewer to sign off or regenerate in the dispute viewer…"
              : waiting.call?.name === "get_payment"
                ? "Waiting for the bank to take the money…"
                : waiting.dispute
                  ? "Waiting for the Evidence pack to be built…"
                  : waiting.actor === "webhooks"
                    ? "Waiting for the Guard's webhooks to reach the wallet app…"
                    : "Waiting…"}
        </li>
      )}
    </ol>
  );
}

// H6: what Verify said about the altered copy of the Audit chain.
function TamperResult({ response }: { response: Json }) {
  const altered = Number(response.tampered_seq);
  const broken = response.first_broken_seq;
  const caught = response.clean === false && broken === altered;
  return (
    <div
      className={`rounded-md border p-2 text-sm ${
        caught
          ? "border-emerald-300 bg-emerald-50 dark:border-emerald-800 dark:bg-emerald-950"
          : "border-red-300 bg-red-50 dark:border-red-800 dark:bg-red-950"
      }`}
    >
      <p className="font-semibold">
        {caught ? `Tampering caught at record ${altered}.` : `Verify did not point at record ${altered}.`}
      </p>
      <p className="text-xs">
        Record {altered} was altered in a copy of the Audit chain. Verify on the copy reports{" "}
        {broken === null ? "no break" : `the first break at record ${String(broken)}`}. The real records were
        not changed.
      </p>
    </div>
  );
}

function CallCard({ card }: { card: Card }) {
  const call = card.call!;
  return (
    <div className="min-w-0 rounded-md border border-neutral-300 p-2 text-sm dark:border-neutral-700">
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="text-xs text-neutral-500">
          {card.actor === "payer" && call.name.startsWith("GET ") ? "Wallet app checked" : `${ACTOR[card.actor]} called`}
        </span>
        <code className="font-mono text-xs font-semibold break-all">{call.name}</code>
        <span className="text-xs text-neutral-500">{call.kind === "tool" ? "(MCP tool)" : "(HTTP route)"}</span>
      </div>
      <details className="mt-1">
        <summary className="cursor-pointer text-xs text-neutral-600 dark:text-neutral-400">Request and response</summary>
        <JsonBlock label="Request" value={call.request} />
        <JsonBlock label="Response" value={call.response} />
      </details>
    </div>
  );
}

function JsonBlock({ label, value }: { label: string; value: unknown }) {
  return (
    <div className="mt-1">
      <div className="text-xs font-semibold">{label}</div>
      <pre className="max-h-64 overflow-auto rounded bg-neutral-50 p-2 text-xs dark:bg-neutral-900">
        {value === null ? "(none)" : JSON.stringify(value, null, 2)}
      </pre>
    </div>
  );
}

const OUTCOME_TONE = {
  allow: "border-emerald-300 bg-emerald-50 dark:border-emerald-800 dark:bg-emerald-950",
  step_up: "border-amber-300 bg-amber-50 dark:border-amber-800 dark:bg-amber-950",
  block: "border-red-300 bg-red-50 dark:border-red-800 dark:bg-red-950",
} as const;

function Verdict({ decision }: { decision: NonNullable<Card["decision"]> }) {
  return (
    <div className={`rounded-md border p-2 text-sm ${OUTCOME_TONE[decision.outcome]}`}>
      <div className="font-semibold">{OUTCOME_TEXT[decision.outcome] ?? decision.outcome}</div>
      {decision.reason_codes.length === 0 ? (
        <p className="text-xs">No Reason codes: nothing about this payment needed a second look.</p>
      ) : (
        <ul className="mt-1 flex flex-col gap-1">
          {decision.reason_codes.map((code) => (
            <li key={code} className="text-xs">
              <code className="font-mono font-semibold">{code}</code>: {reasonText(code)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

const DISPUTE_TEXT: Record<DisputeView["status"], string> = {
  open: "Dispute opened. The Evidence pack is being built.",
  in_review: "The Evidence pack is ready for a reviewer.",
  ready: "Signed off: this exact pack version is approved to send.",
  expired: "The deadline passed before a Sign-off.",
  withdrawn: "Withdrawn: the Dispute is closed.",
};

const STRENGTH_TONE = {
  strong: OUTCOME_TONE.allow,
  mixed: OUTCOME_TONE.step_up,
  weak: OUTCOME_TONE.block,
} as const;

function DisputeCard({ dispute }: { dispute: DisputeView }) {
  const tone = dispute.evidence_strength ? STRENGTH_TONE[dispute.evidence_strength] : "border-neutral-300 dark:border-neutral-700";
  return (
    <div className={`rounded-md border p-2 text-sm ${tone}`}>
      <div className="font-semibold">{DISPUTE_TEXT[dispute.status]}</div>
      {dispute.pack_version !== null && (
        <p className="text-xs">
          Pack v{dispute.pack_version}
          {dispute.evidence_strength && (
            <>
              , evidence <span className="font-semibold">{dispute.evidence_strength}</span>
            </>
          )}
          , narrative written by {dispute.narrative_source === "model" ? "the model" : "code"}.
          {dispute.signed_off_version !== null && ` Version ${dispute.signed_off_version} signed off by ${dispute.reviewer}.`}
        </p>
      )}
      {dispute.visa_code && (
        <p className="text-xs">
          Filed under Visa {dispute.visa_code}, Mastercard {dispute.mastercard_code}.
          {dispute.missing_evidence.length > 0 &&
            ` Missing for strong evidence: ${dispute.missing_evidence.map((f) => FACT_TEXT[f] ?? f).join("; ")}.`}
        </p>
      )}
      {dispute.narrative_note && (
        <p role="status" className="mt-1 rounded border border-amber-300 bg-amber-50 p-1 text-xs dark:border-amber-800 dark:bg-amber-950">
          ⚑ Written by code from a template: the AI writer was unavailable. Every claim still cites its record.
        </p>
      )}
    </div>
  );
}

// H8: the Tenant webhooks the wallet app's systems received about this run.
function WebhooksCard({ events }: { events: ReceivedWebhook[] }) {
  return (
    <div className="rounded-md border border-neutral-300 p-2 text-sm dark:border-neutral-700">
      <div className="font-semibold">Webhooks the wallet app received</div>
      {events.length === 0 ? (
        <p className="text-xs text-neutral-500">None yet.</p>
      ) : (
        <ul className="mt-1 flex flex-col gap-1">
          {events.map((event) => (
            <li key={event.event_id} className="text-xs">
              <span className="text-emerald-700 dark:text-emerald-400">✓ signature verified</span>{" "}
              <code className="font-semibold">{event.event_type}</code>{" "}
              <span className="text-neutral-500">
                {event.event_id}, signed {new Date(event.signed_at).toLocaleTimeString()}
              </span>
            </li>
          ))}
        </ul>
      )}
      <p className="mt-1 text-xs text-neutral-500">
        Each is signed with the wallet app&apos;s own secret (X-AgentPay-Signature). The receiver keeps only
        those whose signature checks out, and each event once.
      </p>
    </div>
  );
}

function packCheckText(check: PackCheck): string {
  if (check.versions.length === 0) return "No pack built yet.";
  if (check.status === "pack_problem") return `Couldn't check: ${check.pack_problems.join("; ")}`;
  return check.versions
    .map((v) =>
      v.problems.length > 0
        ? `v${v.version}: ${v.problems.join("; ")}.`
        : `v${v.version} matches the Audit chain${v.signed_off ? " and the hash its Sign-off recorded" : ""}.`,
    )
    .join(" ");
}

function PackCheckCard({ check }: { check: PackCheck }) {
  return (
    <div className={`rounded-md border p-2 text-sm ${check.clean ? OUTCOME_TONE.allow : OUTCOME_TONE.block}`}>
      <div className="font-semibold">{check.clean ? "verify-pack: clean" : "verify-pack: something changed"}</div>
      <p className="text-xs">{packCheckText(check)}</p>
    </div>
  );
}

const VERDICT_TEXT: Record<IntentVerdict, string> = {
  match: "Cart check: match. The cart is what Asha asked for.",
  mismatch: "Cart check: mismatch. The cart isn't what Asha asked for.",
  unknown: "Cart check: unsure. It can't confirm the cart, and unsure never counts as yes.",
};

const VERDICT_TONE: Record<IntentVerdict, string> = {
  match: OUTCOME_TONE.allow,
  mismatch: OUTCOME_TONE.step_up,
  unknown: OUTCOME_TONE.step_up,
};

// Why a check came back unsure without the model's word (FailureCause).
const CAUSE_TEXT: Record<string, string> = {
  capped: "The demo's AI budget for today is used up (the Model spend cap), so no model was asked.",
  disabled: "The AI is switched off, so no model was asked.",
  timeout: "The model didn't answer in time.",
  error: "The model couldn't be reached.",
  unparseable: "The model's answer wasn't one of match, mismatch or unsure.",
};

function CartCheck({ intent }: { intent: NonNullable<Card["intent"]> }) {
  return (
    <div className={`rounded-md border p-2 text-sm ${VERDICT_TONE[intent.verdict]}`}>
      <div className="font-semibold">{VERDICT_TEXT[intent.verdict]}</div>
      {intent.failure_cause && (
        <p className="text-xs">{CAUSE_TEXT[intent.failure_cause] ?? `Cause: ${intent.failure_cause}.`}</p>
      )}
      {intent.differs && intent.scripted && (
        <p role="status" className="mt-1 rounded border border-red-300 bg-red-50 p-1 text-xs dark:border-red-800 dark:bg-red-950">
          ⚑ The live model said <code className="font-mono">{intent.verdict}</code>, but this journey was
          written for <code className="font-mono">{intent.scripted}</code>. The run carries on with the live
          answer, so what follows is what really happened.
        </p>
      )}
    </div>
  );
}

const ANSWER_TEXT: Record<ConsentStatus, string> = {
  pending: "Asha hasn't answered yet.",
  approved: "Asha approved. ShopBot may now pay.",
  declined: "Asha declined. No payment can be made on this request.",
  expired: "Asha didn't answer in time, so the request expired. Silence never means yes.",
  blocked: "Asha approved, but the Guard checked again and blocked it:",
};

const ANSWER_TONE: Record<ConsentStatus, string> = {
  pending: "border-neutral-300 dark:border-neutral-700",
  approved: "border-emerald-300 bg-emerald-50 dark:border-emerald-800 dark:bg-emerald-950",
  declined: "border-amber-300 bg-amber-50 dark:border-amber-800 dark:bg-amber-950",
  expired: "border-amber-300 bg-amber-50 dark:border-amber-800 dark:bg-amber-950",
  blocked: "border-red-300 bg-red-50 dark:border-red-800 dark:bg-red-950",
};

function Answer({ consent }: { consent: NonNullable<Card["consent"]> }) {
  return (
    <div className={`rounded-md border p-2 text-sm ${ANSWER_TONE[consent.status]}`}>
      <div className="font-semibold">{ANSWER_TEXT[consent.status]}</div>
      {consent.reason_codes?.[0] && (
        // The re-check's primary Reason code says why (ADR-0010).
        <p className="mt-1 text-xs">
          <code className="font-mono font-semibold">{consent.reason_codes[0]}</code>:{" "}
          {reasonText(consent.reason_codes[0])}
        </p>
      )}
    </div>
  );
}

function Refused({ code }: { code: string }) {
  return (
    <div className={`rounded-md border p-2 text-sm ${OUTCOME_TONE.block}`}>
      <span className="font-semibold">Refused: </span>
      <code className="font-mono">{code}</code>
      {code === "INSUFFICIENT_SCOPE" && (
        <p className="text-xs">ShopBot&apos;s key can ask for Decisions, never approve them.</p>
      )}
    </div>
  );
}

// Asha's phone. While she must answer, it is the real consent screen on the run's Consent
// link (the token is in the #fragment, ADR-0008); afterwards, her answer. On one-time UPI
// it is her UPI app asking her to approve the Payment (ADR-0034).
function Phone({
  card,
  busy,
  realUpi,
  onUpi,
}: {
  card: Card | null;
  busy: boolean;
  realUpi: boolean;
  onUpi: (address: string) => void;
}) {
  const asking = card?.waiting && card.link;
  return (
    <div className="mx-auto flex aspect-[9/16] w-full max-w-[300px] flex-col overflow-hidden rounded-[2rem] border-4 border-neutral-800 p-2 dark:border-neutral-300">
      <div className="mx-auto mb-2 h-1.5 w-16 shrink-0 rounded-full bg-neutral-300 dark:bg-neutral-700" />
      {card?.registration ? (
        card.waiting ? (
          <CheckoutPrompt key={card.registration.registration_id} registration={card.registration} />
        ) : (
          <div className="m-auto flex flex-col gap-2 p-2 text-center text-sm">
            <p className="font-semibold">Card added</p>
            <p className="text-xs break-all text-neutral-500">{card.registration.token_ref}</p>
          </div>
        )
      ) : card?.upi && card.waiting ? (
        <UpiPrompt busy={busy} real={realUpi} onAnswer={onUpi} />
      ) : card?.upi && card.call ? (
        <UpiAnswer payment={card.call.response} real={realUpi} />
      ) : asking ? (
        <iframe
          key={card.link}
          src={card.link!}
          title={card.actor === "reviewer" ? "The dispute viewer" : "Asha's consent screen"}
          className="min-h-0 w-full flex-1 rounded-xl border-0 bg-white"
        />
      ) : card?.consent ? (
        <div className="m-auto flex flex-col gap-2 p-2 text-center text-sm">
          <Answer consent={card.consent} />
        </div>
      ) : (
        <p className="m-auto text-center text-sm text-neutral-500">Nothing on the phone yet.</p>
      )}
    </div>
  );
}

// Asha adds her card in Razorpay's own test Checkout (#301). The run polls until Razorpay
// says it is registered, so closing Checkout and opening it again is safe.
function CheckoutPrompt({ registration }: { registration: NonNullable<Card["registration"]> }) {
  const [state, setState] = useState<"idle" | "paid" | "blocked">("idle");
  return (
    <div className="m-auto flex w-full flex-col gap-3 p-2 text-sm">
      <p className="text-center font-semibold">Add a card for ShopBot?</p>
      <p>
        Razorpay charges {money(registration.amount)} in test mode to register it. Use the test card
        4718 6091 0820 4366, any future date and any CVV. Never a real card.
      </p>
      <button
        type="button"
        disabled={state === "paid"}
        onClick={() =>
          void openCheckout(registration, () => setState("paid")).then((opened) => {
            if (!opened) setState("blocked");
          })
        }
        className="rounded-md bg-violet-700 px-3 py-1.5 text-white disabled:opacity-40"
      >
        {state === "paid" ? "Waiting for Razorpay…" : "Open Razorpay Checkout"}
      </button>
      {state === "blocked" && <p role="alert">Razorpay Checkout didn&apos;t load. Try again.</p>}
      <p className="text-xs break-all text-neutral-500">{registration.registration_id}</p>
    </div>
  );
}

const REAL_BOX = "rounded-md border border-violet-300 bg-violet-50 p-2 text-sm dark:border-violet-800 dark:bg-violet-950";

const money = (m: { minor: number; currency: string }) => `${m.currency} ${(m.minor / 100).toFixed(2)}`;

const istTime = (iso: string) =>
  `${new Date(iso).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" })} IST`;

function RegistrationCharge({ registration }: { registration: NonNullable<Card["registration"]> }) {
  return (
    <div className={REAL_BOX}>
      <p className="font-semibold">
        Real Razorpay charge: {money(registration.amount)}, not one of our Payments
      </p>
      <p>
        Razorpay takes it to register the card. The Guard made no Decision or Payment for it, and
        records none.
      </p>
      <p className="font-mono text-xs break-all">
        {registration.charge_id} · {registration.registration_id} · {registration.token_ref}
      </p>
    </div>
  );
}

function RealPayment({ payment }: { payment: Json }) {
  return (
    <div className={REAL_BOX}>
      <p className="font-semibold">Booked on Razorpay (test mode), not debited yet</p>
      {typeof payment.debit_after === "string" && (
        <p>Razorpay allows the debit only from {istTime(payment.debit_after)}.</p>
      )}
    </div>
  );
}

// Real UPI mode (#304): the Razorpay id each real step made, and how it stands.
function RealUpi({ response }: { response: Json }) {
  const refund = typeof response.refund_id === "string";
  const id = refund ? response.rail_refund_id : response.rail_payment_id;
  if (typeof id !== "string") return null;
  return (
    <div className={REAL_BOX}>
      <p className="font-semibold">
        Real Razorpay {refund ? "refund" : "payment"}: <span className="font-mono text-xs break-all">{id}</span>
      </p>
      <p>
        Status {String(response.status)}
        {typeof response.failure_code === "string" && ` (${response.failure_code})`}.
        {response.status === "scheduled" && " Razorpay tells the Guard how it ends."}
        {response.status === "pending" && " Razorpay tells the Guard when it is done, or the Guard asks it, usually within about a minute."}
      </p>
    </div>
  );
}

function RailOrder({ order }: { order: Json }) {
  return (
    <div className={REAL_BOX}>
      <p className="font-semibold">
        Real Razorpay order: <span className="font-mono text-xs break-all">{String(order.rail_order_id)}</span>
      </p>
      <p>
        Status {String(order.status)}
        {order.notice_status ? `, Pre-debit notice ${String(order.notice_status)}` : ""}.
        {typeof order.debit_after === "string" && ` Debit allowed from ${istTime(order.debit_after)}.`}
      </p>
    </div>
  );
}

// Asha's UPI app asks her to approve the Agent's Payment. The address she types goes to
// the rail through the Demo runner; only its masked form is kept.
// In real UPI mode that is Razorpay, which is sent only its own test addresses (#304).
function UpiPrompt({
  busy,
  real,
  onAnswer,
}: {
  busy: boolean;
  real: boolean;
  onAnswer: (address: string) => void;
}) {
  const declines = real ? REAL_UPI_DECLINES : UPI_DECLINES;
  const [address, setAddress] = useState(real ? REAL_UPI_APPROVES : UPI_APPROVES);
  const valid = real
    ? address === REAL_UPI_APPROVES || address === REAL_UPI_DECLINES
    : /^[A-Za-z0-9._-]{2,64}@[A-Za-z][A-Za-z0-9]{1,63}$/.test(address);
  return (
    <form
      className="m-auto flex w-full flex-col gap-3 p-2 text-sm"
      onSubmit={(e) => {
        e.preventDefault();
        if (valid) onAnswer(address);
      }}
    >
      <p className="text-center font-semibold">Approve this UPI payment?</p>
      <label className="flex flex-col gap-1">
        <span className="text-neutral-600 dark:text-neutral-400">Your UPI address</span>
        <input
          value={address}
          onChange={(e) => setAddress(e.target.value.trim())}
          autoComplete="off"
          spellCheck={false}
          className="rounded-md border border-neutral-300 bg-transparent px-2 py-1.5 dark:border-neutral-700"
        />
      </label>
      <button
        type="submit"
        disabled={busy || !valid}
        className="rounded-md bg-emerald-700 px-3 py-1.5 text-white disabled:opacity-40"
      >
        Approve
      </button>
      <button
        type="button"
        disabled={busy}
        onClick={() => onAnswer(declines)}
        className="rounded-md border border-neutral-300 px-3 py-1.5 disabled:opacity-40 dark:border-neutral-700"
      >
        Decline
      </button>
      <p className="text-xs text-neutral-500">
        {real
          ? `Razorpay test mode: ${REAL_UPI_APPROVES} approves, and Decline sends ${REAL_UPI_DECLINES}. It takes no other address, so never type your own.`
          : `Simulated rail: any address approves, and Decline sends ${UPI_DECLINES}, which the rail declines.`}
      </p>
    </form>
  );
}

// On Razorpay the collect only asks: whether it was approved comes later.
function UpiAnswer({ payment, real }: { payment: Json; real: boolean }) {
  const failed = payment.status === "failed";
  return (
    <div className="m-auto flex flex-col gap-2 p-2 text-center text-sm">
      <p className="font-semibold">{failed ? "Declined" : real ? "Sent to Razorpay" : "Approved"}</p>
      {typeof payment.upi_address === "string" && <p>From {payment.upi_address}</p>}
      {typeof payment.rail_payment_id === "string" && (
        <p className="break-all text-xs text-neutral-500">{payment.rail_payment_id}</p>
      )}
    </div>
  );
}

const REPLAY_TEXT: Record<Verification["replay"]["status"], string> = {
  identical: "Identical: the Decision replays byte for byte.",
  different: "Different: the Decision does not replay identically.",
  nothing_to_replay: "This record has no engine run to replay.",
  pack_problem: "The recorded Policy pack couldn't be used for Replay.",
};

function VerifyPanel({ runId }: { runId: string | null }) {
  const [busy, setBusy] = useState(false);
  const [answer, setAnswer] = useState<Verification | null>(null);
  const [failure, setFailure] = useState<Failure | null>(null);

  async function check() {
    if (runId === null) return;
    setBusy(true);
    setFailure(null);
    const result = await verifyRun(runId);
    setBusy(false);
    if (result.ok) setAnswer(result.data);
    else setFailure(result.failure);
  }

  const good = answer?.replay.identical && answer.chain.clean && (answer.pack?.clean ?? true);
  return (
    <div className="mt-3 flex flex-col gap-2">
      <button
        type="button"
        disabled={busy || runId === null}
        onClick={() => void check()}
        className="self-start rounded-md border border-neutral-300 px-3 py-1.5 text-sm disabled:opacity-40 dark:border-neutral-700"
      >
        {busy ? "Checking…" : "Verify / Replay"}
      </button>
      {failure && (
        <p role="alert" className="rounded-md border border-amber-300 bg-amber-50 p-2 text-sm dark:border-amber-800 dark:bg-amber-950">
          {failureText(failure)}
        </p>
      )}
      {answer && (
        <div
          aria-live="polite"
          className={`flex flex-col gap-1 rounded-md border p-3 text-sm ${
            good
              ? "border-emerald-300 bg-emerald-50 dark:border-emerald-800 dark:bg-emerald-950"
              : "border-red-300 bg-red-50 dark:border-red-800 dark:bg-red-950"
          }`}
        >
          <p>
            <span className="font-semibold">Replay: </span>
            {REPLAY_TEXT[answer.replay.status]}
          </p>
          {answer.replay.detail && <p className="text-xs break-words">{answer.replay.detail}</p>}
          {answer.replay.difference && (
            <pre className="max-h-40 overflow-auto font-mono text-xs">{answer.replay.difference}</pre>
          )}
          <p>
            <span className="font-semibold">Audit chain: </span>
            {answer.chain.clean
              ? `Clean: ${answer.chain.record_count} records chain correctly.`
              : `Broken: first fails at record ${answer.chain.first_broken_seq}.`}
          </p>
          {answer.pack && (
            <p>
              <span className="font-semibold">Evidence packs: </span>
              {packCheckText(answer.pack)}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

function Inspector({ decision, runId }: { decision: Card["decision"]; runId: string | null }) {
  if (!decision) return <p className="text-sm text-neutral-500">No Decision yet.</p>;
  const rows: [string, ReactNode][] = [
    ["Outcome", <code key="o" className="font-mono">{decision.outcome}</code>],
    [
      "Reason codes",
      decision.reason_codes.length === 0 ? "none" : (
        <span key="r" className="flex flex-col gap-1">
          {decision.reason_codes.map((code) => (
            <span key={code}>
              <code className="font-mono">{code}</code>
              <span className="block text-xs text-neutral-600 dark:text-neutral-400">{reasonText(code)}</span>
            </span>
          ))}
        </span>
      ),
    ],
    ["Policy pack", <code key="p" className="font-mono">{decision.policy_pack}</code>],
    ["Pack hash", <code key="h" className="font-mono break-all">{decision.pack_hash}</code>],
    ["Decision", <code key="d" className="font-mono break-all">{decision.decision_id}</code>],
    ["Audit record", <code key="a" className="font-mono break-all">{decision.audit_record_id}</code>],
  ];
  return (
    <div>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-2 rounded-md border border-neutral-300 p-3 text-sm dark:border-neutral-700">
        {rows.map(([name, value]) => (
          <div key={name} className="contents">
            <dt className="text-neutral-500">{name}</dt>
            <dd className="min-w-0">{value}</dd>
          </div>
        ))}
      </dl>
      <details className="mt-3 rounded-md border border-neutral-300 p-3 text-sm dark:border-neutral-700">
        <summary className="cursor-pointer">Rule results ({decision.rule_results.length})</summary>
        {decision.rule_results.length === 0 ? (
          <p className="mt-2 text-neutral-500">The rules aren&apos;t available right now.</p>
        ) : (
          <ul className="mt-2 flex flex-col gap-1">
            {decision.rule_results.map((rule) => (
              <li key={rule.rule_id} className="flex flex-wrap justify-between gap-x-2">
                <code className="font-mono text-xs break-all">{rule.rule_id}</code>
                <span className="text-xs text-neutral-600 dark:text-neutral-400">
                  {rule.result}
                  {rule.reason_code ? ` · ${rule.reason_code}` : ""}
                </span>
              </li>
            ))}
          </ul>
        )}
      </details>
      <VerifyPanel runId={runId} />
    </div>
  );
}

function Ending({ scenario, card }: { scenario: Scenario; card: Card }) {
  const ok = card.mismatches.length === 0;
  return (
    <div
      className={`mt-3 rounded-md border p-3 text-sm ${
        ok
          ? "border-emerald-300 bg-emerald-50 dark:border-emerald-800 dark:bg-emerald-950"
          : "border-red-300 bg-red-50 dark:border-red-800 dark:bg-red-950"
      }`}
    >
      {ok ? (
        <p>The journey ended as expected.</p>
      ) : (
        <>
          <p className="font-semibold">This run didn&apos;t end as the script expects:</p>
          <ul className="list-disc pl-5">
            {card.mismatches.map((m) => (
              <li key={m}>{m}</li>
            ))}
          </ul>
        </>
      )}
      <p className="mt-2 md:hidden">
        <span className="font-semibold">What to notice: </span>
        {scenario.what_to_notice}
      </p>
    </div>
  );
}
