// Every sentence about deliveries (receipts, notices, renames, the failure of an action) is written
// once, in `api/deliveries.ts`. The components of the delivery views only place them.
import feed from "../feed/Feed.tsx?raw";
import itemActions from "../feed/ItemActions.tsx?raw";
import itemCard from "../feed/ItemCard.tsx?raw";
import notices from "../feed/Notices.tsx?raw";
import receipts from "../feed/Receipts.tsx?raw";
import preview from "../preview/Preview.tsx?raw";

const COMPONENTS = { feed, itemActions, itemCard, notices, receipts, preview };

const WORDING = [
  /Not delivered/, /came online/, /took too long/, /Couldn't (send|retry|cancel|dismiss|delete)/,
  /names? changed/, /Queued for/, /Sending to/, /Delivered to/, /Failed on/, /Cancelled —/, /Expired before/,
  /\band \{/, / more</, /→/,
];

test.each(Object.entries(COMPONENTS))("%s writes no delivery sentence of its own", (_name, source) => {
  expect(source.length).toBeGreaterThan(0); // the file was read, not blanked
  for (const words of WORDING) expect(source).not.toMatch(words);
});
