// The explorer and inventory share the one-second client. The archive flag loads an earlier screen.
if (new URLSearchParams(location.search).get("archive") === "1") {
  if (location.pathname.startsWith("/inventory"))
    void import("@/inventory/Inventory");
  else if (location.pathname.startsWith("/panel")) void import("@/panel/Panel");
  else void import("@/signals/Signals");
} else void import("@/seconds/Explorer");
