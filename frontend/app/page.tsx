import { BackendStatus } from "@/components/BackendStatus";

export default function Home() {
  return (
    <main className="container">
      <h1>Webpage Change Monitor</h1>
      <p className="muted">
        Project skeleton. Monitors, previews, and change history arrive in later milestones.
      </p>
      <BackendStatus />
    </main>
  );
}
