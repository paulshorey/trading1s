import { useState } from "react";

type Feature = { description: string };
type DropTarget = { name: string; after: boolean };

export function ChartInputs({
  features,
  selected,
  onToggle,
  onReorder,
}: {
  features: Record<string, Feature>;
  selected: string[];
  onToggle: (name: string) => void;
  onReorder: (order: string[]) => void;
}) {
  const [filter, setFilter] = useState("");
  const [dragged, setDragged] = useState<string>();
  const [target, setTarget] = useState<DropTarget>();
  const [announcement, setAnnouncement] = useState("");

  function clearDrag() {
    setDragged(undefined);
    setTarget(undefined);
  }

  function move(name: string, destination: DropTarget) {
    if (name === destination.name) return;
    const order = selected.filter((item) => item !== name);
    const index = order.indexOf(destination.name);
    if (index === -1) return;
    const next = index + Number(destination.after);
    order.splice(next, 0, name);
    if (selected[next] === name) return;
    onReorder(order);
    setAnnouncement(`${name} moved to position ${next + 1} of ${order.length}`);
  }

  function checkbox(name: string, checked: boolean) {
    return (
      <label title={features[name].description}>
        <input
          type="checkbox"
          checked={checked}
          disabled={!checked && selected.length >= 24}
          onChange={() => onToggle(name)}
        />
        <span>{name}</span>
      </label>
    );
  }

  const query = filter.trim().toLowerCase();
  return (
    <div className="input-picker">
      <section
        className="selected-inputs"
        aria-labelledby="selected-input-heading"
      >
        <h2 id="selected-input-heading">Selected inputs ({selected.length})</h2>
        <div className="input-checks selected-checks">
          {selected.length === 0 && (
            <p className="input-empty">No inputs selected</p>
          )}
          {selected.map((name, index) => (
            <div
              key={name}
              className="selected-input"
              data-drop={
                target?.name === name
                  ? target.after
                    ? "after"
                    : "before"
                  : undefined
              }
              onDragOver={(event) => {
                if (!dragged) return;
                event.preventDefault();
                event.dataTransfer.dropEffect = "move";
                if (dragged === name) {
                  setTarget(undefined);
                  return;
                }
                const { top, height } =
                  event.currentTarget.getBoundingClientRect();
                const after = event.clientY >= top + height / 2;
                if (target?.name !== name || target.after !== after)
                  setTarget({ name, after });
              }}
              onDragLeave={(event) => {
                if (
                  !(event.relatedTarget instanceof Node) ||
                  !event.currentTarget.contains(event.relatedTarget)
                )
                  setTarget((value) =>
                    value?.name === name ? undefined : value,
                  );
              }}
              onDrop={(event) => {
                if (!dragged) return;
                event.preventDefault();
                const { top, height } =
                  event.currentTarget.getBoundingClientRect();
                move(dragged, {
                  name,
                  after: event.clientY >= top + height / 2,
                });
                clearDrag();
              }}
            >
              {checkbox(name, true)}
              <button
                type="button"
                className="input-drag-handle"
                draggable
                aria-label={`Reorder ${name}`}
                title="Drag to reorder or use the Up and Down arrow keys"
                onDragStart={(event) => {
                  event.dataTransfer.effectAllowed = "move";
                  event.dataTransfer.setData("text/plain", name);
                  setDragged(name);
                }}
                onDragEnd={clearDrag}
                onKeyDown={(event) => {
                  if (event.key !== "ArrowUp" && event.key !== "ArrowDown")
                    return;
                  event.preventDefault();
                  const after = event.key === "ArrowDown";
                  const neighbor = selected[index + (after ? 1 : -1)];
                  if (neighbor) move(name, { name: neighbor, after });
                }}
              >
                <span aria-hidden="true" />
              </button>
            </div>
          ))}
        </div>
        <div className="input-announcement" role="status">
          {announcement}
        </div>
      </section>
      <section className="all-inputs" aria-labelledby="all-input-heading">
        <h2 id="all-input-heading">All inputs</h2>
        <input
          type="search"
          aria-label="Filter inputs"
          placeholder="Find an input"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
        />
        <div className="input-checks">
          {Object.entries(features)
            .filter(([name, feature]) =>
              `${name} ${feature.description}`.toLowerCase().includes(query),
            )
            .map(([name]) => (
              <div key={name}>{checkbox(name, selected.includes(name))}</div>
            ))}
        </div>
      </section>
    </div>
  );
}
