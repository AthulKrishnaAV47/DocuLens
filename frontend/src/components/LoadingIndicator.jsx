import React from "react";
import { Loader2 } from "lucide-react";

export default function LoadingIndicator({ message = "Processing…", size = 18 }) {
  return (
    <div className="loading-inline" role="status" aria-live="polite">
      <Loader2 size={size} className="spin" />
      <span>{message}</span>
    </div>
  );
}
