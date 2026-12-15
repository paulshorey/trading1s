import { useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { PageLayout } from "@/PageLayout";
import {
  newAnnotationId,
  parseExplorerHash,
  useData,
  type Pins,
  type Timeline,
} from "@/seconds/data";
import { Explorer } from "@/seconds/Explorer";
import { Inventory } from "@/seconds/Inventory";
import "@/seconds/seconds.css";

function App({ inventory }: { inventory: boolean }) {
  const [nav, setNav] = useState<{
    hash: URLSearchParams;
    key: number;
    drawer: "snapshot" | "casebook" | null;
  }>(() => ({
    hash: parseExplorerHash(location.hash),
    key: 0,
    drawer: null,
  }));
  // Own casebook write serialization, error reporting, and list invalidation above the keyed
  // Explorer so closing Tags or remounting Explorer cannot overlap writes or lose failures/reloads.
  const [annVersion, setAnnVersion] = useState(0);
  const [annWriteBusy, setAnnWriteBusy] = useState(false);
  const [annWriteError, setAnnWriteError] = useState<string | null>(null);
  const annWriteLockRef = useRef(false);
  const pendingSaveIdsRef = useRef<
    Map<string, { id: string; unresolved: boolean }>
  >(new Map());

  function getPendingSaveId(draftKey: string): string {
    const map = pendingSaveIdsRef.current;
    const existing = map.get(draftKey);
    if (existing) return existing.id;
    const id = newAnnotationId();
    map.set(draftKey, { id, unresolved: false });
    return id;
  }

  function markPendingSaveUnresolved(draftKey: string) {
    const entry = pendingSaveIdsRef.current.get(draftKey);
    if (entry) entry.unresolved = true;
  }

  function clearPendingSaveId(draftKey: string, force = true) {
    const entry = pendingSaveIdsRef.current.get(draftKey);
    if (!entry) return;
    if (force || !entry.unresolved) {
      pendingSaveIdsRef.current.delete(draftKey);
    }
  }

  function clearPendingSaveById(
    annotationId: string,
  ): [string, { id: string; unresolved: boolean }][] {
    const map = pendingSaveIdsRef.current;
    const removed: [string, { id: string; unresolved: boolean }][] = [];
    for (const [key, entry] of map.entries()) {
      if (entry.id === annotationId) {
        removed.push([key, entry]);
        map.delete(key);
      }
    }
    return removed;
  }

  function restorePendingSaves(
    entries: [string, { id: string; unresolved: boolean }][],
  ) {
    const map = pendingSaveIdsRef.current;
    for (const [key, entry] of entries) {
      if (!map.has(key)) map.set(key, entry);
    }
  }

  async function runAnnotationWrite<T>(fn: () => Promise<T>): Promise<T> {
    if (annWriteLockRef.current) {
      throw new Error("A casebook write is already in progress.");
    }
    annWriteLockRef.current = true;
    setAnnWriteBusy(true);
    setAnnWriteError(null);
    try {
      return await fn();
    } catch (err) {
      setAnnWriteError(String(err));
      throw err;
    } finally {
      annWriteLockRef.current = false;
      setAnnWriteBusy(false);
      // Always refresh after any attempted write (even on error/timeout/404) so a committed
      // append or delete whose response was lost reconciles immediately against server state.
      setAnnVersion((v) => v + 1);
    }
  }
  const catalog = useData<{ products: string[]; pins: Pins }>(
    "seconds/catalog",
  );
  const products = catalog?.data?.products ?? [];
  const [choice, choose] = useState(() => nav.hash.get("p") ?? "GC");
  const product = products.includes(choice) ? choice : products[0];
  const requestedPins =
    product && catalog?.data
      ? product === nav.hash.get("p") && nav.hash.has("pins")
        ? nav.hash.get("pins")!
        : JSON.stringify(catalog.data.pins)
      : null;
  const data = useData<Timeline>(
    product && requestedPins
      ? "seconds/timeline?" +
          new URLSearchParams({
            product,
            pins: requestedPins,
          })
      : null,
  );

  const applyExplorerHash = useCallback(
    (
      nextHash: URLSearchParams,
      keepDrawer: "snapshot" | "casebook" | null = null,
    ) => {
      const nextProduct = nextHash.get("p");
      if (nextProduct) choose(nextProduct);
      setNav((prev) => ({
        hash: nextHash,
        key: prev.key + 1,
        drawer: keepDrawer,
      }));
    },
    [],
  );

  function openExplorerUrl(
    explorerUrl: string,
    keepDrawer: "snapshot" | "casebook" | null = null,
  ) {
    const nextHash = parseExplorerHash(explorerUrl);
    history.replaceState(null, "", "#" + nextHash.toString());
    applyExplorerHash(nextHash, keepDrawer);
  }

  useEffect(() => {
    const onHashChange = () => {
      applyExplorerHash(parseExplorerHash(location.hash), null);
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, [applyExplorerHash]);

  const navigation = (
    <>
      <a className="site-brand" href="/">
        Trading1s
      </a>
      <a
        href={"/signals/" + location.hash}
        onClick={(e) => (e.currentTarget.hash = location.hash)}
        aria-current={!inventory ? "page" : undefined}
      >
        Explorer
      </a>
      <a
        href={"/inventory/" + location.hash}
        onClick={(e) => (e.currentTarget.hash = location.hash)}
        aria-current={inventory ? "page" : undefined}
      >
        Inventory
      </a>
    </>
  );
  const productPicker = (
    <select
      aria-label="Product"
      value={product ?? ""}
      onChange={(e) => {
        choose(e.target.value);
        setNav((prev) => ({
          hash: new URLSearchParams(),
          key: prev.key + 1,
          drawer: null,
        }));
      }}
    >
      {products.map((p) => (
        <option key={p}>{p}</option>
      ))}
    </select>
  );
  if (data?.data) {
    if (inventory) {
      return (
        <Inventory
          key={`${product}:${requestedPins}:${nav.key}`}
          timeline={data.data}
          product={product}
          productPicker={productPicker}
          navigation={navigation}
        />
      );
    }
    return (
      <Explorer
        key={`${product}:${requestedPins}:${nav.key}`}
        timeline={data.data}
        product={product}
        productPicker={productPicker}
        navigation={navigation}
        initialHash={nav.hash}
        initialDrawer={nav.drawer}
        onOpenUrl={openExplorerUrl}
        annVersion={annVersion}
        annWriteBusy={annWriteBusy}
        annWriteError={annWriteError}
        onClearWriteError={() => setAnnWriteError(null)}
        onReloadAnnotations={() => setAnnVersion((v) => v + 1)}
        onAnnotationWrite={runAnnotationWrite}
        getPendingSaveId={getPendingSaveId}
        markPendingSaveUnresolved={markPendingSaveUnresolved}
        clearPendingSaveId={clearPendingSaveId}
        clearPendingSaveById={clearPendingSaveById}
        restorePendingSaves={restorePendingSaves}
      />
    );
  }
  const error = catalog?.error ?? data?.error;
  return (
    <PageLayout
      navigation={navigation}
      notice={
        <p role={error ? "alert" : "status"}>
          {error ??
            (catalog?.data && !products.length
              ? "No published one-second datasets. Build one with research seconds."
              : "Loading decision data…")}
        </p>
      }
    >
      {product && <div className="inventory-main">{productPicker}</div>}
    </PageLayout>
  );
}

export function mount(inventory: boolean) {
  createRoot(document.getElementById("root")!).render(
    <App inventory={inventory} />,
  );
}
