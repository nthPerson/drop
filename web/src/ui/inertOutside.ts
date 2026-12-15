/**
 * How many open layers hold each element inert. Only elements this module made inert are counted;
 * one that was inert before the first hold is left alone.
 */
const holds = new WeakMap<Element, number>();

/**
 * Makes everything in the document outside `el` inert: each sibling of `el` and of each of its
 * ancestors up to `<body>`. This is what a modal sheet needs (UI §7), done the way `App` keeps the
 * shell inert under the menu sheet, but for a sheet that `App` does not own (a portal on the body).
 * Returns the undo, which releases only this call's holds: an element stays inert while another
 * layer still holds it, so two layers may close in either order. Elements that were inert already
 * stay so. Calling the undo again does nothing.
 */
export function inertOutside(el: HTMLElement): () => void {
  const held: Element[] = [];
  for (let node: Element = el; node !== document.body && node.parentElement; node = node.parentElement) {
    for (const sibling of node.parentElement.children) {
      if (sibling === node) continue;
      const count = holds.get(sibling);
      if (count !== undefined) holds.set(sibling, count + 1);
      else if (sibling.hasAttribute("inert")) continue;
      else {
        sibling.setAttribute("inert", "");
        holds.set(sibling, 1);
      }
      held.push(sibling);
    }
  }
  let released = false;
  return () => {
    if (released) return;
    released = true;
    for (const sibling of held) {
      const count = (holds.get(sibling) ?? 1) - 1;
      if (count > 0) {
        holds.set(sibling, count);
      } else {
        holds.delete(sibling);
        sibling.removeAttribute("inert");
      }
    }
  };
}
