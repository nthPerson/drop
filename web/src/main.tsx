import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { captureInstallPrompt } from "./lib/standalone";
import "./styles.css";

const root = document.getElementById("root");
if (!root) throw new Error("index.html has no #root element");

// Chrome offers installing once it has seen the app for a while; Settings shows the offer.
captureInstallPrompt();

// The service worker (`src/sw/`), only in a built app: the development server has no `/sw.js`.
// Without it the app works as before, so a failed registration is not reported.
if ("serviceWorker" in navigator && import.meta.env.PROD) {
  navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
}

createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
