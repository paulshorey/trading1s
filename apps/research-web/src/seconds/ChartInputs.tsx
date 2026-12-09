import {
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type DragEvent,
} from "react";

type Feature = { description: string };
type DropTarget = { name: string; after: boolean };

const MIN_SPLIT = 18;
const MAX_SPLIT = 72;
const DEFAULT_SPLIT = 42;

function splitWithinBounds(value: number) {
  return Math.max(MIN_SPLIT, Math.min(MAX_SPLIT, Math.round(value)));
}

function dropTarget(event: DragEvent<HTMLDivElement>): DropTarget | undefined {
  const { currentTarget, target, clientY } = event;
  const hit = target instanceof Element ? target.closest("[data-input]") : null;
  const first = currentTarget.firstElementChild;
  const above = first && clientY < first.getBoundingClientRect().top;
  const row = hit ?? (above ? first : currentTarget.lastElementChild);
  if (!(row instanceof HTMLElement) || !row.dataset.input) return;
  const { top, height } = row.getBoundingClientRect();
  return { name: row.dataset.input, after: clientY >= top + height / 2 };
}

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
  const selectedPane = useRef<HTMLElement>(null);
  const resize = useRef<{ y: number; split: number; height: number }>();
  const [split, setSplit] = useState(DEFAULT_SPLIT);
  const [filter, setFilter] = useState("");
  const [dragged, setDragged] = useState<string>();
  const [target, setTarget] = useState<DropTarget>();
  const [announcement, setAnnouncement] = useState("");
  const keyboardHandle = useRef<HTMLButtonElement | null>(null);

  useLayoutEffect(() => {
    const handle = keyboardHandle.current;
    if (!handle) return;
    keyboardHandle.current = null;
    handle.focus({ preventScroll: true });
    handle.scrollIntoView({ block: "nearest" });
  }, [selected]);

  function clearDrag() {
    setDragged(undefined);
    setTarget(undefined);
  }

  function orderAfterMove(name: string, destination: DropTarget) {
    const order = selected.filter((item) => item !== name);
    const index = order.indexOf(destination.name);
    if (index === -1) return;
    const next = index + Number(destination.after);
    if (selected[next] === name) return;
    order.splice(next, 0, name);
    return { order, next };
  }

  function move(name: string, destination: DropTarget) {
    const move = orderAfterMove(name, destination);
    if (!move) return;
    const { order, next } = move;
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
    <div
      className="input-picker"
      style={{ "--selected-share": split / 100 } as CSSProperties}
    >
      <section
        ref={selectedPane}
        id="selected-inputs"
        className="selected-inputs"
        aria-labelledby="selected-input-heading"
      >
        <h2 id="selected-input-heading">Selected inputs ({selected.length})</h2>
        <div
          className="input-checks selected-checks"
          onDragOver={(event) => {
            if (!dragged) return;
            const destination = dropTarget(event);
            if (!destination || !orderAfterMove(dragged, destination)) {
              setTarget(undefined);
              return;
            }
            event.preventDefault();
            event.dataTransfer.dropEffect = "move";
            if (
              target?.name !== destination.name ||
              target.after !== destination.after
            )
              setTarget(destination);
          }}
          onDragLeave={(event) => {
            if (
              !(event.relatedTarget instanceof Node) ||
              !event.currentTarget.contains(event.relatedTarget)
            )
              setTarget(undefined);
          }}
          onDrop={(event) => {
            if (!dragged) return;
            event.preventDefault();
            const destination = dropTarget(event);
            if (destination) move(dragged, destination);
            clearDrag();
          }}
        >
          {selected.length === 0 && (
            <p className="input-empty">No inputs selected</p>
          )}
          {selected.map((name, index) => (
            <div
              key={name}
              className="selected-input"
              data-input={name}
              data-drop={
                target?.name === name
                  ? target.after
                    ? "after"
                    : "before"
                  : undefined
              }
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
                  if (!neighbor) return;
                  keyboardHandle.current = event.currentTarget;
                  move(name, { name: neighbor, after });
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
      <div
        className="input-divider"
        role="separator"
        tabIndex={0}
        aria-label="Resize selected inputs"
        aria-orientation="horizontal"
        aria-controls="selected-inputs"
        aria-valuemin={MIN_SPLIT}
        aria-valuemax={MAX_SPLIT}
        aria-valuenow={split}
        aria-valuetext={`${split}% of adjustable space for selected inputs`}
        onPointerDown={(event) => {
          const pane = selectedPane.current;
          if (event.button !== 0 || !event.isPrimary || !pane) return;
          // The measured row includes its minimum and its share of the adjustable space.
          const minimum = Number.parseFloat(getComputedStyle(pane).minHeight);
          const height =
            (pane.getBoundingClientRect().height - minimum) / (split / 100);
          if (!(height > 0)) return;
          resize.current = {
            y: event.clientY,
            split,
            height,
          };
          event.currentTarget.setPointerCapture(event.pointerId);
        }}
        onPointerMove={(event) => {
          const start = resize.current;
          if (!start || !event.currentTarget.hasPointerCapture(event.pointerId))
            return;
          setSplit(
            splitWithinBounds(
              start.split + ((event.clientY - start.y) * 100) / start.height,
            ),
          );
        }}
        onLostPointerCapture={() => {
          resize.current = undefined;
        }}
        onKeyDown={(event) => {
          switch (event.key) {
            case "ArrowUp":
              setSplit((value) => splitWithinBounds(value - 4));
              break;
            case "ArrowDown":
              setSplit((value) => splitWithinBounds(value + 4));
              break;
            case "Home":
              setSplit(MIN_SPLIT);
              break;
            case "End":
              setSplit(MAX_SPLIT);
              break;
            default:
              return;
          }
          event.preventDefault();
        }}
      >
        <span aria-hidden="true" />
      </div>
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
