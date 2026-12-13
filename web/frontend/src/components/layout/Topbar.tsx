import { Link } from "react-router-dom";
import { Locator } from "./Locator";
import { Menu } from "lucide-react";
import { useState } from "react";
import { Button } from "../ui/button";
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetTrigger } from "../ui/sheet";
import { Brand, NavList, SessionControls } from "./Sidebar";
import { useI18n } from "../LocaleProvider";

/** Shared desktop navigation and compact mobile drawer. */
export function Topbar() {
  const { t } = useI18n();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  return (
    <header className="masthead">
      <div className="desktop-rail">
        <Link to="/" className="hidden px-2 lg:block">
          <Brand />
        </Link>
        <Locator />
        <NavList />
        <div className="mt-auto hidden border-t pt-3 lg:block">
          <SessionControls />
        </div>
      </div>
      <div className="masthead-inner">
        <div className="lg:hidden">
          <Sheet open={mobileMenuOpen} onOpenChange={setMobileMenuOpen}>
            <SheetTrigger render={<Button variant="ghost" size="icon" />}>
              <Menu className="size-5" />
              <span className="sr-only">{t("topbar.toggleNav")}</span>
            </SheetTrigger>
            <SheetContent side="left" className="w-72 max-w-[85vw] gap-0">
              <SheetHeader className="h-16 justify-center px-5">
                <SheetTitle render={<div />}>
                  <Brand />
                </SheetTitle>
              </SheetHeader>
              <div className="flex-1 overflow-y-auto px-3 py-2">
                <NavList onNavigate={() => setMobileMenuOpen(false)} />
              </div>
              <div className="border-t border-border p-3">
                <SessionControls />
              </div>
            </SheetContent>
          </Sheet>
        </div>
        <Link to="/" className="shrink-0">
          <Brand />
        </Link>
      </div>
    </header>
  );
}
