// Every sentence about deliveries (receipts, notices, renames, the failure of an action, the drop
// hint, "for this device" and the unread count) is written once, in `api/deliveries.ts`; what a
// "To:" choice means is written in `picker/target.ts`. The components of the delivery views only
// place them.
import app from "../App.tsx?raw";
import deviceGate from "../device/DeviceGate.tsx?raw";
import composer from "../feed/Composer.tsx?raw";
import feed from "../feed/Feed.tsx?raw";
import itemActions from "../feed/ItemActions.tsx?raw";
import itemCard from "../feed/ItemCard.tsx?raw";
import notices from "../feed/Notices.tsx?raw";
import receipts from "../feed/Receipts.tsx?raw";
import useSeen from "../feed/useSeen.ts?raw";
import machineList from "../machines/MachineList.tsx?raw";
import machinePage from "../machines/MachinePage.tsx?raw";
import useDevices from "../machines/useDevices.ts?raw";
import toPicker from "../picker/ToPicker.tsx?raw";
import preview from "../preview/Preview.tsx?raw";
import menuSheet from "../shell/MenuSheet.tsx?raw";
import phoneBar from "../shell/PhoneBar.tsx?raw";
import sidebar from "../shell/Sidebar.tsx?raw";

const COMPONENTS = {
  app, composer, feed, itemActions, itemCard, notices, receipts, preview, machineList, machinePage, toPicker, sidebar,
  deviceGate, useSeen, useDevices, menuSheet, phoneBar,
};

const WORDING = [
  /Not delivered/, /came online/, /took too long/, /Couldn't (send|retry|cancel|dismiss|delete)/,
  /names? changed/, /Queued for/, /Sending to/, /Delivered to/, /Failed on/, /Cancelled —/, /Expired before/,
  /\band \{/, / more</, /→/,
  /Drop on a machine/, /no inbox folder/, /Every device sees it/, /Written into that folder/, /Shows on that device/,
  /"To: /, /`To: /, /no longer available/, /Sent to/,
  /for this device"/, />for this device</, /`for this device/, /["'`>]Unread\b/, /unread for/,
];

test.each(Object.entries(COMPONENTS))("%s writes no delivery sentence of its own", (_name, source) => {
  expect(source.length).toBeGreaterThan(0); // the file was read, not blanked
  for (const words of WORDING) expect(source).not.toMatch(words);
});
