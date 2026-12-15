/**
 * Makes everything in the document outside `el` inert: each sibling of `el` and of each of its
 * ancestors up to `<body>`. This is what a modal sheet needs (UI §7), done the way `App` keeps the
 * shell inert under the menu sheet, but for a sheet that `App` does not own (a portal on the body).
 * Returns the undo, which clears only what this call set; elements that were inert already stay so.
 */
export function inertOutside(el: HTMLElement): () => void {
  const set: Element[] = [];
  for (let node: Element = el; node !== document.body && node.parentElement; node = node.parentElement) {
    for (const sibling of node.parentElement.children) {
      if (sibling === node || sibling.hasAttribute("inert")) continue;
      sibling.setAttribute("inert", "");
      set.push(sibling);
    }
  }
  return () => {
    for (const sibling of set) sibling.removeAttribute("inert");
  };
}
