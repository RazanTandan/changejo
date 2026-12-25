"use client";

// Telegram status and a test button. Telegram is configured only through
// environment variables on the backend; this page never sees the token.

import { useState } from "react";

import { ErrorState, Loading, Notice } from "@/components/ui";
import { apiPost, errorMessage } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import type { NotificationSettings } from "@/types/api";

export function NotificationSettingsCard() {
  const settings = useApi<NotificationSettings>("/settings/notifications");
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState<{ tone: "ok" | "error"; text: string }>();

  async function sendTest() {
    setSending(true);
    setResult(undefined);
    try {
      await apiPost("/settings/notifications/telegram/test");
      setResult({ tone: "ok", text: "Test message sent. Check your Telegram chat." });
    } catch (error) {
      setResult({ tone: "error", text: `Test message failed: ${errorMessage(error)}` });
    } finally {
      setSending(false);
    }
  }

  return (
    <section className="card stack" aria-labelledby="telegram-title">
      <h2 id="telegram-title">Telegram notifications</h2>
      <p className="muted small">
        Optional. When a monitored page changes, a short message is sent to your Telegram chat: the
        monitor name, its URL, when the change was detected, and how many lines changed. Page text
        is never sent.
      </p>
      {settings.loading ? (
        <Loading label="Loading notification settings…" />
      ) : !settings.data ? (
        <ErrorState
          message={`Could not load notification settings: ${settings.error ?? "no data"}`}
          onRetry={settings.reload}
        />
      ) : settings.data.telegram_configured ? (
        <>
          <Notice tone="ok">Telegram is configured.</Notice>
          {!settings.data.change_links_enabled && (
            <p className="muted small">
              Messages don’t include a link to the change. To add one, set{" "}
              <code>APP_PUBLIC_BASE_URL</code> (for example <code>http://127.0.0.1:3000</code>) and
              restart the backend.
            </p>
          )}
          <div className="actions">
            <button type="button" onClick={() => void sendTest()} disabled={sending}>
              {sending ? "Sending…" : "Send test message"}
            </button>
          </div>
          <div aria-live="polite">
            {result && <Notice tone={result.tone}>{result.text}</Notice>}
          </div>
        </>
      ) : (
        <Notice tone="info">
          <p>Telegram is not configured.</p>
          <p>
            To turn it on, set <code>APP_TELEGRAM_BOT_TOKEN</code> and{" "}
            <code>APP_TELEGRAM_CHAT_ID</code> in the <code>.env</code> file and restart the backend.
            The README explains how to create a bot and find your chat ID.
          </p>
        </Notice>
      )}
    </section>
  );
}
