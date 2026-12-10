import type { Metadata } from "next";

import { AddMonitorForm } from "@/components/AddMonitorForm";

export const metadata: Metadata = { title: "Add monitor · Webpage Change Monitor" };

export default function NewMonitorPage() {
  return (
    <main className="container narrow">
      <h1>Add monitor</h1>
      <AddMonitorForm />
    </main>
  );
}
