/** Whether the session cookie is Secure. Fails closed: a production build always marks it Secure unless the local
 * demo stack opts out explicitly (CW_INSECURE_COOKIE=1, set only in compose.yaml), and an https request is Secure
 * whatever the flag says. Development servers (next dev, on localhost) follow the request. */
export function cookieSecure(opts: {
  nodeEnv: string | undefined;
  insecureFlag: string | undefined;
  forwardedProto: string | null;
  origin: string | null;
}): boolean {
  const https = (opts.forwardedProto ?? "").split(",")[0]?.trim() === "https" || opts.origin?.startsWith("https:") === true;
  if (https) return true;
  if (opts.nodeEnv === "production") return opts.insecureFlag !== "1";
  return false;
}
