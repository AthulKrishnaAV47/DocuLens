import React, { useEffect } from "react";
import {
  History,
  LayoutDashboard,
  PanelLeftClose,
  PanelLeftOpen,
  ScanLine,
  Settings,
} from "lucide-react";

const NAV_ITEMS = [
  { id: "dashboard", label: "Dashboard", icon: LayoutDashboard },
  { id: "workspace", label: "Image Workspace", icon: ScanLine },
  { id: "history", label: "Processing History", icon: History },
  { id: "settings", label: "Settings", icon: Settings },
];

function Sidebar({
  activeView,
  collapsed,
  mobileOpen,
  isProcessing,
  hasActiveJob,
  historyCount = 0,
  onNavigate,
  onToggleCollapse,
  onCloseMobile,
}) {
  const handleSelect = (viewId) => {
    onNavigate(viewId);
    onCloseMobile?.();
  };

  useEffect(() => {
    if (!mobileOpen) return undefined;
    const onKeyDown = (e) => {
      if (e.key === "Escape") onCloseMobile?.();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [mobileOpen, onCloseMobile]);

  return (
    <>
      <div
        className={`sidebar-backdrop ${mobileOpen ? "visible" : ""}`}
        onClick={onCloseMobile}
        aria-hidden="true"
      />
      <aside
        id="primary-sidebar"
        className={`sidebar ${collapsed ? "collapsed" : ""} ${
          mobileOpen ? "mobile-open" : ""
        }`}
        aria-label="Primary navigation"
      >
        <nav className="sidebar-nav">
          <div className="sidebar-group-label">Navigation</div>
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive = activeView === item.id;
            return (
              <button
                key={item.id}
                type="button"
                className={`nav-item ${isActive ? "active" : ""}`}
                aria-current={isActive ? "page" : undefined}
                title={collapsed ? item.label : undefined}
                onClick={() => handleSelect(item.id)}
              >
                <span className="nav-item-icon" aria-hidden="true">
                  <Icon size={18} />
                </span>
                <span className="nav-item-label">{item.label}</span>

                {item.id === "workspace" && (isProcessing || hasActiveJob) && (
                  <span
                    className="nav-live-dot"
                    title={isProcessing ? "Processing in progress" : "Active document"}
                  />
                )}

                {item.id === "history" && historyCount > 0 && (
                  <span className="nav-item-badge">{historyCount}</span>
                )}
              </button>
            );
          })}
        </nav>

        <div className="sidebar-footer">
          <button
            type="button"
            className="sidebar-collapse-btn"
            onClick={onToggleCollapse}
            aria-expanded={!collapsed}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            {collapsed ? <PanelLeftOpen size={17} /> : <PanelLeftClose size={17} />}
            <span>Collapse sidebar</span>
          </button>
        </div>
      </aside>
    </>
  );
}

export default React.memo(Sidebar);
