import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import "@/layout.css";

type Props = {
  navigation: ReactNode;
  options?: ReactNode;
  readout?: ReactNode;
  notice?: ReactNode;
  className?: string;
  children?: ReactNode;
};

export function PageLayout({
  navigation,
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

  return (
    <div className="page-layout">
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
            if (event.target instanceof Element && event.target.closest("a"))
              setMenuOpen(false);
          }}
        >
          {menuOpen && navigation}
        </nav>
      </div>
      <aside
        className="page-sidebar"
        aria-label="Sidebar"
        data-collapsed={collapsed}
      >
        <div className="sidebar-fixed">
          <div className="sidebar-toggle-row">
            <button
              type="button"
              className="sidebar-toggle"
              aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
              aria-expanded={!collapsed}
              aria-controls={sidebarId}
              onClick={() => {
                sessionStorage.setItem(
                  "trading1s.sidebar",
                  collapsed ? "expanded" : "collapsed",
                );
                setCollapsed(!collapsed);
              }}
            >
              <span aria-hidden="true">{collapsed ? "›" : "‹"}</span>
            </button>
          </div>
          <div
            id={sidebarId}
            className="sidebar-content"
            {...(collapsed ? { inert: "" } : {})}
          >
            <nav className="site-navigation" aria-label="Sidebar navigation">
              {navigation}
            </nav>
            {options}
            {readout && <div className="sidebar-readout">{readout}</div>}
          </div>
          {notice && (
            <div
              className="sidebar-notice"
              {...(collapsed ? { inert: "" } : {})}
            >
              {notice}
            </div>
          )}
        </div>
      </aside>
      <main className={`page-main ${className}`}>{children}</main>
    </div>
  );
}
