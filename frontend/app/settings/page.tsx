import type { Metadata } from "next";

import { NotificationSettingsCard } from "@/components/NotificationSettings";

export const metadata: Metadata = { title: "Settings · ChangeJo" };

export default function SettingsPage() {
  return (
    <main className="container narrow">
      <h1>Settings</h1>
      <NotificationSettingsCard />
    </main>
  );
}
