import { describe, expect, test } from "vitest";
import { describeUserAgent } from "./userAgent";

// Real user agents (Chrome freezes the Android model to "K" and the version to "10").
const IPHONE =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1";
/** iPadOS Safari asks for the desktop site by default: a Mac, told apart by its touch points. */
const IPAD = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15";
const ANDROID_PHONE =
  "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36";
const ANDROID_TABLET = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
/** Chrome on a large Android tablet asks for the desktop site by default: no "Android" at all. */
const DESKTOP_SITE = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
const SAMSUNG_DESKTOP_SITE =
  "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/26.0 Chrome/122.0.0.0 Safari/537.36";
const CHROMEOS = "Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
const LINUX_FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0";
const WINDOWS = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

describe("describeUserAgent", () => {
  test.each([
    // user agent, touch points, standalone → name, kind, platform, Save
    ["iPhone", IPHONE, 5, false, "iPhone – Safari", "phone", "iOS", "share"],
    ["iPhone, installed", IPHONE, 5, true, "iPhone – app", "phone", "iOS", "share"],
    ["iPad (a Mac with touch)", IPAD, 5, false, "iPad – Safari", "phone", "iPadOS", "share"],
    ["iPad, installed", IPAD, 5, true, "iPad – app", "phone", "iPadOS", "share"],
    ["Mac", IPAD, 0, false, "Mac – Safari", "browser", "macOS", "download"],
    ["Android phone", ANDROID_PHONE, 5, false, "Android phone – Chrome", "phone", "Android", "download"],
    ["Android tablet", ANDROID_TABLET, 10, false, "Android tablet – Chrome", "phone", "Android", "download"],
    ["Android tablet, desktop site", DESKTOP_SITE, 10, false, "Android tablet – Chrome", "phone", "Android", "download"],
    ["Android tablet, desktop site, installed", DESKTOP_SITE, 10, true, "Android tablet – app", "phone", "Android", "download"],
    ["Android tablet, Samsung desktop site", SAMSUNG_DESKTOP_SITE, 10, false, "Android tablet – Samsung Internet", "phone", "Android", "download"],
    ["ChromeOS with touch", CHROMEOS, 10, false, "Chromebook – Chrome", "browser", "ChromeOS", "download"],
    ["ChromeOS", CHROMEOS, 0, false, "Chromebook – Chrome", "browser", "ChromeOS", "download"],
    ["Linux desktop, Chrome", DESKTOP_SITE, 0, false, "Linux – Chrome", "browser", "Linux", "download"],
    ["Linux desktop, Firefox", LINUX_FIREFOX, 0, false, "Linux – Firefox", "browser", "Linux", "download"],
    ["one touch point is no tablet", DESKTOP_SITE, 1, false, "Linux – Chrome", "browser", "Linux", "download"],
    ["Windows with touch", WINDOWS, 10, false, "Windows – Chrome", "browser", "Windows", "download"],
  ] as const)("%s", (_label, ua, touch, standalone, name, kind, platform, saveMode) => {
    expect(describeUserAgent(ua, touch, standalone)).toEqual({ name, kind, platform, saveMode });
  });
});
