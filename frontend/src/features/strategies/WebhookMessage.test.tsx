import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { webhookMessage } from "@/features/strategies/webhook-message";
import { WebhookMessage } from "@/features/strategies/WebhookMessage";
import i18n from "@/shared/i18n";
import { jsonResponse, lock, resetExchangeScope, unlock } from "@/test/harness";

const ID = "11111111-1111-4111-8111-111111111111";
const OTHER_ID = "22222222-2222-4222-8222-222222222222";
const SECRET = "s3cr3t-Vh4lu3-Zq9";
/** A secret that needs percent-encoding, and that is easy to search for if it leaks. */
const AWKWARD = "p&q/r s";
const AWKWARD_ENCODED = "p%26q%2Fr%20s";
const URL_BASE = "/webhook/tradingview?secret=";
/** The last four characters of the strategy's secret, which the API serves; the rest cannot be read back. */
const LAST4 = "x4F2";
const MASKED_URL = `${URL_BASE}***${LAST4}`;
const MASK_HINT_EN =
  "Only the last four characters of the secret are kept, so you can tell which one an alert uses. The rest cannot be read back.";
const MASK_HINT_ES =
  "Solo se conservan los últimos cuatro caracteres del secreto, para que pueda reconocer cuál usa una alerta. El resto no puede volver a leerse.";
const ORIGIN_PATH = "/api/webhook-origin";
const REGENERATE_PATH = `/api/strategies/${ID}/webhook-secret`;
const HOST = "https://hook.example.com";
const HOST_UNSET =
  "No public host is configured for the webhook, so only the path is shown. Put your webhook's host in front of it.";
const HOST_ERROR = "The webhook's host could not be loaded, so only the path is shown.";
const COPY_FAILED = "Could not copy. Select the text and copy it by hand.";
const WARNING =
  "This URL contains the strategy's secret. It is shown only once: copy it now. It will not be shown again, and if you lose it you will have to regenerate the secret.";
const CONSOLE_METHODS = ["log", "info", "warn", "error", "debug"] as const;

/** What the API answers to a PATCH of the strategy: the row, before the body is merged into it. */
const WEBHOOK_STRATEGY = {
  id: ID,
  name: "ETH Breakout",
  exchange: "bybit",
  venue: "usdt-m",
  settlement_currency: "USDT",
  fill_mode: "SKIP",
  subscription: null,
  enabled: false,
  archived_at: null,
  allowed_pairs: ["ETHUSDT"],
  uptime: { seconds: 0, first_enabled_at: null, baseline: false },
  visibility: "PRIVATE",
  share_token: null,
  secret_last4: "x4F2",
  description: null,
  subscribers: 0,
  live_subscribers: 0,
  created_at: null,
  capital: null,
  stop_loss_pct: "10.00",
  tv_alert_expires_on: null,
};

type Answer = () => Promise<Response>;
const originAnswers =
  (origin: unknown): Answer =>
  () =>
    Promise.resolve(jsonResponse({ origin }));
const regenerates =
  (secret: unknown): Answer =>
  () =>
    Promise.resolve(jsonResponse({ webhook_secret: secret }));

interface Call {
  url: string;
  init: RequestInit | undefined;
}

interface Options {
  origin?: Answer;
  regenerate?: Answer;
  archived?: boolean;
  secretLast4?: string;
  /** The author's TradingView alert date, or none; left out, the viewer is not the author and sees no expiry section. */
  alertExpiresOn?: string | null;
  /** What PATCH /strategies/{id} answers: a status, or the row with the body merged (the default). */
  patchStatus?: number;
}

/** The block, with the webhook's host answered by `origin` and the regenerate route by `regenerate`. */
function setup(options: Options = {}) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, init });
      if (url.endsWith(ORIGIN_PATH)) return (options.origin ?? originAnswers(HOST))();
      if (url.endsWith("/webhook-secret")) return (options.regenerate ?? regenerates(SECRET))();
      if (init?.method === "PATCH" && url.endsWith(`/api/strategies/${ID}`)) {
        if (options.patchStatus !== undefined) return Promise.resolve(jsonResponse({ detail: "no" }, options.patchStatus));
        return Promise.resolve(jsonResponse({ ...WEBHOOK_STRATEGY, ...JSON.parse(String(init.body)) }));
      }
      return Promise.reject(new Error(`unexpected fetch: ${url}`));
    }),
  );
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = (strategyId: string) => (
    <QueryClientProvider client={queryClient}>
      <WebhookMessage
        strategyId={strategyId}
        secretLast4={options.secretLast4 ?? LAST4}
        archived={options.archived ?? false}
        alertExpiresOn={options.alertExpiresOn}
      />
    </QueryClientProvider>
  );
  const view = render(tree(ID));
  const regenerateCalls = () => calls.filter((call) => call.url.endsWith("/webhook-secret"));
  return { calls, queryClient, regenerateCalls, tree, ...view };
}

const urlText = () => screen.getByLabelText("Webhook URL").textContent;
const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });

/** `navigator.clipboard`, which jsdom lacks: a spy that resolves, a spy that rejects, or none at all. */
function setClipboard(clipboard: unknown): void {
  Object.defineProperty(navigator, "clipboard", { value: clipboard, configurable: true });
}
function stubClipboard(): ReturnType<typeof vi.fn> {
  const writeText = vi.fn().mockResolvedValue(undefined);
  setClipboard({ writeText });
  return writeText;
}

// A Copy button is found by its place and not by its name: its name becomes "Copied" once it is used.
const copyMessage = () =>
  within(
    screen.getByRole("group", { name: i18n.t("strategies.webhook.messageLabel") }).parentElement as HTMLElement,
  ).getByRole("button");
/** The Copy button of the issued URL: the last button in the URL's row. */
const copyIssued = () => {
  const row = (document.querySelector("code") as HTMLElement).parentElement as HTMLElement;
  const buttons = within(row).getAllByRole("button");
  return buttons[buttons.length - 1] as HTMLElement;
};
// The icon button sits in its tooltip wrapper; the status region follows the wrapper.
const statusBeside = (button: HTMLElement) => within(button.parentElement?.parentElement as HTMLElement).getByRole("status");
const press = (button: HTMLElement) =>
  act(async () => {
    fireEvent.click(button);
  });
const messageText = () => screen.getByRole("group", { name: "Alert message" }).textContent;
const regenerateButton = () => screen.getByRole("button", { name: "Regenerate secret" });
const confirmDialog = () => screen.getByRole("dialog", { name: "Regenerate the secret?" });
const confirmButton = () => within(confirmDialog()).getByRole("button", { name: "Regenerate" });

/** Opens the confirmation and confirms it: the new URL is then on screen. */
async function regenerateNow() {
  fireEvent.click(regenerateButton());
  fireEvent.click(confirmButton());
  await screen.findByText(WARNING);
}

const consoleSpies = CONSOLE_METHODS.map((method) => vi.spyOn(console, method).mockImplementation(() => undefined));

/** Every place a leak could be read from, other than the clipboard. */
const leaksOf = (queryClient: QueryClient, secrets: readonly string[]): string[] => {
  const places = [
    document.body.innerHTML,
    JSON.stringify(
      queryClient
        .getQueryCache()
        .findAll()
        .map((query) => [query.queryKey, query.state.data]),
    ),
    JSON.stringify(
      queryClient
        .getMutationCache()
        .getAll()
        .map((mutation) => [mutation.state.data, mutation.state.variables]),
    ),
    JSON.stringify({ ...window.localStorage }),
    JSON.stringify({ ...window.sessionStorage }),
    ...consoleSpies.map((spy) => JSON.stringify(spy.mock.calls)),
  ];
  return places.filter((place) => secrets.some((secret) => place.includes(secret)));
};

beforeEach(() => {
  unlock();
  resetExchangeScope();
  for (const spy of consoleSpies) spy.mockClear();
});
afterEach(async () => {
  vi.unstubAllGlobals();
  lock();
  window.sessionStorage.clear();
  Reflect.deleteProperty(navigator, "clipboard");
  await i18n.changeLanguage("en");
});

describe("WebhookMessage", () => {
  it("shows the URL with the secret masked by its last four, and offers no way to read the secret", async () => {
    const { calls, regenerateCalls } = setup();

    await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));
    await settle();

    expect(screen.queryByRole("button", { name: "Show secret" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy URL" })).toBeNull();
    expect(regenerateCalls()).toHaveLength(0);
    expect(calls.every((call) => call.url.endsWith(ORIGIN_PATH))).toBe(true);
  });

  it("masks with the last four it is given, and no placeholder is drawn", async () => {
    setup({ secretLast4: "Qm7_" });

    await waitFor(() => expect(urlText()).toBe(`${HOST}${URL_BASE}***Qm7_`));

    expect(document.body.textContent).not.toContain("<your secret>");
  });

  it("draws the last four apart, as the credentials' key hint draws its own", async () => {
    setup();
    await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));

    const four = within(screen.getByLabelText("Webhook URL")).getByText(LAST4);

    expect(four).toHaveClass("tracking-wider", "text-ink");
  });

  it("says what the four characters are for behind an (i) beside the URL's label, closed until asked (L.10)", async () => {
    setup();
    await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));
    expect(screen.queryByText(MASK_HINT_EN)).toBeNull();

    const button = screen.getByRole("button", { name: "About the last four characters" });
    expect(button.parentElement?.parentElement).toContainElement(screen.getByText("Webhook URL"));
    fireEvent.click(button);
    expect(screen.getByText(MASK_HINT_EN)).toBeInTheDocument();
  });

  it("says one URL and one message serve every pair behind an (i) beside the heading (L.10)", async () => {
    setup();
    const hint = i18n.t("strategies.webhook.hint");
    expect(screen.queryByText(hint)).toBeNull();

    const heading = screen.getByRole("heading", { name: i18n.t("strategies.webhook.title") });
    const button = screen.getByRole("button", { name: "About these alerts" });
    expect(button.parentElement?.parentElement).toContainElement(heading);
    fireEvent.click(button);
    expect(screen.getByText(hint)).toBeInTheDocument();
  });

  it("leaves the alert message free of the secret and of its mask", async () => {
    setup();

    expect(messageText()).toBe(webhookMessage(ID));
    expect(messageText()).not.toContain(LAST4);
  });

  it("renders the copy-ready alert message for the strategy", () => {
    setup();

    expect(messageText()).toBe(webhookMessage(ID));
    expect(JSON.parse(messageText() ?? "")).toMatchObject({ signal_type: ID, symbol: "{{ticker}}" });
  });

  it("draws an aria-hidden Copy icon alone, its name unchanged, and says Copy message in a tooltip (L.8)", () => {
    setup();

    const button = copyMessage();
    const svg = button.querySelector("svg");
    expect(svg).toHaveClass("lucide-copy", "size-4");
    expect(svg).toHaveAttribute("aria-hidden", "true");
    expect(button).toHaveTextContent("");
    fireEvent.mouseEnter(button.parentElement as HTMLElement);
    expect(screen.getByRole("tooltip")).toHaveTextContent("Copy message");
    expect(button).toHaveAccessibleName("Copy message");
  });

  it("copies the message shown, and the button reads Copied", async () => {
    const writeText = stubClipboard();
    setup();

    await press(copyMessage());

    expect(writeText).toHaveBeenCalledTimes(1);
    expect(writeText).toHaveBeenCalledWith(webhookMessage(ID));
    expect(copyMessage()).toHaveAccessibleName("Copied");
    expect(statusBeside(copyMessage())).toHaveTextContent("Copied");
  });

  it.each([
    ["no clipboard", () => setClipboard(undefined)],
    ["a rejected write", () => setClipboard({ writeText: vi.fn().mockRejectedValue(new DOMException("denied")) })],
  ])("says it could not copy, in the loss colour, with %s", async (_name, arrange) => {
    arrange();
    setup();

    await press(copyMessage());

    expect(statusBeside(copyMessage())).toHaveTextContent(COPY_FAILED);
    expect(statusBeside(copyMessage())).toHaveClass("text-loss");
    expect(copyMessage()).toHaveAccessibleName("Copy message");
  });

  describe("the host of the URL", () => {
    it("puts a configured host in front of the path", async () => {
      setup();

      await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));

      expect(screen.queryByText(HOST_UNSET)).toBeNull();
      expect(screen.queryByText(HOST_ERROR)).toBeNull();
    });

    it("shows the path alone while the host loads", async () => {
      setup({ origin: () => new Promise<Response>(() => undefined) });
      await settle();

      expect(urlText()).toBe(MASKED_URL);
      expect(screen.queryByText(HOST_UNSET)).toBeNull();
      expect(screen.queryByText(HOST_ERROR)).toBeNull();
    });

    it("shows the path alone and says no public host is configured when the origin is null", async () => {
      setup({ origin: originAnswers(null) });

      await waitFor(() => expect(screen.queryByText(HOST_UNSET)).toBeInTheDocument());

      expect(urlText()).toBe(MASKED_URL);
    });

    it.each([
      ["a 500", () => Promise.resolve(jsonResponse({ detail: "boom" }, 500))],
      ["a network failure", () => Promise.reject(new TypeError("offline"))],
      ["an origin with a path", originAnswers(`${HOST}/hook`)],
    ] as Array<[string, Answer]>)("shows the path alone and says the host could not be loaded after %s", async (_name, origin) => {
      setup({ origin });

      await waitFor(() => expect(screen.queryByText(HOST_ERROR)).toBeInTheDocument());

      expect(urlText()).toBe(MASKED_URL);
    });

    it("draws the URL as text, never inside an anchor, and requests nothing at the origin", async () => {
      const { calls } = setup();
      await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));

      const code = screen.getByLabelText("Webhook URL");
      fireEvent.click(code);
      await settle();

      expect(code.tagName).toBe("CODE");
      expect(code.closest("a")).toBeNull();
      expect(document.querySelector("a, form, [href], [action]")).toBeNull();
      expect(calls.filter((call) => call.url.includes("hook.example.com"))).toEqual([]);
    });
  });

  describe("regenerating the secret", () => {
    it("asks first, says the old secret stops working, and sends nothing until it is confirmed", async () => {
      const { regenerateCalls } = setup();
      await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));

      fireEvent.click(regenerateButton());

      const dialog = confirmDialog();
      expect(dialog).toHaveTextContent(
        "The current secret stops working as soon as you confirm. Every alert that still uses it will be refused until you update its URL.",
      );
      expect(regenerateCalls()).toHaveLength(0);

      fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
      await settle();

      expect(screen.queryByRole("dialog")).toBeNull();
      expect(regenerateCalls()).toHaveLength(0);
      expect(urlText()).toBe(`${HOST}${MASKED_URL}`);
    });

    it("confirming posts to the strategy's route, then shows the new URL with its secret and the warning", async () => {
      const { regenerateCalls } = setup({ regenerate: regenerates(AWKWARD) });
      await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));

      await regenerateNow();

      expect(regenerateCalls()).toHaveLength(1);
      const call = regenerateCalls()[0];
      expect(call?.url.endsWith(REGENERATE_PATH)).toBe(true);
      expect(call?.init?.method).toBe("POST");
      expect(call?.url).not.toContain(AWKWARD_ENCODED);
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(urlText()).toBe(`${HOST}${URL_BASE}${AWKWARD_ENCODED}`);
      expect(screen.queryByText(`${HOST}${MASKED_URL}`)).toBeNull();
      expect(screen.getByText(WARNING)).toBeInTheDocument();
    });

    it("copies the new URL with its secret from the shared Copy button", async () => {
      const writeText = stubClipboard();
      setup({ regenerate: regenerates(AWKWARD) });
      await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));
      await regenerateNow();

      await press(copyIssued());

      expect(writeText).toHaveBeenCalledTimes(1);
      expect(writeText).toHaveBeenCalledWith(`${HOST}${URL_BASE}${AWKWARD_ENCODED}`);
      expect(copyIssued()).toHaveAccessibleName("Copied");
    });

    it("puts the placeholder back and leaves no secret anywhere when it is dismissed", async () => {
      const { queryClient } = setup();
      await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));
      await regenerateNow();
      expect(urlText()).toBe(`${HOST}${URL_BASE}${SECRET}`);

      fireEvent.click(screen.getByRole("button", { name: "Done" }));

      await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));
      expect(screen.queryByText(WARNING)).toBeNull();
      await waitFor(() => expect(leaksOf(queryClient, [SECRET])).toEqual([]));
    });

    it("leaves no secret in the cache, storage or console when the view is left", async () => {
      const writeText = stubClipboard();
      const { queryClient, unmount } = setup();
      await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));
      await regenerateNow();
      await press(copyIssued());
      expect(JSON.stringify(writeText.mock.calls)).toContain(SECRET);
      // While it is on screen it is in the page and in the one mutation result, and nowhere else.
      expect(JSON.stringify({ ...window.localStorage, ...window.sessionStorage })).not.toContain(SECRET);
      expect(JSON.stringify(queryClient.getQueryCache().findAll().map((query) => query.queryKey))).not.toContain(SECRET);

      unmount();

      await waitFor(() => expect(queryClient.getMutationCache().getAll()).toHaveLength(0));
      expect(leaksOf(queryClient, [SECRET])).toEqual([]);
    });

    it("starts from the placeholder for another strategy", async () => {
      const { queryClient, tree, rerender } = setup();
      await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));
      await regenerateNow();

      rerender(tree(OTHER_ID));

      await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));
      expect(screen.queryByText(WARNING)).toBeNull();
      await waitFor(() => expect(leaksOf(queryClient, [SECRET])).toEqual([]));
    });

    it("disables the confirm button while the request is in flight, and sends no second one", async () => {
      let answer: (response: Response) => void = () => undefined;
      const { regenerateCalls } = setup({ regenerate: () => new Promise<Response>((resolve) => (answer = resolve)) });
      await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));
      fireEvent.click(regenerateButton());

      fireEvent.click(confirmButton().closest("button") as HTMLElement);
      await settle();

      const pending = within(confirmDialog()).getByRole("button", { name: "Regenerating…" });
      expect(pending).toBeDisabled();
      fireEvent.click(pending);
      await settle();
      expect(regenerateCalls()).toHaveLength(1);

      await act(async () => {
        answer(jsonResponse({ webhook_secret: SECRET }));
        await new Promise((resolve) => setTimeout(resolve, 30));
      });

      expect(urlText()).toBe(`${HOST}${URL_BASE}${SECRET}`);
    });

    it.each([
      [
        "an archived strategy (409)",
        () => Promise.resolve(jsonResponse({ detail: { error: "STRATEGY_ARCHIVED", message: "archived" } }, 409)),
        "This strategy is archived and can no longer be changed.",
      ],
      [
        "a strategy that is gone (404)",
        () => Promise.resolve(jsonResponse({ detail: "Not Found" }, 404)),
        "This strategy no longer exists.",
      ],
      [
        "a server error",
        () => Promise.resolve(jsonResponse({ detail: "boom" }, 500)),
        "The secret was not regenerated. Try again.",
      ],
      ["a body without a secret", regenerates(undefined), "The secret was not regenerated. Try again."],
    ] as Array<[string, Answer, string]>)("keeps the confirmation open and says why after %s", async (_name, regenerate, text) => {
      setup({ regenerate });
      await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));
      fireEvent.click(regenerateButton());

      fireEvent.click(confirmButton());

      expect(await within(confirmDialog()).findByRole("alert")).toHaveTextContent(text);
      expect(urlText()).toBe(`${HOST}${MASKED_URL}`);
      expect(screen.queryByText(WARNING)).toBeNull();
    });

    it("cannot be asked of an archived strategy", async () => {
      const { regenerateCalls } = setup({ archived: true });
      await waitFor(() => expect(urlText()).toBe(`${HOST}${MASKED_URL}`));

      expect(regenerateButton()).toBeDisabled();
      fireEvent.click(regenerateButton());
      await settle();

      expect(screen.queryByRole("dialog")).toBeNull();
      expect(regenerateCalls()).toHaveLength(0);
    });
  });

  describe.each([
    {
      language: "en",
      urlLabel: "Webhook URL",
      regenerate: "Regenerate secret",
      title: "Regenerate the secret?",
      confirm: "Regenerate",
      warning: WARNING,
      done: "Done",
      copyUrl: "Copy URL",
      masked: MASKED_URL,
      maskHint: MASK_HINT_EN,
      maskInfo: "About the last four characters",
    },
    {
      language: "es",
      urlLabel: "URL del webhook",
      regenerate: "Regenerar el secreto",
      title: "¿Regenerar el secreto?",
      confirm: "Regenerar",
      warning:
        "Esta URL contiene el secreto de la estrategia. Se muestra una sola vez: cópiela ahora. No se volverá a mostrar y, si la pierde, deberá regenerar el secreto.",
      done: "Listo",
      copyUrl: "Copiar URL",
      masked: MASKED_URL,
      maskHint: MASK_HINT_ES,
      maskInfo: "Sobre los últimos cuatro caracteres",
    },
  ])("the texts in $language", (T) => {
    beforeEach(async () => {
      await act(() => i18n.changeLanguage(T.language));
    });

    it("renders the mask and what it is for, the regenerate flow, the warning and the shared buttons", async () => {
      setup();
      await waitFor(() => expect(screen.getByLabelText(T.urlLabel).textContent).toBe(`${HOST}${T.masked}`));
      fireEvent.click(screen.getByRole("button", { name: T.maskInfo }));
      expect(screen.getByText(T.maskHint)).toBeInTheDocument();

      fireEvent.click(screen.getByRole("button", { name: T.regenerate }));
      const dialog = screen.getByRole("dialog", { name: T.title });
      fireEvent.click(within(dialog).getByRole("button", { name: T.confirm }));

      expect(await screen.findByText(T.warning)).toBeInTheDocument();
      expect(copyIssued()).toHaveAccessibleName(T.copyUrl);
      expect(screen.getByRole("button", { name: T.done })).toBeInTheDocument();
      cleanup();
    });
  });
});

describe("the panel's icon buttons (MT.1, ex19, L18)", () => {
  it("draws the panel as a card, as ex19 does: the panel colour, a rule border and the card's padding", async () => {
    setup();
    await settle();

    const panel = screen.getByRole("region", { name: "Connect a TradingView alert" });
    expect(panel).toHaveClass("rounded-[10px]", "border", "border-rule", "bg-panel", "px-[22px]", "py-[18px]");
  });

  it("regenerates from an icon button to the right of the URL, named in its tooltip and its label", async () => {
    setup();
    await settle();

    const button = regenerateButton();
    expect(button).toHaveTextContent("");
    expect(button.querySelector("svg")).toHaveClass("lucide-refresh-cw", "size-4");
    expect(button.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    expect(button).toHaveAccessibleName("Regenerate secret");
    fireEvent.mouseEnter(button.parentElement as HTMLElement);
    expect(screen.getByRole("tooltip")).toHaveTextContent("Regenerate secret");
    const code = screen.getByLabelText("Webhook URL");
    expect(code.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(button.closest("div")).toContainElement(code);
  });

  it("copies from an icon button to the right of the message, in the same row", async () => {
    setup();
    await settle();

    const message = screen.getByRole("group", { name: "Alert message" });
    const button = copyMessage();
    expect(message.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(message.parentElement).toContainElement(button);
    // The row holds the field and its button only: the label is above it, as the URL's is.
    expect(message.parentElement).not.toContainElement(screen.getByText("Alert message"));
    expect(button).toHaveAccessibleName("Copy message");
  });

  it.each([
    ["Regenerate secret", () => regenerateButton()],
    ["Copy message", () => copyMessage()],
  ])("opens the %s tip leftwards from the button's right edge: the button sits at the panel's edge", async (name, button) => {
    setup();
    await settle();

    // Opened rightwards, the tip spilled past main and gave the page a sideways scroll (seen in production).
    fireEvent.mouseEnter(button().parentElement as HTMLElement);
    const tip = screen.getByRole("tooltip");
    expect(tip).toHaveTextContent(name);
    expect(tip).toHaveClass("bottom-full", "right-0");
    expect(tip).not.toHaveClass("left-0");
  });

  it("gives the URL and the message the same width: a field that grows beside a button of the same size", async () => {
    setup();
    await settle();

    const url = screen.getByLabelText("Webhook URL");
    const message = screen.getByRole("group", { name: "Alert message" });
    for (const field of [url, message]) expect(field).toHaveClass("min-w-0", "grow");
    expect(url.parentElement?.className).toBe(message.parentElement?.className);
    expect(regenerateButton()).toHaveClass("size-11");
    expect(copyMessage()).toHaveClass("size-11");
  });

  it("still opens the confirmation before it regenerates", async () => {
    const { regenerateCalls } = setup();
    await settle();

    fireEvent.click(regenerateButton());

    expect(confirmDialog()).toBeInTheDocument();
    expect(regenerateCalls()).toHaveLength(0);
  });

  it("still copies, and says Copied once it has", async () => {
    const writeText = stubClipboard();
    setup();
    await settle();

    await press(copyMessage());

    expect(writeText).toHaveBeenCalledWith(webhookMessage(ID));
    expect(copyMessage()).toHaveAccessibleName("Copied");
    expect(statusBeside(copyMessage())).toHaveTextContent("Copied");
  });
});

describe("the alert's expiry in the panel (MT.1, ex19, L18)", () => {
  const TODAY = new Date(2026, 10, 30, 15, 30);
  const patches = (calls: Call[]) => calls.filter((call) => call.init?.method === "PATCH");
  const section = () => screen.getByRole("heading", { level: 2, name: "Alert expiry" }).closest("form") as HTMLElement;
  const dateInput = () => screen.getByLabelText("Alert expiry") as HTMLInputElement;

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"], now: TODAY });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("is shown to the author only: with no date prop there is no section", async () => {
    setup();
    await settle();

    expect(screen.queryByRole("heading", { name: "Alert expiry" })).not.toBeInTheDocument();
    expect(document.querySelector("input[type='date']")).toBeNull();
  });

  it("closes the panel with a dashed separator and a heading of the panel's own size, with its info button", async () => {
    setup({ alertExpiresOn: "2026-12-20" });
    await settle();

    const heading = screen.getByRole("heading", { level: 2, name: "Alert expiry" });
    expect(heading.className).toBe(screen.getByRole("heading", { level: 2, name: "Connect a TradingView alert" }).className);
    expect(section()).toHaveClass("border-t", "border-dashed");
    fireEvent.click(within(section()).getByRole("button", { name: "About the alert's expiry" }));
    expect(
      screen.getByText("Expiry of the TradingView alert. We will tell you in Notifications 7 days before and on the same day."),
    ).toBeInTheDocument();
    // It is the last thing in the panel.
    expect(section().nextElementSibling).toBeNull();
  });

  it("shows the date in a 240 px date input with Save and Remove the date as icon buttons", async () => {
    setup({ alertExpiresOn: "2026-12-20" });
    await settle();

    expect(dateInput()).toHaveAttribute("type", "date");
    expect(dateInput().value).toBe("2026-12-20");
    expect(dateInput()).toHaveClass("max-w-60");
    const save = within(section()).getByRole("button", { name: "Save" });
    const clear = within(section()).getByRole("button", { name: "Remove the date" });
    expect(save).toHaveTextContent("");
    expect(save.querySelector("svg")).toHaveClass("lucide-check");
    expect(clear).toHaveTextContent("");
    expect(clear.querySelector("svg")).toHaveClass("lucide-x");
  });

  it.each([
    ["2026-12-20", "Expires in 20 days.", "text-ink-2"],
    ["2026-12-07", "Expires in 7 days.", "text-decision"],
    ["2026-11-30", "Expires today.", "text-decision"],
    ["2026-11-28", "Expired 2 days ago: the strategy receives no signals.", "text-loss"],
  ])("says %s as %s, in its tone, then the renewal and notice sentence", async (day, words, tone) => {
    setup({ alertExpiresOn: day });
    await settle();

    expect(within(section()).getByText(words)).toHaveClass(tone);
    expect(section()).toHaveTextContent(
      "Renew the alert in TradingView and enter the new date here. We will notify you in Notifications 7 days before and on the same day.",
    );
  });

  it("says there is no date when there is none, and offers no Remove", async () => {
    setup({ alertExpiresOn: null });
    await settle();

    expect(dateInput().value).toBe("");
    expect(within(section()).getByText("No date loaded.")).toBeInTheDocument();
    expect(within(section()).queryByRole("button", { name: "Remove the date" })).not.toBeInTheDocument();
    expect(within(section()).getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("saves the typed day with only that field", async () => {
    const { calls } = setup({ alertExpiresOn: "2026-12-20" });
    await settle();

    fireEvent.change(dateInput(), { target: { value: "2027-02-01" } });
    await press(within(section()).getByRole("button", { name: "Save" }));
    await settle();

    expect(patches(calls)).toHaveLength(1);
    expect(patches(calls)[0]?.url).toMatch(new RegExp(`/api/strategies/${ID}$`));
    expect(JSON.parse(String(patches(calls)[0]?.init?.body))).toEqual({ tv_alert_expires_on: "2027-02-01" });
  });

  it("removes the date by sending null", async () => {
    const { calls } = setup({ alertExpiresOn: "2026-11-28" });
    await settle();

    await press(within(section()).getByRole("button", { name: "Remove the date" }));
    await settle();

    expect(patches(calls)).toHaveLength(1);
    expect(JSON.parse(String(patches(calls)[0]?.init?.body))).toEqual({ tv_alert_expires_on: null });
  });

  it("says so when the server refuses, and keeps what was typed", async () => {
    setup({ alertExpiresOn: null, patchStatus: 422 });
    await settle();

    fireEvent.change(dateInput(), { target: { value: "2026-12-20" } });
    await press(within(section()).getByRole("button", { name: "Save" }));
    await settle();

    expect(screen.getByText("The date could not be saved. Try again.")).toBeInTheDocument();
    expect(dateInput().value).toBe("2026-12-20");
  });

  it("tells it in Spanish, in usted", async () => {
    await act(() => i18n.changeLanguage("es"));
    setup({ alertExpiresOn: "2026-11-28" });
    await settle();

    const form = screen.getByRole("heading", { level: 2, name: "Vencimiento de la alerta" }).closest("form") as HTMLElement;
    expect(within(form).getByText("Venció hace 2 días: la estrategia no recibe señales.")).toHaveClass("text-loss");
    expect(form).toHaveTextContent(
      "Renueve la alerta en TradingView y cargue aquí la nueva fecha. Le avisaremos en Notificaciones 7 días antes y el mismo día.",
    );
    expect(within(form).getByRole("button", { name: "Guardar" })).toBeInTheDocument();
    expect(within(form).getByRole("button", { name: "Quitar la fecha" })).toBeInTheDocument();
  });
});
