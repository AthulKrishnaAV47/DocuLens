import React from "react";
import { LogOut, Menu, Monitor, Moon, Plus, ScanLine, Settings, Sun } from "lucide-react";

const THEME_CYCLE = { light: "dark", dark: "system", system: "light" };
const THEME_META = {
  light: { label: "Light theme (switch to Dark)", Icon: Sun },
  dark: { label: "Dark theme (switch to System)", Icon: Moon },
  system: { label: "System theme (switch to Light)", Icon: Monitor },
};

function getInitials(user) {
  const src = (user?.name || user?.email || "U").trim();
  const parts = src.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) {
    return (parts[0][0] + parts[1][0]).toUpperCase();
  }
  return src.slice(0, 2).toUpperCase();
}

function Navbar({
  activeView,
  mobileMenuOpen = false,
  user = null,
  loggingOut = false,
  theme = "light",
  onThemeChange,
  onNavigate,
  onNewImage,
  onToggleMobileMenu,
  onLogout,
}) {
  const themeMeta = THEME_META[theme] || THEME_META.light;
  const ThemeIcon = themeMeta.Icon;
  return (
    <header className="navbar">
      <div className="navbar-left">
        <button
          type="button"
          className="btn btn-ghost btn-icon btn-sm mobile-menu-btn"
          onClick={onToggleMobileMenu}
          aria-label="Toggle navigation menu"
          aria-expanded={mobileMenuOpen}
          aria-controls="primary-sidebar"
        >
          <Menu size={18} />
        </button>

        <button
          type="button"
          className="brand-link"
          onClick={() => onNavigate("dashboard")}
          aria-label="DocuLens Home"
        >
          <span className="brand-mark" aria-hidden="true">
            <ScanLine size={17} />
          </span>
          <span className="brand-text">
            <span className="brand-name">DocuLens</span>
            <span className="brand-tagline">Document Scanner &amp; Enhancer</span>
          </span>
        </button>
      </div>

      <div className="navbar-right">
        <button
          type="button"
          className="btn btn-primary btn-sm navbar-new-btn"
          onClick={onNewImage}
          aria-label="Start new scan"
        >
          <Plus size={15} aria-hidden="true" />
          <span className="btn-label-long">New Scan</span>
          <span className="btn-label-short" aria-hidden="true">
            Scan
          </span>
        </button>

        {onThemeChange && (
          <button
            type="button"
            className="btn btn-ghost btn-icon btn-sm"
            onClick={() => onThemeChange(THEME_CYCLE[theme] || "dark")}
            aria-label={themeMeta.label}
            title={themeMeta.label}
          >
            <ThemeIcon size={16} aria-hidden="true" />
          </button>
        )}

        <button
          type="button"
          className={`btn btn-icon btn-sm ${
            activeView === "settings" ? "btn-secondary" : "btn-ghost"
          }`}
          onClick={() => onNavigate("settings")}
          aria-label="Open Settings"
          title="Settings"
        >
          <Settings size={16} aria-hidden="true" />
        </button>

        {user && (
          <div className="navbar-user-chip" title={user.email || user.name}>
            {user.picture ? (
              <img
                src={user.picture}
                alt={user.name || "Account avatar"}
                className="navbar-user-avatar"
                referrerPolicy="no-referrer"
              />
            ) : (
              <span className="navbar-user-initials" aria-hidden="true">
                {getInitials(user)}
              </span>
            )}
            <span className="navbar-user-name">{user.name || user.email}</span>
          </div>
        )}

        {user && onLogout && (
          <button
            type="button"
            className="btn btn-ghost btn-sm navbar-logout-btn"
            disabled={loggingOut}
            onClick={onLogout}
            aria-label="Sign out"
            title="Sign out"
          >
            <LogOut size={15} aria-hidden="true" />
            <span className="navbar-logout-label">
              {loggingOut ? "Signing out…" : "Sign out"}
            </span>
          </button>
        )}
      </div>
    </header>
  );
}

export default React.memo(Navbar);
