/** ASCII letters folded to lowercase, as SQLite's NOCASE (which keeps device names unique) folds them. */
const fold = (name: string) => name.replace(/[A-Z]/g, (c) => c.toLowerCase());

/** Device names compare equal ignoring ASCII case, as the server compares them (C4). */
export function sameName(a: string, b: string): boolean {
  return fold(a) === fold(b);
}

/** Sorts by name ignoring ASCII case ("alpha" before "Zeta"), then by the exact spelling. */
export function byName(a: { name: string }, b: { name: string }): number {
  const [x, y] = [fold(a.name), fold(b.name)];
  if (x !== y) return x < y ? -1 : 1;
  return a.name < b.name ? -1 : a.name > b.name ? 1 : 0;
}
