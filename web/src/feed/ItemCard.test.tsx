import { render, screen } from "@testing-library/react";
import type { Item } from "../api/types";
import { ItemCard } from "./ItemCard";

function baseItem(over: Partial<Item>): Item {
  return {
    id: "01JFAKEITEM0000000000000000",
    kind: "text",
    title: "",
    text: null,
    sender: { id: "01JFAKEDEVICE00000000000000", name: "iPhone – Safari", kind: "phone" },
    target_device: null,
    origin: "web",
    total_bytes: 0,
    file_count: 0,
    created_at: "2026-12-14T10:42:00Z",
    expires_at: "2027-01-13T10:42:00Z",
    pinned: false,
    entries: [],
    deliveries: [],
    ...over,
  };
}
const textItem = (text: string): Item => baseItem({ kind: "text", text });
const linkItem = (url: string): Item => baseItem({ kind: "link", text: url });

test("text containing markup is shown literally", () => {
  render(<ItemCard item={textItem('<img src=x onerror="alert(1)">')} />);
  expect(screen.getByText('<img src=x onerror="alert(1)">')).toBeInTheDocument();
  expect(document.querySelector("img")).toBeNull();
});
test("javascript: links are not anchors", () => {
  render(<ItemCard item={linkItem("javascript:alert(1)")} />);
  expect(document.querySelector("a")).toBeNull();
});
