import "server-only";
import { readFileSync, existsSync } from "node:fs";
import path from "node:path";

/** Settings from the environment, falling back to the repository's .env (never sent to the browser). */
const REPO = path.resolve(process.cwd(), "../..");

function fromDotenv(): Record<string, string> {
  const file = path.join(REPO, ".env");
  if (!existsSync(file)) return {};
  const out: Record<string, string> = {};
  for (const raw of readFileSync(file, "utf8").split("\n")) {
    const line = raw.trim();
    if (!line || line.startsWith("#") || !line.includes("=")) continue;
    const i = line.indexOf("=");
    out[line.slice(0, i).trim()] = line.slice(i + 1).trim().replace(/^(['"])(.*)\1$/, "$2");
  }
  return out;
}

const dotenv = fromDotenv();

export function setting(name: string, fallback?: string): string {
  const value = process.env[name] ?? dotenv[name] ?? fallback;
  if (value === undefined) throw new Error(`${name} is not set; copy .env.example to .env`);
  return value;
}

export const repoRoot = REPO;
