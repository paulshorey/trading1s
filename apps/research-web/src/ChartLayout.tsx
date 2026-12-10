import { useId, useState, type ReactNode } from "react";
import { PageMenu } from "@/PageMenu";

type Props = {
  navigation: ReactNode;
  controls: ReactNode;
  options?: ReactNode;
  readout?: ReactNode;
  notice?: ReactNode;
  className: string;
  children: ReactNode;
};

export function ChartLayout({
  navigation,
  controls,
  options,
  readout,
  notice,
  className,
  children,
}: Props) {
  const [collapsed, setCollapsed] = useState(() => {
    const preference = sessionStorage.getItem("trading1s.sidebar");
    return preference === null
      ? window.matchMedia("(max-width: 700px)").matches
      : preference === "collapsed";
  });
  const [prioritizeInputFocus, setPrioritizeInputFocus] = useState(false);
  const sidebarId = useId();
  return (
    <div className="page-layout">
      <aside
        id={sidebarId}
        className="page-sidebar"
        aria-label="Sidebar"
        data-collapsed={collapsed}
        {...(collapsed ? { inert: "" } : {})}
      >
        <div className="sidebar-fixed">
          <div
            className="sidebar-content"
            data-prioritize-focus={prioritizeInputFocus}
            onFocus={() => setPrioritizeInputFocus(true)}
            onKeyDown={() => setPrioritizeInputFocus(true)}
          >
            {options}
          </div>
          <footer className="sidebar-footer">
            <section
              className="sidebar-footer-panel"
              aria-label="Chart readout and notices"
              tabIndex={0}
            >
              {!collapsed && notice && (
                <div className="sidebar-notice">{notice}</div>
              )}
              {readout && <div className="sidebar-readout">{readout}</div>}
            </section>
          </footer>
        </div>
      </aside>
      <main
        className={`page-main ${className}`}
        onPointerMove={
          prioritizeInputFocus
            ? () => setPrioritizeInputFocus(false)
            : undefined
        }
      >
        <div className="page-controls controls">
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
          <PageMenu navigation={navigation} />
          {controls}
        </div>
        {children}
        {collapsed && notice && (
          <section
            className="page-notice"
            aria-label="Chart notices"
            tabIndex={0}
          >
            {notice}
          </section>
        )}
      </main>
    </div>
  );
}
