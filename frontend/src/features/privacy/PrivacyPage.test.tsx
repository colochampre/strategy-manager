import { screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "@/app/router";
import { PRIVACY_CONTACT, PrivacyPage } from "@/features/privacy/PrivacyPage";
import i18n from "@/shared/i18n";
import { lock, renderAt, stubApi, unlock } from "@/test/harness";

const SECTIONS_EN = [
  "Who is responsible",
  "What the app stores",
  "What it is used for",
  "What other people can see",
  "Who else handles it",
  "Cookies and browser storage",
  "How long it is kept",
  "Your rights",
  "How it is protected",
  "Minimum age",
  "Changes to this policy",
  "Contact",
];

const SECTIONS_ES = [
  "Quién es responsable",
  "Qué guarda la app",
  "Para qué se usa",
  "Qué pueden ver otras personas",
  "Quién más interviene",
  "Cookies y almacenamiento del navegador",
  "Cuánto tiempo se guarda",
  "Sus derechos",
  "Cómo se protege",
  "Edad mínima",
  "Cambios en esta política",
  "Contacto",
];

describe("privacy policy page", () => {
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
    renderAt(<PrivacyPage />);

    expect(screen.getByRole("heading", { level: 1, name: "Privacy policy" })).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual(SECTIONS_EN);
  });

  it("names where to write, so a user can exercise their rights", () => {
    renderAt(<PrivacyPage />);

    expect(screen.getAllByText(new RegExp(PRIVACY_CONTACT.replace(/\./g, "\\."))).length).toBeGreaterThanOrEqual(3);
  });

  it("names the person responsible and their address from the build, never from the source", () => {
    vi.stubEnv("VITE_PRIVACY_OWNER_NAME", "Jane Example");
    vi.stubEnv("VITE_PRIVACY_OWNER_ADDRESS", "1 Example Street, Example City");
    renderAt(<PrivacyPage />);

    const who = screen.getByText(/is run by/);
    expect(who).toHaveTextContent("Jane Example");
    expect(who).toHaveTextContent("1 Example Street, Example City");
    expect(who).not.toHaveTextContent("[FULL NAME]");
  });

  it("shows the placeholders when the build carries no name or address", () => {
    vi.stubEnv("VITE_PRIVACY_OWNER_NAME", "");
    vi.stubEnv("VITE_PRIVACY_OWNER_ADDRESS", "");
    renderAt(<PrivacyPage />);

    const who = screen.getByText(/is run by/);
    expect(who).toHaveTextContent("[FULL NAME]");
    expect(who).toHaveTextContent("[ADDRESS]");
  });

  it("names the server's provider and where it runs", () => {
    renderAt(<PrivacyPage />);

    expect(screen.getByText(/server rented from netcup GmbH/)).toHaveTextContent("Nuremberg, Germany");
    expect(document.body).not.toHaveTextContent("[SERVER PROVIDER]");
    expect(document.body).not.toHaveTextContent("[SERVER COUNTRY]");
  });

  it("says what is never stored and that keys are encrypted", () => {
    renderAt(<PrivacyPage />);

    expect(screen.getByText(/never stores a password/i)).toBeInTheDocument();
    expect(screen.getByText(/encrypted before they are stored/i)).toBeInTheDocument();
  });

  it("does not say payments go unstored, now that each payment's network and transaction are kept (PP.5)", () => {
    renderAt(<PrivacyPage />);

    const never = screen.getByText(/never stores a password/i);
    expect(never).not.toHaveTextContent(/payment details/i);
    expect(never).toHaveTextContent(/card or bank account details/i);
  });

  it("names the identity asked at sign-up, says it is required, and records each acceptance", () => {
    renderAt(<PrivacyPage />);

    expect(screen.getByText(/first name, last name, CUIT and country of residence/)).toBeInTheDocument();
    expect(screen.getByText(/are required: without them the app cannot be used/)).toBeInTheDocument();
    expect(screen.getByText(/Every acceptance of the terms and of this policy/)).toBeInTheDocument();
  });

  it("says the date of a suspension is stored, in both locales", async () => {
    const { unmount } = renderAt(<PrivacyPage />);
    expect(document.body).toHaveTextContent("If the administrator suspends your account, the date of the suspension.");
    unmount();

    await i18n.changeLanguage("es");
    renderAt(<PrivacyPage />);
    expect(document.body).toHaveTextContent("Si el administrador suspende su cuenta, la fecha de la suspensión.");
  });

  it("says the plan, its date and every plan the administrator assigns are stored, right after the suspension, in both locales (PP.3a)", async () => {
    const { unmount } = renderAt(<PrivacyPage />);
    const itemEn = screen.getByText(/^Your plan and the date it runs until/);
    expect(itemEn).toHaveTextContent(
      "Your plan and the date it runs until, and every plan the administrator assigns you: which plan, until when and when it was assigned.",
    );
    expect(itemEn.previousElementSibling).toHaveTextContent(/^If the administrator suspends your account/);
    unmount();

    await i18n.changeLanguage("es");
    renderAt(<PrivacyPage />);
    expect(screen.getByText(/^Su plan y la fecha hasta la que rige/)).toHaveTextContent(
      "Su plan y la fecha hasta la que rige, y cada plan que el administrador le asigne: cuál, hasta cuándo y cuándo se asignó.",
    );
  });

  it("says the choice of what stays active is stored, right after the plan, in both locales (PP.4)", async () => {
    const { unmount } = renderAt(<PrivacyPage />);
    const itemEn = screen.getByText(/^During the grace of a plan that lapsed/);
    expect(itemEn).toHaveTextContent(
      "During the grace of a plan that lapsed, which of your strategies and subscriptions you choose to keep active, and when you chose. The choice counts only for that plan's date.",
    );
    expect(itemEn.previousElementSibling).toHaveTextContent(/^Your plan and the date it runs until/);
    unmount();

    await i18n.changeLanguage("es");
    renderAt(<PrivacyPage />);
    expect(screen.getByText(/^Durante la gracia de un plan vencido/)).toHaveTextContent(
      "Durante la gracia de un plan vencido, cuáles de sus estrategias y suscripciones elige mantener activas, y cuándo las eligió. La elección cuenta solo para la fecha de ese plan.",
    );
  });

  it("says the access seat survey is stored, right after the plan choice, and that the administrator sees it, in both locales (PP.2, D8)", async () => {
    const { unmount } = renderAt(<PrivacyPage />);
    const itemEn = screen.getByText(/^Whether you hold one of the service's access seats/);
    expect(itemEn).toHaveTextContent(
      "Whether you hold one of the service's access seats, the last sign-in Cloudflare Access reports, and, if you lose the seat, when and why. It is checked every ten minutes.",
    );
    expect(itemEn.previousElementSibling).toHaveTextContent(/^During the grace of a plan that lapsed/);
    expect(screen.getByText(/^The administrator of the service sees the list of users:/)).toHaveTextContent(
      /the last sign-in, the plan with its date, and the access seat\. No amounts\.$/,
    );
    unmount();

    await i18n.changeLanguage("es");
    renderAt(<PrivacyPage />);
    expect(screen.getByText(/^Si usted ocupa uno de los asientos de acceso/)).toHaveTextContent(
      "Si usted ocupa uno de los asientos de acceso del servicio, el último inicio de sesión que informa Cloudflare Access y, si pierde el asiento, cuándo y por qué. Se revisa cada diez minutos.",
    );
    expect(screen.getByText(/^El administrador del servicio ve la lista de usuarios:/)).toHaveTextContent(
      /el último inicio de sesión, el plan con su fecha y el asiento de acceso\. Sin montos\.$/,
    );
  });

  it("says the balance, the renewal settings and the deposit addresses are stored, right after the seat, in both locales (PP.5)", async () => {
    const { unmount } = renderAt(<PrivacyPage />);
    const balance = screen.getByText(/^Your balance of the plan payments/);
    expect(balance).toHaveTextContent(
      "Your balance of the plan payments and every movement of it: each payment received, with its network and transaction, each plan bought with it, with its date and price (the automatic renewal's included), and each automatic renewal that was not done, with the plan, the period and the price it would have bought and your balance then.",
    );
    expect(balance.previousElementSibling).toHaveTextContent(/^Whether you hold one of the service's access seats/);
    const renewal = screen.getByText(/^Your renewal settings/);
    expect(renewal).toHaveTextContent(
      "Your renewal settings (whether the plan renews itself from the balance, for which period and with which plan) and the purchase you left armed, if any, until the balance covers it.",
    );
    expect(renewal.previousElementSibling).toBe(balance);
    const address = screen.getByText(/^Your own deposit address on each network/);
    expect(address).toHaveTextContent(
      "Your own deposit address on each network, assigned the first time you pay and never changed. It is derived from a public key: the server holds no key that can move what arrives there.",
    );
    expect(address.previousElementSibling).toBe(renewal);
    unmount();

    await i18n.changeLanguage("es");
    renderAt(<PrivacyPage />);
    expect(screen.getByText(/^Su saldo de pagos del plan/)).toHaveTextContent(
      "Su saldo de pagos del plan y cada movimiento de él: cada pago recibido, con su red y su transacción, cada plan comprado con él, con su fecha y su precio (también el que compra la renovación automática), y cada renovación automática que no se hizo, con el plan, el período y el precio que habría comprado y su saldo en ese momento.",
    );
    expect(screen.getByText(/^Sus ajustes de renovación/)).toHaveTextContent(
      "Sus ajustes de renovación (si el plan se renueva solo con el saldo, por qué período y con qué plan) y la compra que dejó armada, si hay alguna, hasta que el saldo la cubra.",
    );
    expect(screen.getByText(/^Su propia dirección de depósito en cada red/)).toHaveTextContent(
      "Su propia dirección de depósito en cada red, asignada la primera vez que usted paga y que nunca cambia. Se deriva de una clave pública: el servidor no guarda ninguna clave que pueda mover lo que llega allí.",
    );
  });

  it("says payments are public on their networks, who reads the networks, and that the balance's movements are kept, in both locales (PP.6)", async () => {
    const { unmount } = renderAt(<PrivacyPage />);
    const onChain = screen.getByText(/^Payments are made on public networks/);
    expect(onChain).toHaveTextContent(
      "Payments are made on public networks: anyone can see the transfers that reach a deposit address and their move to the service's wallet. The app never publishes whose address each one is.",
    );
    expect(onChain.previousElementSibling).toHaveTextContent(/^The administrator of the service sees the list of users/);
    const readers = screen.getByText(/^TronGrid, NodeReal and BNB Chain's public nodes/);
    expect(readers).toHaveTextContent(
      "TronGrid, NodeReal and BNB Chain's public nodes, through which the app reads and uses the TRON and BNB Chain networks, see the deposit addresses it looks up, not whom they belong to.",
    );
    expect(readers.previousElementSibling).toHaveTextContent(/^TradingView sends the alerts/);
    const kept = screen.getByText(/^Movements of your balance/);
    expect(kept).toHaveTextContent("Movements of your balance: they are kept and never altered, like the records of trades.");
    expect(kept.previousElementSibling).toHaveTextContent(/^Orders and trades/);
    unmount();

    await i18n.changeLanguage("es");
    renderAt(<PrivacyPage />);
    expect(screen.getByText(/^Los pagos se hacen en redes públicas/)).toHaveTextContent(
      "Los pagos se hacen en redes públicas: cualquiera puede ver las transferencias que llegan a una dirección de depósito y su paso a la billetera del servicio. La app nunca publica a quién pertenece cada dirección.",
    );
    expect(screen.getByText(/^TronGrid, NodeReal y los nodos públicos de BNB Chain/)).toHaveTextContent(
      "TronGrid, NodeReal y los nodos públicos de BNB Chain, con los que la app lee y usa las redes TRON y BNB Chain, ven las direcciones de depósito que consulta, no a quién pertenecen.",
    );
    expect(screen.getByText(/^Movimientos de su saldo/)).toHaveTextContent(
      "Movimientos de su saldo: se conservan y nunca se modifican, como los registros de operaciones.",
    );
  });

  it("says a key's fingerprint and, on Bybit, OKX and BingX, its account identifier are kept to link an exchange account to one user only, right after the keys, in both locales (AU.2, OKX.7, BX.3)", async () => {
    const { unmount } = renderAt(<PrivacyPage />);
    const itemEn = screen.getByText(/^When you save a key, a fingerprint of it/);
    expect(itemEn).toHaveTextContent(
      "When you save a key, a fingerprint of it (a keyed hash that cannot be turned back into the key) and, on Bybit, OKX and BingX, the identifier of the exchange account the key belongs to, which the exchange reports. They serve only to prevent one exchange account from being linked to more than one user.",
    );
    expect(itemEn.previousElementSibling).toHaveTextContent(/^The API keys you add for your exchanges/);
    expect(
      screen.getByText(
        "The fingerprint of a key and, on Bybit, OKX and BingX, its account identifier: while your account exists, also for a key you deleted or replaced; they are erased with your keys when you delete your account.",
      ),
    ).toBeInTheDocument();
    unmount();

    await i18n.changeLanguage("es");
    renderAt(<PrivacyPage />);
    expect(screen.getByText(/^Al guardar una key, una huella de ella/)).toHaveTextContent(
      "Al guardar una key, una huella de ella (un hash con clave que no puede convertirse de nuevo en la key) y, en Bybit, OKX y BingX, el identificador de la cuenta del exchange a la que pertenece la key, que informa el exchange. Sirven solo para impedir que una misma cuenta de exchange se vincule a más de un usuario.",
    );
    expect(
      screen.getByText(
        "La huella de una key y, en Bybit, OKX y BingX, el identificador de su cuenta: mientras su cuenta exista, también para una key que usted eliminó o reemplazó; se borran junto con sus keys al eliminar su cuenta.",
      ),
    ).toBeInTheDocument();
  });

  it("says OKX's passphrase is stored with its key, and names OKX and BingX among the exchanges, in both locales (OKX.7, BX.3)", async () => {
    const { unmount } = renderAt(<PrivacyPage />);
    expect(screen.getByText(/^The API keys you add for your exchanges/)).toHaveTextContent(
      "The API keys you add for your exchanges, with the passphrase OKX asks for beside its key. They are encrypted before they are stored, opened only to sign your orders, and never shown again except for their last four characters. A key that allows withdrawals is refused.",
    );
    expect(screen.getByText(/^Your exchange \(for example/)).toHaveTextContent(
      "Your exchange (for example Binance, Bybit, OKX or BingX) receives your orders, in your own account and with your own key. Its own privacy policy applies there.",
    );
    unmount();

    await i18n.changeLanguage("es");
    renderAt(<PrivacyPage />);
    expect(screen.getByText(/^Las API keys que cargue de sus exchanges/)).toHaveTextContent(
      "Las API keys que cargue de sus exchanges, con la passphrase que OKX pide junto a su key. Se cifran antes de guardarse, solo se abren para firmar sus órdenes y nunca se vuelven a mostrar, salvo sus últimos cuatro caracteres. Una key que permite retiros se rechaza.",
    );
    expect(screen.getByText(/^Su exchange \(por ejemplo/)).toHaveTextContent(
      "Su exchange (por ejemplo Binance, Bybit, OKX o BingX) recibe sus órdenes, en su propia cuenta y con su propia key. Allí rige su propia política de privacidad.",
    );
  });

  it("lists the signals the subscriptions receive and what became of them, right after the orders, in both locales (SO.1)", async () => {
    const { unmount } = renderAt(<PrivacyPage />);
    const itemEn = screen.getByText(/^Every signal your subscriptions receive and what became of it:/);
    expect(itemEn).toHaveTextContent(
      "Every signal your subscriptions receive and what became of it: the position it opened or closed, or why it was not done. The Overview counts the openings that were not done; only you see it.",
    );
    expect(itemEn.previousElementSibling).toHaveTextContent(/^Every order placed for you/);
    unmount();

    await i18n.changeLanguage("es");
    renderAt(<PrivacyPage />);
    const itemEs = screen.getByText(/^Cada señal que reciben sus suscripciones/);
    expect(itemEs).toHaveTextContent(
      "Cada señal que reciben sus suscripciones y qué resultó de ella: la posición que abrió o cerró, o por qué no se hizo. El Panel de control cuenta las aperturas que no se hicieron; solo usted lo ve.",
    );
    expect(itemEs.previousElementSibling).toHaveTextContent(/^Cada orden hecha a su nombre/);
  });

  it("asks the express consent the transfer abroad needs", () => {
    renderAt(<PrivacyPage />);

    expect(screen.getByText(/you expressly consent to that international transfer/)).toBeInTheDocument();
  });

  it("explains the deletion button and what it keeps, with no placeholder left", () => {
    renderAt(<PrivacyPage />);

    expect(screen.getByText(/delete your account from Settings/)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("[HOW TRADE RECORDS");
  });

  it("says Settings shows the identity and corrects the names, and the rest goes through the contact address", () => {
    renderAt(<PrivacyPage />);

    expect(screen.queryAllByText(/In Settings you can see the details you gave at sign-up/)).toHaveLength(1);
    expect(screen.queryAllByText(/correct your first and last name there/)).toHaveLength(1);
  });

  it("says server logs keep each request's IP address for up to six months, and backups last 30 days", () => {
    renderAt(<PrivacyPage />);

    expect(screen.getByText(/A technical log of the requests/)).toHaveTextContent("the IP address it came from");
    const logs = screen.getByText(/^Server logs:/);
    expect(logs).toHaveTextContent("up to six months");
    expect(logs).toHaveTextContent("the IP address it came from");
    const backups = screen.getByText(/^Database backups:/);
    expect(backups).toHaveTextContent("up to 30 days");
    expect(backups).toHaveTextContent("The data of a deleted account leaves them within that time.");
    expect(document.body).not.toHaveTextContent("[LOG RETENTION]");
    expect(document.body).not.toHaveTextContent("[BACKUP RETENTION]");
  });

  it("says the same of logs and backups in Spanish", async () => {
    await i18n.changeLanguage("es");
    renderAt(<PrivacyPage />);

    expect(screen.getByText(/^Registros del servidor:/)).toHaveTextContent("hasta seis meses");
    expect(screen.getByText(/^Registros del servidor:/)).toHaveTextContent("la dirección IP desde la que llegó");
    expect(screen.getByText(/^Copias de seguridad de la base de datos:/)).toHaveTextContent("hasta 30 días");
    expect(document.body).not.toHaveTextContent("[RETENCIÓN DE REGISTROS]");
    expect(document.body).not.toHaveTextContent("[RETENCIÓN DE COPIAS]");
  });

  it("is dated", async () => {
    renderAt(<PrivacyPage />);
    expect(screen.getByText(/Last updated/)).toHaveTextContent("Last updated: December 15, 2026");

    await i18n.changeLanguage("es");
    expect(await screen.findByText(/Última actualización/)).toHaveTextContent("Última actualización: 15 de diciembre de 2026");
  });

  it("says the records answer a competent authority, and nobody else", () => {
    renderAt(<PrivacyPage />);

    expect(screen.getByText(/only when a competent authority requests them/)).toBeInTheDocument();
  });

  it("carries the control authority's notice that Argentine law requires", () => {
    renderAt(<PrivacyPage />);

    expect(screen.getByText(/AGENCIA DE ACCESO A LA INFORMACIÓN PÚBLICA/)).toBeInTheDocument();
  });

  it("centres the title and its date, and justifies the text from a tablet up", () => {
    renderAt(<PrivacyPage />);

    expect(screen.getByRole("heading", { level: 1 })).toHaveClass("text-center");
    expect(screen.getByText(/Last updated/)).toHaveClass("text-center");
    expect(screen.getByText(/never stores a password/i).closest("article")).toHaveClass("sm:text-justify");
  });

  it("reads in Spanish", async () => {
    vi.stubEnv("VITE_PRIVACY_OWNER_NAME", "Jane Example");
    await i18n.changeLanguage("es");
    renderAt(<PrivacyPage />);

    expect(screen.getByRole("heading", { level: 1, name: "Política de privacidad" })).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual(SECTIONS_ES);
    expect(screen.getByText(/es operado por/)).toHaveTextContent("Jane Example");
  });

  it.each([
    ["en", "The day the TradingView alert of a strategy you create expires, if you enter one. It is used only to remind you, only you see it"],
    ["es", "La fecha en que vence la alerta de TradingView de una estrategia que usted crea, si la carga. Sirve solo para recordársela, solo usted la ve"],
  ])("says what is stored of a strategy's alert expiry date, in %s (MT.1)", async (language, sentence) => {
    await i18n.changeLanguage(language);
    stubApi({ kind: "ok", body: { status: "ok", dry_run: true } });
    renderAt(<PrivacyPage />, "/privacy");

    expect(await screen.findByText(new RegExp(sentence))).toBeInTheDocument();
  });

  it("is reachable at /privacy inside the shell", async () => {
    stubApi({ kind: "ok", body: { status: "ok", dry_run: true } });
    renderAt(<AppRoutes />, "/privacy");

    expect(await screen.findByRole("heading", { level: 1, name: "Privacy policy" })).toBeInTheDocument();
    expect(screen.getAllByRole("navigation", { name: "Sections" })).toHaveLength(1);
  });
});
