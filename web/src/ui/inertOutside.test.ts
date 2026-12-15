import { inertOutside } from "./inertOutside";

/** `<div id=shell>` and two layers on the body, as two sheets portalled there would be. */
function page() {
  document.body.innerHTML = '<div id="shell"></div><div id="a"></div><div id="b"></div>';
  const get = (id: string) => document.getElementById(id) as HTMLElement;
  return { shell: get("shell"), a: get("a"), b: get("b") };
}

afterEach(() => {
  document.body.innerHTML = "";
});

test("everything outside the layer is inert until the undo", () => {
  const { shell, a, b } = page();
  const release = inertOutside(a);
  expect(shell).toHaveAttribute("inert");
  expect(b).toHaveAttribute("inert");
  expect(a).not.toHaveAttribute("inert");
  release();
  expect(shell).not.toHaveAttribute("inert");
  expect(b).not.toHaveAttribute("inert");
});

test("two layers released out of order: the first release leaves what the second still holds inert", () => {
  const { shell, a, b } = page();
  const releaseA = inertOutside(a);
  const releaseB = inertOutside(b);
  releaseA(); // the layer underneath closes first
  expect(shell).toHaveAttribute("inert");
  expect(a).toHaveAttribute("inert");
  releaseB();
  expect(shell).not.toHaveAttribute("inert");
  expect(a).not.toHaveAttribute("inert");
  expect(b).not.toHaveAttribute("inert");
});

test("an element that was inert already stays so after every release", () => {
  const { shell, a, b } = page();
  shell.setAttribute("inert", "");
  const releaseA = inertOutside(a);
  const releaseB = inertOutside(b);
  releaseB();
  releaseA();
  expect(shell).toHaveAttribute("inert");
});

test("calling an undo twice releases its hold once", () => {
  const { shell, a, b } = page();
  const releaseA = inertOutside(a);
  const releaseB = inertOutside(b);
  releaseA();
  releaseA();
  expect(shell).toHaveAttribute("inert");
  releaseB();
  expect(shell).not.toHaveAttribute("inert");
});
