// Builds the OpenUI library from the registry manifest the server sends (role-filtered).
// The manifest is the single source of truth: prop order = positional argument order in Lang.
import { createLibrary, defineComponent } from "@openuidev/react-lang";
import { z } from "zod/v4";

// `refs` are the library refs a children or part prop may hold: the Stack holds any component, a board container only what its descriptor's `holds` names (#362).
function schemaFor(prop, refs) {
  let schema;
  switch (prop.type) {
    case "text":
    case "fact_ref":
    case "dataset_ref":
    case "field_ref":
      schema = z.string();
      break;
    case "enum":
      schema = z.enum(prop.values);
      break;
    case "fact_ref_list":
    case "field_ref_list":
      schema = z.array(z.string());
      break;
    case "children":
      schema = z.array(refs.length === 0 ? z.never() : refs.length === 1 ? refs[0] : z.union(refs));
      break;
    case "part":
      schema = refs.length === 0 ? z.never() : refs.length === 1 ? refs[0] : z.union(refs);
      break;
    default:
      throw new Error(`unknown prop type ${prop.type}`);
  }
  schema = schema.describe(prop.description || prop.name);
  return prop.required ? schema : schema.optional();
}

export function buildLibrary(manifest, renderers) {
  // The leaves first, then each board container once everything it holds is defined (Card before Row before Section before Dashboard): a prop's `holds` is a list of refs to components that exist.
  const refs = new Map();
  const pending = [...manifest.components];
  // The manifest is role-filtered: a component it left out (the anonymous viewer has no FilterBar or PeriodPicker) is not held either, so a hold only ever names a component in the manifest.
  const offered = new Set(pending.map((d) => d.name));
  const heldIn = (p) => (p.holds || []).filter((name) => offered.has(name));
  const define = (d) => {
    const prop = (p) => schemaFor(p, heldIn(p).map((name) => refs.get(name)));
    const c = defineComponent({ name: d.name, description: d.summary, props: z.object(Object.fromEntries(d.props.map((p) => [p.name, prop(p)]))), component: renderers[d.name] });
    refs.set(d.name, c.ref);
    if (!d.layer) stackRefs.push(c.ref);
    return c;
  };
  const leaves = [];
  const stackRefs = []; // what a Stack may hold: the answer vocabulary, never a board component
  while (pending.length) {
    const ready = pending.filter((d) => d.props.every((p) => heldIn(p).every((name) => refs.has(name))));
    if (!ready.length) throw new Error(`board components hold each other in a loop: ${pending.map((d) => d.name).join(", ")}`);
    for (const d of ready) {
      leaves.push(define(d));
      pending.splice(pending.indexOf(d), 1);
    }
  }
  const s = manifest.structure;
  const stack = defineComponent({
    name: s.name,
    description: s.summary,
    props: z.object(Object.fromEntries(s.props.map((p) => [p.name, schemaFor(p, stackRefs)]))),
    component: renderers[s.name],
  });
  return createLibrary({ components: [stack, ...leaves], root: s.name });
}
