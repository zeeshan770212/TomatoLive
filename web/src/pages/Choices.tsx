import { useState } from "react";
import { api, type MenuItem, type OptionGroup } from "../api";
import { basePrice } from "../basket";
import { Action, Dialog, Icon, Problem, rupees } from "../ui";

const rule = (g: OptionGroup) =>
  g.min_choices === g.max_choices
    ? `Choose ${g.min_choices}`
    : g.min_choices
      ? `Choose ${g.min_choices} to ${g.max_choices}`
      : g.max_choices < g.options.length
        ? `Optional, up to ${g.max_choices}`
        : "Optional";

/** The customer picks a size and add-ons before a dish goes in the basket. */
export function ChooseDialog({ dish, onClose, onAdd }: { dish: MenuItem; onClose: () => void; onAdd: (options: string[]) => void }) {
  const [chosen, setChosen] = useState<string[]>(() =>
    // The first size is already picked, so one tap is enough for the usual order.
    dish.option_groups.flatMap((g) => (g.min_choices === 1 && g.max_choices === 1 ? g.options.filter((o) => o.is_available).slice(0, 1).map((o) => o.id) : [])),
  );
  const inGroup = (g: OptionGroup) => g.options.filter((o) => chosen.includes(o.id));
  const missing = dish.option_groups.find((g) => inGroup(g).length < g.min_choices);
  const price = dish.option_groups.flatMap(inGroup).reduce((sum, o) => sum + o.price, basePrice(dish));
  return (
    <Dialog title={dish.name} onClose={onClose}>
      {dish.option_groups.map((g, n) => {
        const one = g.min_choices === 1 && g.max_choices === 1;
        const full = inGroup(g).length >= g.max_choices;
        return (
          <fieldset key={n} className="extras">
            <legend>
              {g.name} <small>{rule(g)}</small>
            </legend>
            {g.options.map((o) => {
              const on = chosen.includes(o.id);
              return (
                <label key={o.id} className={o.is_available ? "" : "off"}>
                  <input
                    type={one ? "radio" : "checkbox"}
                    name={`group-${n}`}
                    checked={on}
                    disabled={!o.is_available || (!one && !on && full)}
                    onChange={() => {
                      const others = one ? chosen.filter((c) => !g.options.some((x) => x.id === c)) : chosen.filter((c) => c !== o.id);
                      setChosen(on && !one ? others : [...others, o.id]);
                    }}
                  />
                  <span>{o.name}</span>
                  <span>{o.is_available ? (g.sets_price ? rupees(o.price) : o.price > 0 && `+ ${rupees(o.price)}`) : "Sold out"}</span>
                </label>
              );
            })}
          </fieldset>
        );
      })}
      <button className="primary" disabled={!!missing} onClick={() => onAdd(chosen)}>
        {missing ? `Choose from ${missing.name}` : `Add for ${rupees(price)}`}
      </button>
    </Dialog>
  );
}

type Kind = "size" | "one" | "any" | "own";
type Draft = { key: number; name: string; kind: Kind; min: number; max: number; options: DraftOption[] };
type DraftOption = { key: number; id?: string; name: string; price: string; is_available: boolean };

let keys = 0;
const blank = (): DraftOption => ({ key: ++keys, name: "", price: "", is_available: true });
const newGroup = (kind: Kind, name: string): Draft => ({ key: ++keys, name, kind, min: 0, max: 1, options: [blank(), blank()] });
const toDraft = (g: OptionGroup): Draft => ({
  key: ++keys,
  name: g.name,
  kind: g.sets_price ? "size" : g.min_choices === 1 && g.max_choices === 1 ? "one" : g.min_choices === 0 && g.max_choices === g.options.length ? "any" : "own",
  min: g.min_choices,
  max: g.max_choices,
  options: g.options.map((o) => ({ key: ++keys, id: o.id, name: o.name, price: o.price ? String(o.price) : "", is_available: o.is_available })),
});

/** The restaurant sets a dish's sizes and add-ons. */
export function OptionsDialog({ path, dish, onClose, onSaved }: { path: string; dish: MenuItem; onClose: () => void; onSaved: () => Promise<void> }) {
  const [groups, setGroups] = useState(() => dish.option_groups.map(toDraft));
  const [problem, setProblem] = useState("");
  const edit = (key: number, change: Partial<Draft>) => setGroups(groups.map((g) => (g.key === key ? { ...g, ...change } : g)));
  const editOption = (g: Draft, key: number, change: Partial<DraftOption>) =>
    edit(g.key, { options: g.options.map((o) => (o.key === key ? { ...o, ...change } : o)) });

  const save = async () => {
    setProblem("");
    const body = groups.map((g) => {
      const options = g.options.filter((o) => o.name.trim());
      const [min, max] = g.kind === "one" || g.kind === "size" ? [1, 1] : g.kind === "any" ? [0, options.length] : [g.min, g.max];
      return {
        name: g.name.trim(),
        min_choices: min,
        max_choices: max,
        sets_price: g.kind === "size",
        options: options.map((o) => ({ id: o.id, name: o.name.trim(), price: Number(o.price || 0), is_available: o.is_available })),
      };
    });
    const wrong = body.find((g) => !g.name || !g.options.length);
    if (wrong) return setProblem(wrong.name ? `Add at least one choice to ${wrong.name}.` : "Give every group a name.");
    const unpriced = body.find((g) => g.sets_price && g.options.some((o) => o.price < 1));
    if (unpriced) return setProblem(`Give every choice in ${unpriced.name} its full price.`);
    const odd = body.find((g) => g.min_choices > g.max_choices || g.max_choices > g.options.length);
    if (odd) return setProblem(`${odd.name} has ${odd.options.length} choices, so its limits don't work.`);
    const short = body.find((g) => g.options.filter((o) => o.is_available).length < g.min_choices);
    if (short) return setProblem(`Too few choices are on sale in ${short.name}. Mark the whole dish sold out instead.`);
    await api("RESTAURANT", `${path}/${dish.id}/options`, { method: "PUT", body: { groups: body } });
    await onSaved();
    onClose();
  };

  const sized = groups.some((g) => g.kind === "size");
  return (
    <Dialog title={`Choices for ${dish.name}`} onClose={onClose}>
      <p className="soft">
        {sized
          ? "Each size has its own full price. Add-ons cost extra on top of it."
          : `The dish costs ${rupees(dish.price)}. Add sizes if half, single, or full plates have their own prices. Add-ons cost extra on top.`}
      </p>
      {groups.map((g) => (
        <section key={g.key} className="group-edit">
          <div className="row">
            <input aria-label="Group name" placeholder="Size, Extras…" value={g.name} maxLength={100} onChange={(e) => edit(g.key, { name: e.target.value })} />
            <select aria-label="How many can customers choose?" value={g.kind} onChange={(e) => edit(g.key, { kind: e.target.value as Kind })}>
              {(!sized || g.kind === "size") && <option value="size">Sizes, each with a full price</option>}
              <option value="one">Must choose one, extra cost</option>
              <option value="any">Can choose any, extra cost</option>
              <option value="own">Set limits, extra cost</option>
            </select>
            <button type="button" className="quiet danger" onClick={() => setGroups(groups.filter((x) => x !== g))}>
              Remove
            </button>
          </div>
          {g.kind === "own" && (
            <div className="row">
              <label>
                At least
                <input type="number" min={0} max={30} value={g.min} onChange={(e) => edit(g.key, { min: Math.trunc(+e.target.value) })} />
              </label>
              <label>
                At most
                <input type="number" min={1} max={30} value={g.max} onChange={(e) => edit(g.key, { max: Math.trunc(+e.target.value) })} />
              </label>
            </div>
          )}
          <ul>
            {g.options.map((o) => (
              <li key={o.key}>
                <input aria-label="Choice" placeholder="Choice" value={o.name} maxLength={100} onChange={(e) => editOption(g, o.key, { name: e.target.value })} />
                <input aria-label={`${g.kind === "size" ? "Full" : "Extra"} price of ${o.name || "this choice"} in rupees`} type="number" inputMode="decimal" min={0} step="0.01" placeholder={g.kind === "size" ? "₹ price" : "+ ₹0"} value={o.price} onChange={(e) => editOption(g, o.key, { price: e.target.value })} />
                <label className="switch">
                  <input type="checkbox" role="switch" checked={o.is_available} onChange={(e) => editOption(g, o.key, { is_available: e.target.checked })} />
                  {o.is_available ? "On sale" : "Sold out"}
                </label>
                <button type="button" className="quiet" aria-label={`Remove ${o.name || "this choice"}`} onClick={() => edit(g.key, { options: g.options.filter((x) => x !== o) })}>
                  <Icon name="close" size={18} />
                </button>
              </li>
            ))}
          </ul>
          <button type="button" className="secondary" disabled={g.options.length >= 30} onClick={() => edit(g.key, { options: [...g.options, blank()] })}>
            Add a choice
          </button>
        </section>
      ))}
      {groups.length < 10 && (
        <div className="row">
          {!sized && (
            <button type="button" className="secondary" onClick={() => setGroups([...groups, newGroup("size", "Size")])}>
              Add sizes
            </button>
          )}
          <button type="button" className="secondary" onClick={() => setGroups([...groups, newGroup("any", "Add-ons")])}>
            Add add-ons
          </button>
        </div>
      )}
      <Problem>{problem}</Problem>
      <Action run={save}>Save choices</Action>
    </Dialog>
  );
}
