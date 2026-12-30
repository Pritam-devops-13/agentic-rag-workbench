import { AlertCircle, CheckCircle2, Info, X } from "lucide-react";

export function Notice({
  tone,
  children,
  onDismiss
}: {
  /** "info" is for something the person should know that is neither a success nor a failure (for example, nothing needed doing). */
  tone: "success" | "error" | "info";
  children: string;
  onDismiss?: () => void;
}) {
  const Icon = tone === "success" ? CheckCircle2 : tone === "info" ? Info : AlertCircle;
  return (
    <div className={`notice notice--${tone}`} role={tone === "error" ? "alert" : "status"}>
      <Icon size={18} aria-hidden="true" />
      <span>{children}</span>
      {onDismiss && (
        <button className="icon-button" onClick={onDismiss} aria-label="Dismiss notification">
          <X size={16} />
        </button>
      )}
    </div>
  );
}
