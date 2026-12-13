import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { ArrowUpRight, Search } from "lucide-react";
import { useI18n } from "../LocaleProvider";
import { Dialog, DialogContent, DialogTitle } from "../ui/dialog";
import { api } from "../../lib/api";
import type { OverviewResponse } from "../../types/api";
import { navigation } from "./Sidebar";

export function Locator() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [index, setIndex] = useState(0);
  const { data, isError } = useQuery<OverviewResponse>({
    queryKey: ["overview"],
    queryFn: () => api.get("/admin/overview"),
    enabled: open,
  });
  useEffect(() => {
    function shortcut(e: KeyboardEvent) {
      if (!(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== "k" || e.repeat) return;
      if (document.querySelector('[role="dialog"]') && !open) return;
      e.preventDefault();
      setText("");
      setIndex(0);
      setOpen(!open);
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, [open]);
  const results = [
    ...navigation.map((n) => ({ name: t(n.labelKey), href: n.href, group: t("ui.page") })),
    ...(data?.certificates ?? []).map((d) => ({
      name: d.domain,
      href: `/domains?q=${encodeURIComponent(d.domain)}`,
      group: t("table.domain"),
    })),
    ...(data?.nodes ?? []).map((n) => ({ name: n.name, href: `/nodes/${n.id}`, group: n.ip || t("nav.nodes") })),
  ]
    .filter((r) => (r.name + " " + r.group).toLowerCase().includes(text.trim().toLowerCase()))
    .slice(0, 40);
  const selected = Math.min(index, results.length - 1);
  const go = (href: string) => {
    setOpen(false);
    navigate(href);
  };
  useEffect(() => {
    if (open) document.getElementById(`quick-${selected}`)?.scrollIntoView({ block: "nearest" });
  }, [open, selected]);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <button
        className="quick-trigger"
        onClick={() => {
          setText("");
          setIndex(0);
          setOpen(true);
        }}
        aria-label={t("ui.find")}
      >
        <Search size={16} />
        <span>{t("ui.find")}</span>
        <kbd>{navigator.platform.includes("Mac") ? "⌘ K" : "Ctrl K"}</kbd>
      </button>
      <DialogContent className="gap-0 overflow-hidden p-0 sm:max-w-lg" showCloseButton={false}>
        <DialogTitle className="sr-only">{t("ui.find")}</DialogTitle>
        <div className="flex items-center gap-3 border-b px-4">
          <Search size={17} />
          <input
            autoFocus
            role="combobox"
            aria-controls="quick-results"
            aria-expanded
            aria-autocomplete="list"
            aria-activedescendant={selected >= 0 ? `quick-${selected}` : undefined}
            aria-label={t("ui.find")}
            className="h-14 min-w-0 flex-1 outline-none focus-visible:outline-none"
            placeholder={t("ui.placeholder")}
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setIndex(0);
            }}
            onKeyDown={(e) => {
              if (!results.length || e.nativeEvent.isComposing) return;
              if (e.key === "Enter") go(results[selected].href);
              if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                setIndex((selected + (e.key === "ArrowDown" ? 1 : -1) + results.length) % results.length);
              }
            }}
          />
          <button className="text-xs text-muted-foreground" onClick={() => setOpen(false)}>
            Esc
          </button>
        </div>
        <div role="listbox" id="quick-results" className="max-h-[48dvh] overflow-auto p-2">
          {results.map((r, i) => (
            <button
              key={r.href}
              role="option"
              id={`quick-${i}`}
              aria-selected={i === selected}
              className="flex w-full items-center gap-3 rounded-md px-3 py-2.5 text-left aria-selected:bg-muted hover:bg-muted"
              onClick={() => go(r.href)}
            >
              <span className="min-w-0 flex-1 truncate">{r.name}</span>
              <span className="text-xs text-muted-foreground">{r.group}</span>
              <ArrowUpRight size={14} />
            </button>
          ))}
          {!results.length && (
            <p className="p-6 text-center text-muted-foreground">
              {t(isError ? "dashboard.loadFailed" : "ui.noMatch")}
            </p>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
