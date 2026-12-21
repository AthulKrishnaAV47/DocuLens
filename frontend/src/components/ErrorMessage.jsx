import React from "react";
import { AlertCircle, CheckCircle2, X } from "lucide-react";

export default function ErrorMessage({ message, variant = "error", onDismiss }) {
  if (!message) return null;

  const isSuccess = variant === "success";
  return (
    <div
      className={`alert ${isSuccess ? "alert-success" : "alert-error"}`}
      role={isSuccess ? "status" : "alert"}
    >
      <div className="alert-left">
        {isSuccess ? <CheckCircle2 size={18} /> : <AlertCircle size={18} />}
        <span>{message}</span>
      </div>
      {onDismiss && (
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          onClick={onDismiss}
          aria-label="Dismiss notification"
        >
          <X size={15} />
        </button>
      )}
    </div>
  );
}
