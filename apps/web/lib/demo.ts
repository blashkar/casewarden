import "server-only";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { repoRoot, setting } from "./env";

export type DemoUser = { id: string; handle: string; name: string; groups: string[] };

/** Demo login picks one of the synthetic world's staff users. It exists only when CW_DEMO_LOGIN=1; a real
 * deployment would put the organisation's identity provider here instead. */
export function demoEnabled(env: Record<string, string | undefined> = process.env): boolean {
  const on = (env.CW_DEMO_LOGIN ?? setting("CW_DEMO_LOGIN", "0")) === "1";
  // A production build refuses demo login unless the local demo stack says so explicitly as well
  // (compose.yaml sets CW_LOCAL_DEMO=1; it publishes ports on the host's loopback only).
  if (env.NODE_ENV === "production") return on && env.CW_LOCAL_DEMO === "1";
  return on;
}

export function demoUsers(): DemoUser[] {
  if (!demoEnabled()) return [];
  const file = path.join(repoRoot, "corpus", "out", "world.json");
  if (!existsSync(file)) return [];
  const world = JSON.parse(readFileSync(file, "utf8")) as {
    users: { id: string; handle: string; display_name: string; kind: string; groups: string[] }[];
  };
  return world.users
    .filter((u) => u.kind === "staff")
    .map((u) => ({ id: u.id, handle: u.handle, name: u.display_name, groups: u.groups }));
}
