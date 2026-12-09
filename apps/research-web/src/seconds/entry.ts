const inventory = location.pathname.startsWith("/inventory");
if (new URLSearchParams(location.search).get("archive") === "1") {
  if (inventory) void import("@/inventory/Inventory");
  else if (location.pathname.startsWith("/panel")) void import("@/panel/Panel");
  else void import("@/signals/Signals");
} else {
  void import("@/seconds/App").then(({ mount }) => mount(inventory));
}
