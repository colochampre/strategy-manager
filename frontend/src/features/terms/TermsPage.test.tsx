import { screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "@/app/router";
import { TermsPage } from "@/features/terms/TermsPage";
import i18n from "@/shared/i18n";
import { LEGAL_CONTACT } from "@/shared/legal/LegalDocument";
import { lock, renderAt, stubApi, unlock } from "@/test/harness";

const SECTIONS_EN = [
  "Who provides the service",
  "What the service does",
  "Who may use it",
  "What we commit to",
  "What you commit to",
  "Not financial advice",
  "Risks",
  "Strategies by other users",
  "Strategies you publish",
  "Acceptable use",
  "Availability",
  "Liability",
  "Records and authorities",
  "Plans and payments",
  "Stopping and suspension",
  "Privacy",
  "Changes to these terms",
  "Governing law",
  "Contact",
];

const SECTIONS_ES = [
  "Quién presta el servicio",
  "Qué hace el servicio",
  "Quién puede usarlo",
  "A qué nos obligamos",
  "A qué se obliga usted",
  "No es asesoramiento financiero",
  "Riesgos",
  "Estrategias de otros usuarios",
  "Estrategias que publica",
  "Uso aceptable",
  "Disponibilidad",
  "Responsabilidad",
  "Registros y autoridades",
  "Planes y pagos",
  "Baja y suspensión",
  "Privacidad",
  "Cambios en estos términos",
  "Ley aplicable",
  "Contacto",
];

describe("terms of service page", () => {
  beforeEach(async () => {
    await i18n.changeLanguage("en");
    unlock();
  });
  afterEach(async () => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
    lock();
    await i18n.changeLanguage("en");
  });

  it("titles the page and draws every section, in order", () => {
    renderAt(<TermsPage />);

    expect(screen.getByRole("heading", { level: 1, name: "Terms of service" })).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual(SECTIONS_EN);
  });

  it("names who provides the service from the build, as the privacy policy does", () => {
    vi.stubEnv("VITE_PRIVACY_OWNER_NAME", "Jane Example");
    vi.stubEnv("VITE_PRIVACY_OWNER_ADDRESS", "1 Example Street, Example City");
    renderAt(<TermsPage />);

    const who = screen.getByText(/is provided by/);
    expect(who).toHaveTextContent("Jane Example");
    expect(who).toHaveTextContent("1 Example Street, Example City");
  });

  it("says it is not advice, that all the capital can be lost, and that funds never leave the exchange", () => {
    renderAt(<TermsPage />);

    expect(screen.getByText(/is not investment, financial, legal or tax advice/)).toBeInTheDocument();
    expect(screen.getByText(/lose all of the capital you assign/)).toBeInTheDocument();
    expect(screen.getByText(/never holds your funds/)).toBeInTheDocument();
  });

  it("links the privacy policy and names where to write", () => {
    renderAt(<TermsPage />);

    expect(screen.getByRole("link", { name: "Read the privacy policy" })).toHaveAttribute("href", "/privacy");
    expect(screen.getAllByText(new RegExp(LEGAL_CONTACT.replace(/\./g, "\\."))).length).toBeGreaterThanOrEqual(2);
  });

  it("is governed by Argentine law, and lays out like the privacy policy", () => {
    renderAt(<TermsPage />);

    expect(screen.getByText(/laws of the Argentine Republic/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1 })).toHaveClass("text-center");
    expect(screen.getByText(/never holds your funds/).closest("article")).toHaveClass("sm:text-justify");
  });

  it("is dated", async () => {
    renderAt(<TermsPage />);
    expect(screen.getByText(/Last updated/)).toHaveTextContent("Last updated: December 15, 2026");

    await i18n.changeLanguage("es");
    expect(await screen.findByText(/Última actualización/)).toHaveTextContent("Última actualización: 15 de diciembre de 2026");
  });

  it("names OKX and BingX among the exchanges the orders go to, in both locales (OKX.7, BX.3)", async () => {
    renderAt(<TermsPage />);
    expect(screen.getByText(/^Strategy Manager receives the signals/)).toHaveTextContent(
      "on an exchange (for example Binance, Bybit, OKX or BingX), with the API key you add.",
    );

    await i18n.changeLanguage("es");
    expect(await screen.findByText(/^Strategy Manager recibe las señales/)).toHaveTextContent(
      "en su propia cuenta de un exchange (por ejemplo Binance, Bybit, OKX o BingX), con la API key que usted carga.",
    );
  });

  it("answers for the service's own damage and leaves disputes to the user's courts, as consumer law requires", () => {
    renderAt(<TermsPage />);

    expect(screen.getByText(/We answer for the damage the service itself causes you/)).toBeInTheDocument();
    expect(screen.getByText(/Market risk is yours/)).toBeInTheDocument();
    expect(screen.getByText(/the courts of your domicile/)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("[JURISDICTION]");
    expect(document.body).not.toHaveTextContent("[LIABILITY LIMIT");
  });

  it("is offered only to adults resident in Argentina, on true data, and reserves suspension", () => {
    renderAt(<TermsPage />);

    expect(screen.getByText(/adults resident in Argentina/)).toBeInTheDocument();
    expect(screen.getByText(/is not offered to residents of other countries/)).toBeInTheDocument();
    expect(screen.getByText(/first name, last name, CUIT and country of residence/)).toBeInTheDocument();
    expect(screen.getByText(/suspend or close an account whose data is false/)).toBeInTheDocument();
  });

  it("says each person holds one account and an exchange account is linked to one user only, in both locales (AU.2)", async () => {
    const { unmount } = renderAt(<TermsPage />);
    const paragraph = screen.getByText(/^Each person may hold one account\./);
    expect(paragraph).toHaveTextContent(
      "Each person may hold one account. An exchange account, with its API keys, may be linked to one user only: if another user has already linked it, saving its key is refused.",
    );
    expect(paragraph.previousElementSibling).toHaveTextContent(/^When you sign up you give your first name/);
    unmount();

    await i18n.changeLanguage("es");
    renderAt(<TermsPage />);
    expect(screen.getByText(/^Cada persona puede tener una sola cuenta\./)).toHaveTextContent(
      "Cada persona puede tener una sola cuenta. Una cuenta de exchange, con sus API keys, puede vincularse a un solo usuario: si otro usuario ya la vinculó, se rechaza guardar su key.",
    );
  });

  it("sets out the plans and payments: the balance, sending mistakes, prices, deletion and closing (PP.6)", () => {
    renderAt(<TermsPage />);

    expect(screen.getByText(/^Plans are paid in USDT, on the networks the app offers, to a deposit address that is yours alone\./)).toBeInTheDocument();
    expect(screen.getByText(/Your exchange's fees and the network's are yours to pay\./)).toBeInTheDocument();
    expect(screen.getByText(/to another address does not reach your balance and cannot be recovered\./)).toBeInTheDocument();
    expect(screen.getByText(/The balance is not refunded, is not converted into money and is not transferred to another account\./)).toBeInTheDocument();
    expect(screen.getByText(/A change does not affect a plan already bought: it applies from the next purchase or renewal\./)).toBeInTheDocument();
    expect(screen.getByText(/^If you delete your account, whatever balance is left is lost/)).toBeInTheDocument();
    expect(screen.getByText(/we will tell you at least 30 days before/)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("The service is free today.");
  });

  it("sets out the plans and payments in Spanish, in usted", async () => {
    await i18n.changeLanguage("es");
    renderAt(<TermsPage />);

    expect(screen.getByText(/El saldo no se reembolsa, no se convierte en dinero y no se transfiere a otra cuenta\./)).toBeInTheDocument();
    expect(screen.getByText(/^Si elimina su cuenta, el saldo que quede se pierde/)).toBeInTheDocument();
    expect(screen.getByText(/se lo avisaremos con al menos 30 días de anticipación/)).toBeInTheDocument();
  });

  it("says what the service commits to and what it does not guarantee", () => {
    renderAt(<TermsPage />);

    expect(screen.getByText(/We commit to:/)).toBeInTheDocument();
    expect(screen.getByText(/We do not guarantee profits/)).toBeInTheDocument();
  });

  it("states the risks of another user's strategy and who answers for its losses", () => {
    renderAt(<TermsPage />);

    expect(screen.getByText(/authored by another user/)).toBeInTheDocument();
    expect(screen.getByText(/Losses from a strategy you subscribe to are market risk/)).toBeInTheDocument();
  });

  it("separates the app's failures from TradingView's and the exchange's", () => {
    renderAt(<TermsPage />);

    expect(screen.getByText(/A failure of TradingView/)).toBeInTheDocument();
    expect(screen.getByText(/A failure of your exchange/)).toBeInTheDocument();
  });

  it("keeps the records a competent authority may request, and points to the deletion button", () => {
    renderAt(<TermsPage />);

    expect(screen.getByText(/only when a competent authority requests them/)).toBeInTheDocument();
    expect(screen.getByText(/delete your account from Settings/)).toBeInTheDocument();
    expect(screen.getByText(/asks you to accept them again/)).toBeInTheDocument();
  });

  it("reads in Spanish", async () => {
    await i18n.changeLanguage("es");
    renderAt(<TermsPage />);

    expect(screen.getByRole("heading", { level: 1, name: "Términos y condiciones" })).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual(SECTIONS_ES);
    expect(screen.getByText(/leyes de la República Argentina/)).toBeInTheDocument();
  });

  it("is reachable at /terms inside the shell", async () => {
    stubApi({ kind: "ok", body: { status: "ok", dry_run: true } });
    renderAt(<AppRoutes />, "/terms");

    expect(await screen.findByRole("heading", { level: 1, name: "Terms of service" })).toBeInTheDocument();
    expect(screen.getAllByRole("navigation", { name: "Sections" })).toHaveLength(1);
  });
});
