import { CircleAlert } from "lucide-react";

/** Centered frame shared by the sign-in and first-run setup screens. */
export function AuthShell({
  title,
  description,
  error,
  children,
}: {
  title: string;
  description: string;
  error?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="sign-in">
      <div className="page-enter sign-in-card">
        <div className="mb-7">
          <div className="mb-8 flex items-center gap-2.5">
            <img src="/favicon.svg" width="28" height="28" alt="" />
            <span className="brand-word">SSL Sync</span>
          </div>
          <h1 className="text-[22px] font-semibold">{title}</h1>
          <p className="mt-2 text-sm text-muted-foreground">{description}</p>
        </div>
        <div>
          {error ? (
            <div role="alert" className="mb-4 flex items-start gap-2 rounded-lg bg-destructive/10 px-3 py-2.5 text-sm text-destructive animate-in fade-in-0 slide-in-from-top-1 duration-200">
              <CircleAlert className="mt-0.5 size-4 shrink-0" />
              <span>{error}</span>
            </div>
          ) : null}
          {children}
        </div>
      </div>
    </div>
  );
}
