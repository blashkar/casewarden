"use client";

/** Shown when a page cannot load (for example, the agent service is down). No details leak to the browser. */
export default function ErrorPage({ reset }: { error: Error; reset: () => void }) {
  return (
    <section role="alert">
      <h1>Something went wrong</h1>
      <p>The casewarden service is not reachable right now, or this page could not be loaded. Nothing was changed.</p>
      <button onClick={() => reset()}>Try again</button>
    </section>
  );
}
