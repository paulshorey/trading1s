import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import "@/layout.css";

type Props = {
  navigation: ReactNode;
  controls?: ReactNode;
  options?: ReactNode;
  readout?: ReactNode;
  notice?: ReactNode;
  className?: string;
  children?: ReactNode;
};

export function PageLayout({
  navigation,
  controls,
  options,
  readout,
  notice,
  className = "",
  children,
}: Props) {
  const [collapsed, setCollapsed] = useState(() => {
    const preference = sessionStorage.getItem("trading1s.sidebar");
    return preference === null
      ? window.matchMedia("(max-width: 700px)").matches
      : preference === "collapsed";
  });
  const [menuOpen, setMenuOpen] = useState(false);
  const sidebarId = useId();
  const menuId = useId();
  const menu = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!menuOpen) return;
    const closeOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !menu.current?.contains(event.target))
        setMenuOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setMenuOpen(false);
        trigger.current?.focus();
      }
    };
    document.addEventListener("pointerdown", closeOutside);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", closeOutside);
      document.removeEventListener("keydown", escape);
    };
  }, [menuOpen]);

  const hasSidebar = Boolean(controls || options || readout);
  const sidebarOpen = hasSidebar && !collapsed;
  return (
    <div className="page-layout">
      <main className={`page-main ${className}`}>
        <div className="page-controls">
          <div
            ref={menu}
            className="site-menu"
            onBlur={(event) => {
              if (
                event.relatedTarget instanceof Node &&
                !event.currentTarget.contains(event.relatedTarget)
              )
                setMenuOpen(false);
            }}
          >
            <button
              ref={trigger}
              type="button"
              aria-label="Menu"
              aria-expanded={menuOpen}
              aria-controls={menuId}
              onClick={() => setMenuOpen((value) => !value)}
            >
              <span className="hamburger" aria-hidden="true" />
            </button>
            <nav
              id={menuId}
              className="site-navigation menu-panel"
              aria-label="Page navigation"
              hidden={!menuOpen}
              onClick={(event) => {
                if (
                  event.target instanceof Element &&
                  event.target.closest("a")
                )
                  setMenuOpen(false);
              }}
            >
              {menuOpen && navigation}
            </nav>
          </div>
          {controls}
          {hasSidebar && (
            <button
              type="button"
              className="sidebar-toggle"
              aria-label={sidebarOpen ? "Collapse sidebar" : "Expand sidebar"}
              aria-expanded={sidebarOpen}
              aria-controls={sidebarId}
              onClick={() => {
                sessionStorage.setItem(
                  "trading1s.sidebar",
                  sidebarOpen ? "collapsed" : "expanded",
                );
                setCollapsed(sidebarOpen);
              }}
            >
              <span aria-hidden="true">{sidebarOpen ? "›" : "‹"}</span>
            </button>
          )}
        </div>
        {children}
        {!sidebarOpen && notice && <div className="page-notice">{notice}</div>}
      </main>
      {hasSidebar && (
        <aside
          id={sidebarId}
          className="page-sidebar"
          aria-label="Sidebar"
          data-collapsed={!sidebarOpen}
          {...(!sidebarOpen ? { inert: "" } : {})}
        >
          <div className="sidebar-fixed">
            <div className="sidebar-content">
              {options}
              {readout && <div className="sidebar-readout">{readout}</div>}
            </div>
            {sidebarOpen && notice && (
              <div className="sidebar-notice">{notice}</div>
            )}
          </div>
        </aside>
      )}
    </div>
  );
}
