import { ChevronDown, ChevronUp, LogOut, PanelLeftClose, PanelLeftOpen, X } from "lucide-react";
import { type ReactNode, type Ref, useState } from "react";
import { useTranslation } from "react-i18next";
import { matchPath, NavLink, useLocation } from "react-router";

import { ACCESS_LOGOUT } from "@/shared/account/AccountDeletedScreen";
import { useCredentials } from "@/shared/api/credentials";
import { useMe } from "@/shared/api/me";
import { cn } from "@/shared/lib/cn";
import { NavBadge } from "@/shared/layout/NavBadge";
import { BrandIcon } from "@/shared/layout/BrandIcon";
import { type NavGroup, type NavLeaf, type NavLinkItem, NOTIFICATIONS, useNavigation } from "@/shared/layout/navItems";
import { DOT_TONE, useUnseenKinds } from "@/shared/layout/NotificationBell";
import { useSidebarStore } from "@/shared/layout/sidebar-store";
import { SignOutDialog } from "@/shared/layout/SignOutDialog";
import { useBuildTag } from "@/shared/layout/useBuildTag";

/** One row of the sidebar, as the prototype draws it: 40 px high, the icon at 16 px. */
const ROW =
  "relative flex h-10 w-full items-center gap-3 rounded-lg px-3 text-left text-sm transition-colors hover:bg-panel-2 hover:text-ink motion-reduce:transition-none";
const ROW_COLLAPSED = "justify-center px-0";

interface BodyProps {
  /** Icons only. The drawer is never collapsed. */
  collapsed: boolean;
  /** Called when a link is followed: the drawer closes on it. */
  onNavigate?: (() => void) | undefined;
  /** What sits right of the brand: the collapse button on the desktop, the close button in the drawer. */
  control: ReactNode;
}

function Label({ collapsed, children }: { collapsed: boolean; children: ReactNode }) {
  // Collapsed, the name stays for assistive technology and for the link's own name.
  return <span className={cn("min-w-0 flex-1 truncate", collapsed && "sr-only")}>{children}</span>;
}

/** A status dot on a row: what the item has for the user (sidebar-order S2). */
interface Dot {
  testId: string;
  /** The background utility that colours it. */
  tone: string;
  kind?: string;
  title?: string;
}

/**
 * The dot sits in the column of the groups' chevrons, an 8 px dot 4 px in from the row's padding, so its centre is
 * the 16 px chevron's (L3). Collapsed to icons there is no such column: it goes to the icon's corner, ringed in the
 * panel's colour as the bell's is.
 */
function RowDot({ dot, collapsed }: { dot: Dot; collapsed: boolean }) {
  return (
    <i
      aria-hidden="true"
      data-testid={dot.testId}
      data-kind={dot.kind}
      title={dot.title}
      className={cn(
        "size-2 shrink-0 rounded-full",
        dot.tone,
        collapsed ? "absolute right-3 top-2 ring-2 ring-panel" : "mr-1",
      )}
    />
  );
}

function Leaf({
  item,
  collapsed,
  onNavigate,
  dot,
}: { item: NavLeaf; dot?: Dot | undefined } & Pick<BodyProps, "collapsed" | "onNavigate">) {
  const { t } = useTranslation();
  return (
    <NavLink
      to={item.to}
      end={item.end}
      onClick={onNavigate}
      className={({ isActive }) =>
        cn(ROW, collapsed && ROW_COLLAPSED, isActive ? "bg-panel-2 text-ink" : "text-ink-2")
      }
    >
      {({ isActive }) => (
        <>
          <item.icon aria-hidden="true" className={cn("size-4 shrink-0", isActive && "text-gain")} />
          <Label collapsed={collapsed}>{t(`nav.${item.labelKey}`)}</Label>
          {dot !== undefined && <RowDot dot={dot} collapsed={collapsed} />}
        </>
      )}
    </NavLink>
  );
}

function SubLink({ item, onNavigate }: { item: NavLinkItem; onNavigate?: (() => void) | undefined }) {
  const { t } = useTranslation();
  return (
    <NavLink
      to={item.to}
      end={item.end}
      onClick={onNavigate}
      className={({ isActive }) =>
        cn(
          "relative flex h-8.5 items-center justify-between gap-2 pl-5.5 pr-3 text-[13.5px] transition-colors hover:bg-panel-2 hover:text-ink motion-reduce:transition-none",
          isActive
            ? "rounded-r-lg bg-panel-2 text-ink before:absolute before:inset-y-1.5 before:-left-px before:w-0.5 before:bg-gain"
            : "rounded-lg text-ink-2",
        )
      }
    >
      <span className="truncate">{t(`nav.${item.labelKey}`)}</span>
      {item.badge && <NavBadge />}
    </NavLink>
  );
}

/**
 * A button that opens its pages below it. Its chevron turns and the list grows with the height of its content, both
 * at 200 ms and instant under `prefers-reduced-motion`. While the sidebar is collapsed to icons there is no room for
 * a list, so pressing the button opens the sidebar first: the pages stay reachable.
 *
 * `upward` is for the foot's group (RD.10, ex18). The foot is anchored to the bottom, so a list below its button
 * would grow upward and push the button up while the chevron said "down". The list is drawn above the button
 * instead, which then stays put, and the chevron points up while closed and down while open.
 */
function Group({
  group,
  collapsed,
  onNavigate,
  onExpandSidebar,
  upward = false,
  subtitle,
}: {
  group: NavGroup;
  onExpandSidebar: () => void;
  upward?: boolean;
  /** A second line under the group's name (My account names who is signed in), kept for assistive technology when collapsed. */
  subtitle?: string | undefined;
} & Pick<BodyProps, "collapsed" | "onNavigate">) {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  const inside = group.children.some((child) => matchPath({ path: child.to, end: false }, pathname) !== null);
  const [open, setOpen] = useState(group.openByDefault || inside);
  const shown = open && !collapsed;

  const press = () => {
    if (collapsed) {
      onExpandSidebar();
      setOpen(true);
      return;
    }
    setOpen(!open);
  };
  const Chevron = upward ? ChevronUp : ChevronDown;

  const panel = (
    <div
      data-group-panel
      aria-hidden={!shown}
      inert={!shown}
      className={cn(
        "grid transition-[grid-template-rows] duration-200 ease-out motion-reduce:transition-none",
        shown ? "grid-rows-[1fr]" : "grid-rows-[0fr]",
      )}
    >
      <div className="overflow-hidden">
        <div className={cn("ml-5 flex flex-col border-l border-rule", upward ? "mb-0.5 mt-1" : "mb-1 mt-0.5")}>
          {group.children.map((child) => (
            <SubLink key={child.to} item={child} onNavigate={onNavigate} />
          ))}
        </div>
      </div>
    </div>
  );

  return (
    <div>
      {upward && panel}
      <button
        type="button"
        aria-expanded={shown}
        onClick={press}
        className={cn(
          ROW,
          subtitle !== undefined && "h-auto min-h-10 py-1.5",
          collapsed && ROW_COLLAPSED,
          inside ? "text-ink" : "text-ink-2",
        )}
      >
        <group.icon aria-hidden="true" className={cn("size-4 shrink-0", inside && "text-gain")} />
        {subtitle === undefined ? (
          <Label collapsed={collapsed}>{t(`nav.${group.labelKey}`)}</Label>
        ) : (
          <span className={cn("flex min-w-0 flex-1 flex-col leading-tight", collapsed && "sr-only")}>
            <span className="truncate font-medium text-ink">{t(`nav.${group.labelKey}`)}</span>
            <span className="truncate text-xs text-ink-3">{subtitle}</span>
          </span>
        )}
        {/* What needs the owner stays in view while the list that holds it is closed. */}
        {!shown && group.children.some((child) => child.badge) && <NavBadge corner={collapsed} />}
        {!collapsed && (
          <Chevron
            aria-hidden="true"
            className={cn(
              "size-4 shrink-0 text-ink-3 transition-transform duration-200 ease-out motion-reduce:transition-none",
              shown && "rotate-180",
            )}
          />
        )}
      </button>
      {!upward && panel}
    </div>
  );
}

function BuildTag({ collapsed }: { collapsed: boolean }) {
  const { t } = useTranslation();
  const tag = useBuildTag();
  if (tag === null) return null;
  return (
    <p
      data-testid="build-tag"
      className={cn("mt-2 px-3 pt-1.5 font-mono text-[11.5px] text-ink-3", collapsed && "px-0 text-center text-[10px]")}
    >
      <span className={cn(collapsed && "sr-only")}>{t("nav.build")} </span>
      <span>{tag}</span>
    </p>
  );
}

/** The brand, the pages, and at the foot the account, the way out and the build. One body for the sidebar and the drawer. */
function SidebarBody({ collapsed, onNavigate, control }: BodyProps) {
  const { t } = useTranslation();
  const me = useMe().data;
  const { main, foot, admin, account } = useNavigation();
  const setCollapsed = useSidebarStore((state) => state.setCollapsed);
  const expandSidebar = () => setCollapsed(false);
  const signedInAs = me?.displayName ?? me?.email;
  const [signingOut, setSigningOut] = useState(false);
  // The bell's dot, by the bell's own rule; and amber, the colour of what asks the user to act, while no exchange has
  // a key. Nothing until the keys are read, so a slow answer never flashes it.
  const firstNew = useUnseenKinds()[0];
  const keys = useCredentials().data;
  const noExchange = keys !== undefined && !keys.some((entry) => entry.status === "STORED");
  const dotOf = (item: NavLeaf): Dot | undefined =>
    item === NOTIFICATIONS && firstNew !== undefined
      ? { testId: "nav-dot-notifications", tone: DOT_TONE[firstNew], kind: firstNew }
      : undefined;

  return (
    <>
      <div className={cn("flex items-center justify-between pb-5 pl-1.5 pr-1", collapsed && "flex-col gap-3 px-0 pb-4.5")}>
        <div className="flex items-center gap-2.5">
          <BrandIcon />
          <span className={cn("font-display text-[15px] font-semibold tracking-[0.01em] text-ink", collapsed && "sr-only")}>
            {t("app.name")}
          </span>
        </div>
        {control}
      </div>
      <div className="flex flex-col gap-0.5">
        {main.map((entry) =>
          "children" in entry ? (
            <Group
              key={entry.id}
              group={entry}
              collapsed={collapsed}
              onNavigate={onNavigate}
              onExpandSidebar={expandSidebar}
            />
          ) : (
            <Leaf key={entry.to} item={entry} collapsed={collapsed} onNavigate={onNavigate} dot={dotOf(entry)} />
          ),
        )}
      </div>
      <div className="mt-auto flex flex-col gap-0.5 border-t border-rule pt-3">
        <Leaf
          item={foot}
          collapsed={collapsed}
          onNavigate={onNavigate}
          dot={noExchange ? { testId: "nav-dot-exchanges", tone: "bg-decision", title: t("nav.noExchange") } : undefined}
        />
        {admin !== null && (
          <Group group={admin} collapsed={collapsed} onNavigate={onNavigate} onExpandSidebar={expandSidebar} upward />
        )}
        {/* My account opens upward into General and Plan, as the Administration group does (ex25). */}
        <Group
          group={account}
          collapsed={collapsed}
          onNavigate={onNavigate}
          onExpandSidebar={expandSidebar}
          upward
          subtitle={signedInAs}
        />
        {/* A link to the logout, so it still names where it goes; a click asks first. */}
        <a
          href={ACCESS_LOGOUT}
          onClick={(event) => {
            event.preventDefault();
            setSigningOut(true);
          }}
          className={cn(ROW, collapsed && ROW_COLLAPSED, "text-ink-2")}
        >
          <LogOut aria-hidden="true" className="size-4 shrink-0" />
          <Label collapsed={collapsed}>{t("nav.signOut")}</Label>
        </a>
        {signingOut && <SignOutDialog onClose={() => setSigningOut(false)} />}
        <BuildTag collapsed={collapsed} />
      </div>
    </>
  );
}

/**
 * The left rail from `lg`, 248 px wide or 72 px collapsed to icons (kept in the browser). Its width changes
 * gradually, and at once under `prefers-reduced-motion`. Below `lg` the drawer takes its place.
 */
export function Sidebar() {
  const { t } = useTranslation();
  const collapsed = useSidebarStore((state) => state.collapsed);
  const setCollapsed = useSidebarStore((state) => state.setCollapsed);

  return (
    <nav
      aria-label={t("nav.sections")}
      className={cn(
        "hidden shrink-0 flex-col overflow-y-auto overflow-x-hidden border-r border-rule bg-panel py-4 transition-[width] duration-200 ease-out motion-reduce:transition-none lg:flex",
        collapsed ? "w-18 px-2.5" : "w-62 px-3",
      )}
    >
      <SidebarBody
        collapsed={collapsed}
        control={
          <button
            type="button"
            aria-label={collapsed ? t("nav.expand") : t("nav.collapse")}
            onClick={() => setCollapsed(!collapsed)}
            className="inline-flex size-9 shrink-0 items-center justify-center rounded-lg text-ink-2 transition-colors hover:bg-panel-2 hover:text-ink motion-reduce:transition-none"
          >
            {collapsed ? (
              <PanelLeftOpen aria-hidden="true" className="size-4" />
            ) : (
              <PanelLeftClose aria-hidden="true" className="size-4" />
            )}
          </button>
        }
      />
    </nav>
  );
}

/** The same pages inside the mobile drawer: never collapsed, with a close button where the collapse button is. */
export function DrawerNavigation({
  onNavigate,
  onClose,
  closeRef,
}: {
  onNavigate: () => void;
  onClose: () => void;
  closeRef: Ref<HTMLButtonElement>;
}) {
  const { t } = useTranslation();
  return (
    <nav aria-label={t("nav.sections")} className="flex min-h-full flex-col px-3 pb-7 pt-4">
      <SidebarBody
        collapsed={false}
        onNavigate={onNavigate}
        control={
          <button
            ref={closeRef}
            type="button"
            aria-label={t("nav.closeMenu")}
            onClick={onClose}
            className="inline-flex size-9 shrink-0 items-center justify-center rounded-lg text-ink-2 transition-colors hover:bg-panel-2 hover:text-ink motion-reduce:transition-none"
          >
            <X aria-hidden="true" className="size-4" />
          </button>
        }
      />
    </nav>
  );
}
