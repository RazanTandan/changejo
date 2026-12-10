import type { Metadata } from "next";

import { AppHeader } from "@/components/AppHeader";
import "./globals.css";

export const metadata: Metadata = {
  title: "Webpage Change Monitor",
  description: "Self-hosted monitor for meaningful text changes on public webpages.",
  // A private, single-user tool: keep it out of search engines if ever exposed.
  robots: { index: false, follow: false },
  // No logo yet (founder decision); an empty icon stops browsers requesting /favicon.ico.
  icons: { icon: "data:," },
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en">
      <body>
        <a href="#main" className="skip-link">
          Skip to content
        </a>
        <AppHeader />
        <div id="main">{children}</div>
      </body>
    </html>
  );
}
