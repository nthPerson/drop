# Harbor Blue theme for local file sharing

Apply Harbor Blue to the existing messaging-style file sharing UI. Follow the operating system’s appearance by default and respond to changes while the app is open. Keep large surfaces neutral, tint outgoing messages powder blue, and reserve stronger blues for actions and focus.

## Implementation scope

1. Find the app’s existing theme provider, shared styles and component variants. Map the roles below to that system. Use a single source of truth for both modes.
2. Update shared components first, then check individual screens, dialogs, menus, tooltips and notifications for hard-coded colors. Preserve the layout, typography, message alignment, keyboard behavior and transfer logic.
3. Keep any existing explicit light or dark preference working. If the app has no appearance setting, use system mode without adding a settings screen. A system change must preserve the draft, active device, scroll position and ongoing transfers.

## Palette and system behavior

These are the intended sRGB values. For web UIs, the following CSS works as a global theme. Place it in the initial stylesheet so the first paint matches the OS. Omit the root attribute or set it to `system` for automatic switching. For an existing manual override, set `data-appearance` on the document root to `light` or `dark`. Adapt the selector to the app’s current setting if needed.

For native UIs, use the same light and dark pairs in the framework’s dynamic color resources. If the framework requires an appearance listener, initialize from the current OS theme, update on change and remove the listener on disposal.

```css
:root {
  color-scheme: light;
  --canvas: #F3F6FA;
  --surface: #FFFFFF;
  --primary: #426990;
  --primary-hover: #345574;
  --on-primary: #FFFFFF;
  --sent: #DCEBFA;
  --received: #FFFFFF;
  --selected: #E5EFF9;
  --border: #D6DFE9;
  --text: #202B38;
  --muted: #505968;
  --online: #42865B;
  --offline: #828A96;
  --connecting: #A47A29;
  --transferring: #4779AA;
  --completed: #36805B;
  --failed: #B45353;
}

@media (prefers-color-scheme: dark) {
  :root:not([data-appearance="light"]) {
    color-scheme: dark;
    --canvas: #18212B;
    --surface: #202C38;
    --primary: #B8D8F5;
    --primary-hover: #D0E6FA;
    --on-primary: #18212B;
    --sent: #283F58;
    --received: #303D4A;
    --selected: #263B50;
    --border: #394957;
    --text: #EAF1F8;
    --muted: #B3C2D1;
    --online: #89C99C;
    --offline: #929BA8;
    --connecting: #E0BD77;
    --transferring: #91BDE8;
    --completed: #83CBA6;
    --failed: #E99A9A;
  }
}
```

**If manual overrides already exist**, move the entire dark declaration block into a shared rule or mixin applied to both the media-query selector above and an unconditional `:root[data-appearance="dark"]` selector. The media query by itself only covers a dark OS. Reuse the app’s existing theme resolver if it already handles both directions.

## Component mapping

All role names below refer to the variables above, without the leading `--`.

| Component | Application |
| --- | --- |
| Conversation area | Use `canvas` behind the message history and `text` for body copy. |
| Device list and header | Use `surface` with `border` dividers. Give the active row a `selected` fill and a slim `primary` marker. Keep the presence icon separate. |
| Message bubbles | Use `sent` for outgoing and `received` for incoming. Use `text` for both. Add a subtle `border` where a white bubble meets a white surface. |
| File attachments | Inherit the containing bubble. Use `primary` for the file icon and underlined links, `text` for the filename, and `muted` for size and timestamp. Keep the extension visible when truncating. |
| Composer | Use `surface`, `text`, and a `muted` placeholder and attachment icon. Use `muted` for the outline when it is needed to identify the field. |
| Send and other primary actions | Use `primary` with `on-primary` for the label or icon. On hover use `primary-hover`. Keep the foreground unchanged. Preserve the existing pressed feedback. |
| Secondary actions | Use `primary` icons or labels on a transparent background. Use `selected` on hover. |
| Disabled controls | Use `border` for the fill and `muted` for the icon or label. Suppress hover feedback and expose the disabled state to assistive technology. |
| Keyboard focus | Use a 2 px `primary` outline with a 2 px gap showing the surrounding surface. Leave room for the ring at clipped edges. |
| Drop target | While dragging a valid file over the target, use `selected` with a dashed `primary` outline and a visible “Drop to share” label. |
| Menus and dialogs | Use `surface`, `text`, `muted` and `border`. Apply the same palette to overlays rendered outside the main component tree. |

## Device and transfer states

Use status colors for indicators. Render accompanying words in `text` or `muted` so small labels remain readable. Display only states supported by the app.

| State | Color role | Visible cue |
| --- | --- | --- |
| Online | `online` | Filled dot and “Online” |
| Offline | `offline` | Hollow circle and “Offline” |
| Connecting | `connecting` | Ring and “Connecting…” |
| Transferring | `transferring` | Progress bar against `surface` and a percentage when known |
| Completed | `completed` | Checkmark and “Completed” |
| Failed | `failed` | Warning icon and “Failed” with the existing retry action if available |

Keep presence and transfer status independent. A connected device can have a failed transfer. Respect reduced motion and system high-contrast settings. Use a static connecting indicator when motion is reduced.

## Acceptance checklist

- [ ] Launch in each OS mode. Check the first rendered frame, native form controls and any separate windows.
- [ ] Switch the OS theme mid-transfer with a draft in the composer. Verify the entire UI updates without a reload or lost state.
- [ ] If overrides exist, test light on a dark OS, dark on a light OS and returning to system mode.
- [ ] Compare sent and received text, a long filename, metadata, progress, a failed transfer and offline devices in both modes.
- [ ] Check keyboard focus, hover, disabled controls and drag feedback. Verify at least 4.5:1 contrast for normal text and 3:1 for essential icons and control boundaries against their actual backgrounds. Use subtle borders only for decorative separation.
- [ ] Run existing UI tests and the project’s build or lint checks. Report changed files, tests run and any states that could not be verified. Include matching light and dark screenshots if the project supports capture.
