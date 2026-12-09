import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import "@/layout.css";

export function PageMenu({ navigation }: { navigation: ReactNode }) {
  const [menuOpen, setMenuOpen] = useState(false);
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
  );
}
