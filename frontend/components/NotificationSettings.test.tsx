// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { NotificationSettingsCard } from "@/components/NotificationSettings";
import { fakeApi, json } from "@/test-utils/fakeApi";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("NotificationSettingsCard", () => {
  it("explains how to set up Telegram when it is not configured", async () => {
    fakeApi({
      "GET /settings/notifications": () =>
        json({ telegram_configured: false, change_links_enabled: false }),
    });
    render(<NotificationSettingsCard />);
    expect(await screen.findByText("Telegram is not configured.")).toBeTruthy();
    expect(screen.getByText("APP_TELEGRAM_BOT_TOKEN")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Send test message" })).toBeNull();
  });

  it("sends a test message and reports success", async () => {
    const api = fakeApi({
      "GET /settings/notifications": () =>
        json({ telegram_configured: true, change_links_enabled: true }),
      "POST /settings/notifications/telegram/test": () => json({ sent: true }),
    });
    render(<NotificationSettingsCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Send test message" }));
    expect(await screen.findByText(/Test message sent/)).toBeTruthy();
    expect(api.calls.filter((c) => c.method === "POST")).toHaveLength(1);
    expect(screen.queryByText(/APP_PUBLIC_BASE_URL/)).toBeNull();
  });

  it("shows Telegram's reason when the test fails, and the missing-link hint", async () => {
    fakeApi({
      "GET /settings/notifications": () =>
        json({ telegram_configured: true, change_links_enabled: false }),
      "POST /settings/notifications/telegram/test": () =>
        json(
          {
            detail: "Telegram rejected the message (HTTP 400): Bad Request: chat not found",
            code: "telegram_rejected",
          },
          502,
        ),
    });
    render(<NotificationSettingsCard />);
    expect(await screen.findByText("APP_PUBLIC_BASE_URL")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Send test message" }));
    expect(await screen.findByText(/chat not found/)).toBeTruthy();
  });
});
