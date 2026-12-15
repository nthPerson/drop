import { isStandalone } from "./standalone";

export interface UaInfo {
  /** The default device name, `"iPhone – Safari"` style. */
  name: string;
  kind: "browser" | "phone";
  platform: string;
  /**
   * What Save does on the phone layout: `share` hands the file to the system share sheet (iPhone
   * and iPad, where an installed web app has no usable download); `download` is the download link,
   * as on desktop (Android puts a download in Downloads and the gallery).
   */
  saveMode: "share" | "download";
}

/**
 * The default name, the device kind, the platform and the Save mode, from the user agent, the touch
 * points and whether Drop runs as the installed app ("app": on iPhone the Home Screen app and the
 * Safari tab keep separate storage, so they are separate devices).
 *
 * Two devices hide behind a desktop user agent and are told apart by their touch points: an iPad
 * says "Macintosh", and an Android tablet whose browser asks for the desktop site (Chrome's default
 * on large tablets) says "X11; Linux x86_64" with no "Android". So "Linux" with more than one touch
 * point is an Android tablet; a touch-screen Linux laptop looks the same and is named so too (it can
 * be removed and named again). ChromeOS says "CrOS" and stays a Chromebook.
 */
export function describeUserAgent(ua: string, maxTouchPoints = 0, standalone = false): UaInfo {
  const browser = standalone
    ? "app"
    : /EdgiOS|Edg\//.test(ua)
    ? "Edge"
    : /SamsungBrowser/.test(ua)
      ? "Samsung Internet"
      : /OPR\//.test(ua)
        ? "Opera"
        : /FxiOS|Firefox\//.test(ua)
          ? "Firefox"
          : /CriOS|Chrome\//.test(ua)
            ? "Chrome"
            : /Safari\//.test(ua)
              ? "Safari"
              : "Browser";

  const touch = maxTouchPoints > 1;
  let device: string;
  let platform: string;
  let kind: UaInfo["kind"] = "browser";
  if (/iPhone/.test(ua)) {
    [device, platform, kind] = ["iPhone", "iOS", "phone"];
  } else if (/iPad/.test(ua) || (/Macintosh/.test(ua) && touch)) {
    [device, platform, kind] = ["iPad", "iPadOS", "phone"];
  } else if (/Android/.test(ua)) {
    [device, platform, kind] = [/Mobile/.test(ua) ? "Android phone" : "Android tablet", "Android", "phone"];
  } else if (/Macintosh|Mac OS X/.test(ua)) {
    [device, platform] = ["Mac", "macOS"];
  } else if (/Windows/.test(ua)) {
    [device, platform] = ["Windows", "Windows"];
  } else if (/CrOS/.test(ua)) {
    [device, platform] = ["Chromebook", "ChromeOS"];
  } else if (/Linux/.test(ua) && touch) {
    [device, platform, kind] = ["Android tablet", "Android", "phone"];
  } else if (/Linux/.test(ua)) {
    [device, platform] = ["Linux", "Linux"];
  } else {
    [device, platform] = ["Device", ""];
  }
  const saveMode = platform === "iOS" || platform === "iPadOS" ? "share" : "download";
  return { name: `${device} – ${browser}`, kind, platform, saveMode };
}

/** `describeUserAgent` for the browser this page runs in. */
export function thisBrowser(): UaInfo {
  return describeUserAgent(navigator.userAgent ?? "", navigator.maxTouchPoints ?? 0, isStandalone());
}
