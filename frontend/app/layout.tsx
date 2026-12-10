import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Webpage Change Monitor",
  description: "Self-hosted monitor for meaningful text changes on public webpages.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
