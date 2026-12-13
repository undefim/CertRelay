import { NavLink } from "react-router-dom";
import {
  LayoutGrid,
  Globe2,
  Server,
  Network,
  ChartSpline,
  Settings2,
  Sun,
  Moon,
  Languages,
  LogOut,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { useI18n } from "../LocaleProvider";
import { useTheme } from "../ThemeProvider";
import { useAuth } from "../AuthProvider";
import { Button } from "../ui/button";

export const navigation = [
  { labelKey: "nav.dashboard", href: "/", icon: LayoutGrid },
  { labelKey: "nav.domains", href: "/domains", icon: Globe2 },
  { labelKey: "nav.nodes", href: "/nodes", icon: Server },
  { labelKey: "nav.dnsChannels", href: "/dns-channels", icon: Network },
  { labelKey: "nav.jobs", href: "/jobs", icon: ChartSpline },
  { labelKey: "nav.settings", href: "/settings", icon: Settings2 },
] as const;

export function Brand({ className }: { className?: string }) {
  const { t } = useI18n();
  return (
    <div className={cn("flex items-center gap-2.5 text-[0.95rem] font-semibold tracking-tight", className)}>
      <img src="/favicon.svg" width="26" height="26" alt="" />
      <span className="brand-word" aria-label={t("app.name")}>
        SSL Sync
      </span>
    </div>
  );
}

export function NavList({ onNavigate }: { onNavigate?: () => void }) {
  const { t } = useI18n();
  return (
    <nav className={onNavigate ? "mobile-nav" : "desktop-nav"}>
      {navigation.map((item, index) => (
        <div key={item.href}>
          {(index === 0 || index === 4) && (
            <div className="nav-group">{t(index === 0 ? "ui.workspace" : "ui.system")}</div>
          )}
          <NavLink to={item.href} end={item.href === "/"} onClick={onNavigate}>
            <item.icon className="nav-icon" size={18} strokeWidth={1.8} />
            {t(item.labelKey)}
          </NavLink>
        </div>
      ))}
    </nav>
  );
}

/** Theme, language and sign-out: the things that apply to the whole console. */
export function SessionControls() {
  const { t, language, setLanguage } = useI18n();
  const { resolvedTheme, setTheme } = useTheme();
  const { logout } = useAuth();

  return (
    <div className="session-controls flex items-center gap-1">
      <Button
        variant="ghost"
        size="icon"
        title={t("topbar.toggleTheme")}
        onClick={() => setTheme(resolvedTheme === "dark" ? "light" : "dark")}
      >
        <Sun className="size-[1.1rem] scale-100 rotate-0 transition-transform duration-300 dark:scale-0 dark:-rotate-90" />
        <Moon className="absolute size-[1.1rem] scale-0 rotate-90 transition-transform duration-300 dark:scale-100 dark:rotate-0" />
        <span className="sr-only">{t("topbar.toggleTheme")}</span>
      </Button>
      <Button
        variant="ghost"
        size="icon"
        title={language === "zh-CN" ? "English" : "简体中文"}
        onClick={() => setLanguage(language === "zh-CN" ? "en-US" : "zh-CN")}
      >
        <Languages className="size-[1.1rem]" />
        <span className="sr-only">{t("settings.language")}</span>
      </Button>
      <Button variant="ghost" className="ml-auto text-muted-foreground" onClick={logout}>
        <LogOut className="size-4" />
        {t("topbar.logout")}
      </Button>
    </div>
  );
}
