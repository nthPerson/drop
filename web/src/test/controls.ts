import { within } from "@testing-library/react";

/**
 * The buttons and links inside `el`, in document order. (`getAllByRole(/button|link/)` would read
 * better, but @testing-library/dom compares roles with `===`, so a pattern never matches.)
 */
export function controls(el: HTMLElement): HTMLElement[] {
  const found = [...within(el).queryAllByRole("button"), ...within(el).queryAllByRole("link")];
  return found.sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1));
}
