// All three routes default to the one-second explorer. The archive flag opens historical studies.
if (new URLSearchParams(location.search).get("archive") === "1") {
  if (location.pathname.startsWith("/inventory"))
    void import("@/inventory/Inventory");
  else if (location.pathname.startsWith("/panel")) void import("@/panel/Panel");
  else void import("@/signals/Signals");
} else void import("@/seconds/Explorer");
