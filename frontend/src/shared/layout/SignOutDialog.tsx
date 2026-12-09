import { useTranslation } from "react-i18next";

import { BUTTON_SM, BUTTON_SM_LINE, DialogText, PlanDialog } from "@/features/plan/PlanDialog";
import { ACCESS_LOGOUT } from "@/shared/account/AccountDeletedScreen";

/**
 * Asks before signing out, since the sidebar's Sign out sits under My account, where a slip of the pointer lands. The
 * confirmation is itself the link to Access's logout, so leaving needs no script; Cancel and Escape keep the session.
 */
export function SignOutDialog({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  return (
    <PlanDialog title={t("signOut.title")} onClose={onClose} busy={false} onSubmit={onClose}>
      <DialogText>{t("signOut.body")}</DialogText>
      <div className="flex justify-end gap-2">
        <button type="button" className={BUTTON_SM} onClick={onClose}>
          {t("signOut.cancel")}
        </button>
        <a href={ACCESS_LOGOUT} className={BUTTON_SM_LINE}>
          {t("nav.signOut")}
        </a>
      </div>
    </PlanDialog>
  );
}
