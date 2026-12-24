import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { HeartbeatUrlReveal } from "./HeartbeatUrlReveal";

const SECRET_URL = "http://localhost:8000/api/v1/hb/cp_hb_secret_value";

function mockClipboard(writeText: (value: string) => Promise<void>) {
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
}

describe("HeartbeatUrlReveal", () => {
  it("shows the one-time warning and copies the URL", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn(async () => undefined);
    mockClipboard(writeText);

    render(<HeartbeatUrlReveal url={SECRET_URL} />);

    expect(screen.getByText(/Shown only once/i)).toBeInTheDocument();
    expect(screen.getByText(/CronPulse stores only a hash/i)).toBeInTheDocument();
    const input = screen.getByLabelText("Heartbeat URL");
    expect(input).toHaveValue(SECRET_URL);
    expect(input).toHaveAttribute("readonly");
    expect(
      screen.getByText(`curl -fsS -X POST "${SECRET_URL}/success"`),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Copy URL" }));

    expect(writeText).toHaveBeenCalledWith(SECRET_URL);
    expect(screen.getByRole("button", { name: "Copied!" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Heartbeat URL copied to the clipboard.");
  });

  it("explains manual copy when clipboard access fails", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn(async () => {
      throw new Error("Clipboard blocked");
    });
    mockClipboard(writeText);

    render(<HeartbeatUrlReveal url={SECRET_URL} />);
    await user.click(screen.getByRole("button", { name: "Copy URL" }));

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Clipboard access failed. Select the URL above and copy it manually.",
    );
  });

  it("hides the URL when dismissed", async () => {
    const user = userEvent.setup();
    const onDismiss = vi.fn();
    render(<HeartbeatUrlReveal url={SECRET_URL} onDismiss={onDismiss} />);

    await user.click(screen.getByRole("button", { name: /hide URL/i }));

    expect(onDismiss).toHaveBeenCalledTimes(1);
  });
});
