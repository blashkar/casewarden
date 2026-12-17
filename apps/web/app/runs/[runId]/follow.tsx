"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { pollSeconds } from "@/lib/poll";

/** While a step of the run is under way, re-render the page from the server after 1, 2, 4, then every 8 seconds.
 * The URL stays the same; the status line announces the change when the step ends. */
export function Follow() {
  const router = useRouter();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const timer = setTimeout(() => {
      router.refresh();
      setAttempt((n) => n + 1);
    }, pollSeconds(attempt) * 1000);
    return () => clearTimeout(timer);
  }, [attempt, router]);
  return null;
}
