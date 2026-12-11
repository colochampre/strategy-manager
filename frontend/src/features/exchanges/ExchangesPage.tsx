import { useQueryClient } from "@tanstack/react-query";
import { BookOpen, Info, Search } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { Trans, useTranslation } from "react-i18next";
import { Link } from "react-router";

import { DeleteKeyControl } from "@/features/settings/DeleteKeyControl";
import { ExchangeKeyRow } from "@/features/settings/ExchangeKeyCard";
import { KeyEntryForm, type SavedKey } from "@/features/settings/KeyEntryForm";
import { NewKeyControl } from "@/features/settings/NewKeyControl";
import { type CredentialEntry, useCredentials } from "@/shared/api/credentials";
import { usePools } from "@/shared/api/pools";
import { exchangeList, knownPools, poolOn } from "@/shared/credentials/key-state";
import served from "@/shared/credentials/served-exchanges.json";
import { exchangeName } from "@/shared/exchanges/exchange-name";
import { ExchangeWordmark } from "@/shared/exchanges/ExchangeWordmark";
import { Card } from "@/shared/ui/Card";
import { InfoButton, InfoText, useInfoDisclosure } from "@/shared/ui/InfoDisclosure";
import { PageHeader } from "@/shared/ui/PageHeader";

/** The ids of the exchanges the panel manages a key for, in the file's display order. */
const SERVED = Object.keys(served);

/** The confirmations each served exchange asks for, by name (an exchange the file lists with none asks for none). */
const CONFIRMATIONS: Readonly<Record<string, readonly string[]>> = Object.fromEntries(
  Object.entries(served).map(([id, entry]) => [id, entry.confirmations]),
);

/** The served exchanges whose key signs with a passphrase (OKX). */
const PASSPHRASE = new Set(
  Object.entries(served)
    .filter(([, entry]) => "passphrase" in entry && entry.passphrase === true)
    .map(([id]) => id),
);

const RETRY_BUTTON = "min-h-11 rounded-lg border border-rule px-3.5 text-sm text-ink hover:bg-panel-2";

/**
 * Link exchange (S4, S9): the exchanges linked to the account, one row per exchange, drawn from `GET
 * /api/credentials` and `GET /api/pools` (design § B). It was the lower half of Settings until the redesign took the
 * keys out of Mi cuenta; every rule it enforced there stays. It holds the one open key form, and the end of a save
 * that worked: the form closes on the answer, the row says so, the focus returns to the toggle and one hidden status
 * region tells a screen reader.
 *
 * Across the top is the page's one action, `Link exchange`, which opens a select of the served exchanges with no
 * row. Under it, the linked exchanges: a filter, the total, and a row for each. The row is the key's card, so its
 * state (a key that trades, a read-only key, a keyless exchange) is the shared `keyMark(keyState(...))` and nothing
 * here decides it.
 *
 * Every failure to read is a line on the page. A row says "No key stored" or "the key is fine" only about what was
 * read: while the credentials are not known, or when the first read failed, there is no row at all, because a row
 * drawn from the file alone would claim a key does not exist that the panel could not look for. When a later read
 * fails the rows stay, under a line that says they may be out of date. When the pools could not be read no exchange
 * is called degraded on a guess, and one line says so.
 *
 * The page has no width cap of its own: like Strategies it fills the shell's column, so a row ends at the same
 * place on both (decision 60). What is capped is each sentence, inside its row.
 */
export function ExchangesPage() {
  const { t, i18n } = useTranslation();
  const titleId = useId();
  const filterId = useId();
  const credentials = useCredentials();
  const pools = usePools();
  const poolList = knownPools(pools);
  /** The exchange whose form is open, or none: the page holds at most one, so opening another empties this one. */
  const [openForm, setOpenForm] = useState<string | null>(null);
  /** A save is in flight: every button of every row is disabled meanwhile. */
  const [saving, setSaving] = useState(false);
  /**
   * Which toggle should have the focus once the form has left the document; a new object each time asks again.
   * `Link exchange` takes it when that row is gone, or when `exchange` is `null`.
   */
  const [focusRequest, setFocusRequest] = useState<{ exchange: string | null } | null>(null);
  const toggles = useRef(new Map<string, HTMLButtonElement>());
  const newKeyButton = useRef<HTMLButtonElement>(null);
  /** The select of `Link exchange` while it is open, with the exchange chosen in it (decision 80). */
  const [adding, setAdding] = useState<{ chosen: string | null } | null>(null);
  /**
   * The exchange whose `Delete key` dialog is open. Its row stays while the dialog does, even once the list says it
   * has no key: a delete whose answer was lost must say so on screen, and the dialog lives in the row.
   */
  const [deleting, setDeleting] = useState<string | null>(null);
  /** What the filter holds. It only hides rows: a hidden row keeps its form and its dialog. */
  const [filter, setFilter] = useState("");
  const queryClient = useQueryClient();
  /**
   * The last save that worked, kept until the owner does the next thing on the page. `last4` is the answer's, only
   * when it was exactly four characters; `listStamp` is when `['credentials']` was last read, so that the row
   * knows whether the list has been read again since.
   */
  const [lastSave, setLastSave] = useState<{
    exchange: string;
    last4: string | null;
    readOnly: boolean;
    listStamp: number;
    /** Ends at the next thing the owner does; the pending view of a list not read again does not end with it. */
    noticeOn: boolean;
  } | null>(null);
  /** What the always-present status region says; it is the only live region the save uses. */
  const [announcement, setAnnouncement] = useState("");
  const keysInfo = useInfoDisclosure();

  useEffect(() => {
    if (focusRequest === null) return;
    const toggle = focusRequest.exchange === null ? undefined : toggles.current.get(focusRequest.exchange);
    (toggle ?? newKeyButton.current)?.focus();
  }, [focusRequest]);

  /** The next thing the owner does ends the notice of a save: no timer (design § F). */
  function endNotice() {
    setLastSave((current) => (current === null ? null : { ...current, noticeOn: false }));
    setAnnouncement("");
  }

  function openFormOf(exchange: string) {
    endNotice();
    // Another row's form: the page holds one form at a time, so the select of `Link exchange` closes.
    if (adding?.chosen !== exchange) setAdding(null);
    setOpenForm(exchange);
  }

  /** `Link exchange` was pressed: its select replaces it, and any open form closes. */
  function openNewKey() {
    endNotice();
    setOpenForm(null);
    setAdding({ chosen: null });
  }

  /** An exchange was chosen in the select: its card is drawn under it with the form open. */
  function chooseNewKey(exchange: string) {
    endNotice();
    setAdding({ chosen: exchange });
    setOpenForm(exchange);
  }

  /** Cancel, or the chosen card's form closed: the select and the card go, and `Link exchange` takes the focus. */
  function cancelNewKey() {
    setAdding(null);
    setOpenForm(null);
    setFocusRequest({ exchange: null });
  }

  /**
   * A delete worked and the lists were read again: the status region says it and the focus goes to the row's
   * toggle, which is `Add key` now, because the `Delete key` the owner pressed is gone.
   */
  function deleted(exchange: string) {
    setDeleting(null);
    setAnnouncement(t("settings.delete.deletedStatus", { exchange: exchangeName(t, i18n, exchange) }));
    setFocusRequest({ exchange });
  }

  /**
   * A save worked: the form closes on the answer, without waiting for the lists, and the page remembers only what
   * the ANSWER said. The focus goes to the toggle once the form has left the document, and the status region
   * tells a screen reader, with the row's read-only sentence after it when the key cannot trade.
   */
  function saved(exchange: string, answer: SavedKey) {
    const stamp = queryClient.getQueryState(["credentials"])?.dataUpdatedAt ?? 0;
    setLastSave({ exchange, last4: answer.last4, readOnly: answer.readOnly, listStamp: stamp, noticeOn: true });
    setAnnouncement(
      [
        answer.last4 === null ? t("settings.card.savedNoHint") : t("settings.card.saved", { last4: answer.last4 }),
        answer.readOnly ? t("settings.card.readOnly", { exchange: exchangeName(t, i18n, exchange) }) : null,
      ]
        .filter((part) => part !== null)
        .join(" "),
    );
    setOpenForm(null);
    // A key saved from the select's card: the card joins the list, so the select closes.
    if (adding?.chosen === exchange) setAdding(null);
    setFocusRequest({ exchange });
  }

  /**
   * The last four characters of the key the LIST says is stored, or none. While a row is drawn from a save's
   * answer there is none: `Delete key` appears once the list has been read again (decision 59).
   */
  function listedLast4(exchange: string): string | null {
    if (credentials.data === undefined) return null;
    if (lastSave?.exchange === exchange && credentials.dataUpdatedAt <= lastSave.listStamp) return null;
    const entry = credentials.data.find((row) => row.exchange === exchange);
    return entry?.status === "STORED" ? entry.last4 : null;
  }

  /** Closes the form of `exchange` (unmounting and so emptying it) and returns the focus to the toggle that opened it. */
  function closeForm(exchange: string) {
    if (adding?.chosen === exchange) {
      cancelNewKey();
      return;
    }
    setOpenForm(null);
    setFocusRequest({ exchange });
  }

  /** A key saved on this row a moment ago, while the list has not been read again since. */
  function justSaved(exchange: string): boolean {
    return lastSave?.exchange === exchange && credentials.dataUpdatedAt <= lastSave.listStamp;
  }

  /**
   * The exchanges that get a row (decision 80): one whose key is stored, served or not; one that is degraded, with
   * no key and a pool KNOWN to be on, since that pool cannot trade; and one whose key was just saved. An exchange
   * with no key and no enabled pool has none: `Link exchange` adds it.
   */
  const cards =
    credentials.data === undefined
      ? []
      : exchangeList(SERVED, credentials.data, poolList ?? []).filter(
          (exchange) =>
            credentials.data.some((row) => row.exchange === exchange && row.status === "STORED") ||
            poolOn(exchange, poolList) === true ||
            justSaved(exchange) ||
            deleting === exchange,
        );
  /** What `Link exchange` offers: the served exchanges with no row, in the file's order (decision 80 Q1). */
  const available = SERVED.filter((exchange) => !cards.includes(exchange));
  const chosen = adding?.chosen ?? null;

  /** Whether the filter lets a row stand: its display name holds the text, whatever the case. */
  function matches(exchange: string): boolean {
    const wanted = filter.trim().toLowerCase();
    return wanted === "" || exchangeName(t, i18n, exchange).toLowerCase().includes(wanted);
  }
  const shown = cards.filter(matches).length;

  /** The key form of one card, the same on a row of the list and on the select's card. */
  function formOf(exchange: string, data: readonly CredentialEntry[]) {
    return (
      <KeyEntryForm
        id={`key-form-${exchange}`}
        exchange={exchange}
        name={exchangeName(t, i18n, exchange)}
        hasKey={
          data.some((row) => row.exchange === exchange && row.status === "STORED") ||
          // A key saved a moment ago is stored even if the list has not been read again.
          justSaved(exchange)
        }
        confirmations={CONFIRMATIONS[exchange] ?? []}
        passphrase={PASSPHRASE.has(exchange)}
        onClose={() => closeForm(exchange)}
        onSaved={(answer) => saved(exchange, answer)}
        onBusyChange={setSaving}
      />
    );
  }

  return (
    // The sections stack 4 apart, as every view's blocks do; the title alone steps 6 to them (L.13).
    <div className="flex flex-col gap-4">
      <PageHeader
        crumbs={[{ label: t("nav.exchanges") }]}
        title={t("nav.exchanges")}
        subtitle={t("pageHeader.exchanges")}
      />
      {/* The one status region: always in the document, hidden from sight, said once at a save. */}
      <p role="status" className="sr-only">
        {announcement}
      </p>
      {credentials.data !== undefined && (
        // The page's action across the top (ex6 `.bar-btn`), then the one-key line; the form of the exchange chosen
        // in its select is drawn right under them, outside the grid.
        <div className="mb-1 flex flex-col">
          <NewKeyControl
            available={available}
            open={adding !== null}
            chosen={chosen}
            busy={saving}
            onOpen={openNewKey}
            onChoose={chooseNewKey}
            onCancel={cancelNewKey}
            buttonRef={newKeyButton}
          />
          {chosen !== null && available.includes(chosen) && (
            <section
              aria-labelledby={`${titleId}-new`}
              className="mt-3 flex flex-col gap-3 rounded-[10px] border border-rule bg-panel p-[22px]"
            >
              <h3 id={`${titleId}-new`} className="flex h-6 items-center font-display text-[15px] font-semibold text-ink">
                <ExchangeWordmark exchange={chosen} className="h-[15px]" />
              </h3>
              {formOf(chosen, credentials.data)}
            </section>
          )}
          <p className="mt-3 flex items-center gap-2 text-[13px] text-ink-2">
            <Info aria-hidden="true" className="size-4 shrink-0 text-ink-3" />
            {t("exchangesPage.help")}
          </p>
          {/* The shortcut to the Guide's reason for a sub-account (ex17): one line, without repeating the text. */}
          <p className="mt-2 flex items-center gap-2 text-[13px] text-ink-2">
            <BookOpen aria-hidden="true" className="size-4 shrink-0 text-ink-3" />
            <span>
              <Trans
                i18nKey="exchangesPage.guideHint"
                components={{ guide: <Link to="/guide" className="text-gain hover:text-gain-bright" /> }}
              />
            </span>
          </p>
        </div>
      )}
      <Card
        title={t("exchangesPage.listTitle")}
        dense
        action={<InfoButton disclosure={keysInfo} label={t("settings.keys.info")} />}
      >
        <InfoText disclosure={keysInfo}>
          <p className="mb-3 text-xs text-ink-3">{t("settings.keys.intro")}</p>
        </InfoText>

        {credentials.status === "pending" && (
          <p role="status" className="text-[13px] text-ink-2">
            {t("settings.keys.loading")}
          </p>
        )}

        {credentials.status === "error" && credentials.data === undefined && (
          <div className="flex flex-wrap items-center gap-3">
            <p role="alert" className="text-[13px] text-loss">
              {t("settings.keys.error")}
            </p>
            <button type="button" className={RETRY_BUTTON} onClick={() => void credentials.refetch()}>
              {t("settings.keys.retry")}
            </button>
          </div>
        )}

        {credentials.data !== undefined && (
          <>
            {credentials.isError && (
              <div className="flex flex-wrap items-center gap-3">
                <p role="alert" className="text-[13px] text-loss">
                  {t("settings.keys.stale")}
                </p>
                <button type="button" className={RETRY_BUTTON} onClick={() => void credentials.refetch()}>
                  {t("settings.keys.retry")}
                </button>
              </div>
            )}
            {pools.isError && <p className="text-[13px] text-ink-2">{t("settings.keys.poolsUnknown")}</p>}
            {/* The filter and the total (ex6 `.inp`, `.total`, `.chip-n`). */}
            <div className="relative">
              <label htmlFor={filterId} className="sr-only">
                {t("exchangesPage.filter")}
              </label>
              <input
                id={filterId}
                type="search"
                value={filter}
                placeholder={t("exchangesPage.filterPlaceholder")}
                onChange={(event) => setFilter(event.target.value)}
                className="h-[38px] w-full rounded-full border border-rule bg-ground pr-11 pl-4 text-sm text-ink placeholder:text-ink-3 focus-visible:outline-2 focus-visible:outline-gain"
              />
              <Search
                aria-hidden="true"
                className="pointer-events-none absolute top-1/2 right-4 size-4 -translate-y-1/2 text-ink-3"
              />
            </div>
            <p className="my-3.5 flex items-center gap-2.5 font-medium text-ink">
              {t("exchangesPage.total")}{" "}
              <span className="rounded-md border border-rule bg-ground px-2.5 py-[3px] text-[12.5px]">
                {t("exchangesPage.count", { count: shown })}
              </span>
            </p>
            {cards.length > 0 && shown === 0 && (
              <p className="mb-3.5 text-[13px] text-ink-2">{t("exchangesPage.noMatch")}</p>
            )}
            {cards.length > 0 && (
              // The grid scrolls sideways inside its own frame when the screen is narrower than its columns.
              <div className="overflow-x-auto rounded-lg border border-rule">
                <table className="w-full border-collapse">
                  <thead>
                    <tr>
                      {(["exchange", "key", "permissions", "status", "linkedOn", "actions"] as const).map((column) => (
                        <th
                          key={column}
                          scope="col"
                          className={`border-b border-rule bg-ground px-3 py-2.5 text-[12.5px] font-medium whitespace-nowrap text-ink-3 ${
                            column === "actions" ? "text-right" : "text-left"
                          }`}
                        >
                          {t(`exchangesPage.columns.${column}`)}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  {cards.map((exchange) => (
                    <ExchangeKeyRow
                      key={exchange}
                      hidden={!matches(exchange)}
                      exchange={exchange}
                      entry={credentials.data.find((row) => row.exchange === exchange)}
                      poolOn={poolOn(exchange, poolList)}
                      served={SERVED.includes(exchange)}
                      open={openForm === exchange}
                      busy={saving}
                      saved={
                        lastSave?.exchange === exchange
                          ? {
                              last4: lastSave.last4,
                              readOnly: lastSave.readOnly,
                              // Read again since the save only when `dataUpdatedAt` moved past the stamp; a failed
                              // read does not move it, so the row stays drawn from the answer.
                              pending: credentials.dataUpdatedAt <= lastSave.listStamp,
                              showNotice: lastSave.noticeOn,
                            }
                          : null
                      }
                      onToggle={() => (openForm === exchange ? closeForm(exchange) : openFormOf(exchange))}
                      toggleRef={(element) => {
                        if (element === null) toggles.current.delete(exchange);
                        else toggles.current.set(exchange, element);
                      }}
                      deleteSlot={
                        <DeleteKeyControl
                          exchange={exchange}
                          name={exchangeName(t, i18n, exchange)}
                          last4={listedLast4(exchange)}
                          disabled={openForm === exchange || saving}
                          onOpen={() => {
                            endNotice();
                            setDeleting(exchange);
                          }}
                          onDeleted={() => deleted(exchange)}
                          onFocusFallback={() => setFocusRequest({ exchange })}
                          onClosed={() => setDeleting(null)}
                        />
                      }
                    >
                      {formOf(exchange, credentials.data)}
                    </ExchangeKeyRow>
                  ))}
                </table>
              </div>
            )}
          </>
        )}
      </Card>
    </div>
  );
}
