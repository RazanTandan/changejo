import Link from "next/link";

export function AppHeader() {
  return (
    <header className="app-header">
      <div className="container header-inner">
        <Link href="/" className="brand">
          ChangeJo
        </Link>
        <nav aria-label="Main">
          <Link href="/">Monitors</Link>
          <Link href="/settings">Settings</Link>
          <Link href="/monitors/new" className="button-link button-primary">
            Add monitor
          </Link>
        </nav>
      </div>
    </header>
  );
}
