import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("server-only", () => ({}));

describe("rendering untrusted document text", () => {
  it("escapes markup in quotes, sources and summaries", async () => {
    const { Quotes } = await import("../app/quotes");
    const hostile = '<script>alert(1)</script><img src=x onerror="alert(2)">';
    const html = renderToStaticMarkup(
      <Quotes
        answer={{ abstained: false, quotes: [hostile], sources: [{ document_id: "d", title: hostile }], summary: hostile, summary_verified: false }}
      />,
    );
    expect(html).not.toContain("<script>");
    expect(html).not.toContain("<img");
    expect(html).toContain("&lt;script&gt;");
  });
});

describe("demo login", () => {
  it("is off in production whatever the setting", async () => {
    const { demoEnabled } = await import("../lib/demo");
    expect(demoEnabled({ NODE_ENV: "production", CW_DEMO_LOGIN: "1" })).toBe(false);
    expect(demoEnabled({ NODE_ENV: "production", CW_DEMO_LOGIN: "0", CW_LOCAL_DEMO: "1" })).toBe(false);
    expect(demoEnabled({ NODE_ENV: "production", CW_DEMO_LOGIN: "1", CW_LOCAL_DEMO: "1" })).toBe(true);
    expect(demoEnabled({ NODE_ENV: "development", CW_DEMO_LOGIN: "1" })).toBe(true);
    expect(demoEnabled({ NODE_ENV: "development", CW_DEMO_LOGIN: "0" })).toBe(false);
  });
});

describe("rendering a complaint", () => {
  it("escapes markup the customer wrote", async () => {
    const { Complaint } = await import("../app/complaint");
    const hostile = '</blockquote><script>alert(1)</script><img src=x onerror="alert(2)">';
    const html = renderToStaticMarkup(
      <Complaint
        detail={{
          id: "c",
          opened_on: "2026-09-20",
          customer: hostile,
          complaint: { body: hostile, received_on: "2026-09-20", confirmed_type: null, confirmed_event_date: null,
                       confirmed_by: null, confirmed_at: null },
          documents: [],
          runs: [],
        }}
      />,
    );
    expect(html).not.toContain("<script>");
    expect(html).not.toContain("<img");
  });
});
