import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "TokenLedger — AI coding spend",
  description: "Reconciled, forecast-aware spend intelligence for GitHub Copilot, Cursor and Claude Code.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
