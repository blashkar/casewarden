import type { ReactNode } from "react";
import "./globals.css";

export const metadata = { title: "casewarden", description: "Permission-aware complaints assistant (synthetic data)" };

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header>
          <a href="/">casewarden</a>
          <span className="note">Synthetic data only</span>
        </header>
        <main>{children}</main>
      </body>
    </html>
  );
}
