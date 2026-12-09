import { useState } from "react";
import { createRoot } from "react-dom/client";
import { PageLayout } from "@/PageLayout";
import { useData, type Pins, type Timeline } from "@/seconds/data";
import { Explorer } from "@/seconds/Explorer";
import { Inventory } from "@/seconds/Inventory";
import "@/seconds/seconds.css";

function App({ inventory }: { inventory: boolean }) {
  const [hash] = useState(() => new URLSearchParams(location.hash.slice(1)));
  const catalog = useData<{ products: string[]; pins: Pins }>(
    "seconds/catalog",
  );
  const products = catalog?.data?.products ?? [];
  const [choice, choose] = useState(hash.get("p") ?? "GC");
  const product = products.includes(choice) ? choice : products[0];
  const data = useData<Timeline>(
    product
      ? "seconds/timeline?" +
          new URLSearchParams({
            product,
            pins:
              product === hash.get("p") && hash.has("pins")
                ? hash.get("pins")!
                : JSON.stringify(catalog!.data!.pins),
          })
      : null,
  );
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
      onChange={(e) => choose(e.target.value)}
    >
      {products.map((p) => (
        <option key={p}>{p}</option>
      ))}
    </select>
  );
  if (data?.data) {
    const Page = inventory ? Inventory : Explorer;
    return (
      <Page
        key={product}
        timeline={data.data}
        product={product}
        productPicker={productPicker}
        navigation={navigation}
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
