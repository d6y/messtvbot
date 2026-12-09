# Slide editor

## What and for whom

People who post to #mess-tv get a slide editor. They post `new slide` in the channel. The bot replies in that message's thread with a link to edit the slide, a link to make it live and a link to copy it. The editor builds a full-screen card from text, pictures, boxes and QR codes on a coloured background, and saves it on the kiosk so anyone with the link can open it and edit it later. Once it is live, the slide behaves like any image post. Replying `remove`, `remove in 1 week` and so on in its thread works as it does today.

The editor takes its design from an editor I have seen elsewhere: layers you drag, resize and style on a fixed-size page, with a side panel for the selected layer. It is a fresh, small rewrite in plain JavaScript. It uses no Rust, wasm, React, build step or npm packages, and has no templates or presets. Neither the code, comments, commit messages nor the page names or links to where the design came from.

## Where it lives

The kiosk's own server (`admin_server.py`) serves the editor at `/editor/`. It has to, because designs are saved on the kiosk and making one live changes the display. The links in Slack use `KIOSK_SERVER_URL`, as the "See how it looks" links do today. So people reach the editor wherever they reach those links now: on the kiosk's network, with `KIOSK_BIND_HOST=0.0.0.0`. The README says so. Supersedes v2, which put the editor on GitHub Pages.

## The Slack flow

```mermaid
sequenceDiagram
  actor P as Poster
  participant S as Slack #mess-tv
  participant B as Bot (listener)
  participant K as Kiosk server
  P->>S: new slide
  S->>B: message event
  B->>K: create draft keyed by the message ts
  B->>S: thread reply with Edit, Make live, Copy links
  P->>K: open Edit link, design, autosave JSON + PNG
  P->>K: Make live (button)
  K->>S: thread reply "On the display until …"
  P->>S: reply "remove" in thread
  S->>B: removes it, as today
```

- **The command**: `new slide` as a top-level message (any case, with or without a trailing full stop). The bot reacts to nothing else in that message. A thread reply of `new slide` gets the help reply, as other unknown thread words do.
- **The thread reply**: "Here's your slide. Edit it, then make it live when you're happy." The reply has three links: **Edit**, **Make live** and **Copy to a new slide**.
- **Make live**: the link opens a small page with the current PNG and a **Put it on the TV** button. Making a slide live takes a button press because a bare link that changes the display could fire from a link preview or a stray click. Pressing it does what an image post does today. The slide goes on the display with the usual removal date (`KIOSK_SLACK_TTL_DAYS`), and the bot replies in the thread "On the display until 14 Aug 2026 09:00 (in 30 days)". A draft with no saved PNG yet cannot go live, and the page says to edit it first.
- **Editing a live slide**: saves go to the draft. The editor's button then reads **Update the TV**, and the Make live page reads the same. Pressing it puts the new PNG on the display and keeps the removal date. I chose this so half-finished edits never show on the TV.
- **Copy to a new slide**: the link opens a page with the slide's picture and a **Make a copy** button. Pressing it creates a new draft with the same layers and images. The bot posts a new top-level message in the channel, "New slide copied from <link to the original>", with the same three links in that message's thread, and opens the editor on the copy. The copy belongs to the original's poster, since the link does not say who clicked it.
- **Starting from an existing slide**: a new, empty draft's editor shows a **Start from** strip of thumbnails of the last 20 saved designs. Picking one copies its layers into this draft. That gives `new slide` users the same route as Copy without hunting for an old thread.
- **Removal and expiry**: these work as they do for image posts. Removing a live slide takes it off the display but keeps the design, so Edit and Copy still work. A draft that no one edits for `KIOSK_SLACK_TTL_DAYS` is deleted with its files.

```wireframe
<svg viewBox="0 0 360 150">
  <rect x="2" y="2" width="356" height="146"/>
  <text x="12" y="24" font-size="14">Sam  new slide</text>
  <line x1="20" y1="34" x2="20" y2="138"/>
  <text x="30" y="54">Mess TV Bot</text>
  <text x="30" y="74">Here's your slide. Edit it, then make</text>
  <text x="30" y="92">it live when you're happy.</text>
  <text x="30" y="116">Edit · Make live · Copy to a new slide</text>
  <line x1="30" y1="120" x2="62" y2="120"/>
  <line x1="74" y1="120" x2="144" y2="120"/>
  <line x1="156" y1="120" x2="290" y2="120"/>
</svg>
```

```wireframe
<svg viewBox="0 0 360 200">
  <rect x="2" y="2" width="356" height="196"/>
  <text x="16" y="26" font-size="15">Put this slide on the TV?</text>
  <rect x="40" y="40" width="280" height="110"/>
  <line x1="40" y1="40" x2="320" y2="150"/>
  <line x1="320" y1="40" x2="40" y2="150"/>
  <rect x="110" y="162" width="140" height="26" rx="4"/>
  <text x="180" y="180" text-anchor="middle">Put it on the TV</text>
  <text x="300" y="180" text-anchor="middle">Edit</text>
</svg>
```

## What the kiosk stores

```mermaid
stateDiagram-v2
  [*] --> Draft: new slide / copy
  Draft --> Live: Put it on the TV
  Live --> Live: Update the TV
  Live --> Removed: remove / expiry / admin
  Removed --> Live: Put it on the TV
  Draft --> [*]: untouched for TTL days
```

- Each design gets a random ID that no one can guess. The ID is the only key in its links, and it is all the access control there is. The `/editor/` routes do not use the admin Basic Auth. That matches the existing "See how it looks" links, and it means the Slack links work for everyone in the channel.
- Files go in `KIOSK_DIR/designs/<id>/`: `design.json` (layers, background, version), `slide.png` (the latest drawing) and the uploaded images. Uploads are capped at 10 MB each, and only images are allowed.
- The state file links each design to its Slack thread. A draft is a non-active entry, so the display ignores it. Making it live copies `slide.png` into `source/` and marks the entry active, as an image post would be.
- The bot now records the ts of its own top-level "copied from" message, so the listener must not mark that message as ignored before the copy's entry exists.
- Two processes write the state today, and both take `state_lock`. The admin server does the editor's writes under that lock and posts its Slack replies with the bot token from `kiosk.env`.

## The editor page

```wireframe
<svg viewBox="0 0 360 250">
  <rect x="2" y="2" width="356" height="246"/>
  <text x="12" y="22" font-size="15">Make a slide</text>
  <rect x="150" y="8" width="54" height="22" rx="4"/>
  <text x="177" y="23" text-anchor="middle">Undo</text>
  <text x="236" y="23" text-anchor="middle">Saved</text>
  <rect x="270" y="8" width="80" height="22" rx="4"/>
  <text x="310" y="23" text-anchor="middle">Make live</text>
  <line x1="2" y1="36" x2="358" y2="36"/>
  <rect x="10" y="44" width="60" height="20" rx="4"/>
  <text x="40" y="58" text-anchor="middle">+ Text</text>
  <rect x="76" y="44" width="62" height="20" rx="4"/>
  <text x="107" y="58" text-anchor="middle">+ Image</text>
  <rect x="144" y="44" width="50" height="20" rx="4"/>
  <text x="169" y="58" text-anchor="middle">+ Box</text>
  <rect x="200" y="44" width="34" height="20" rx="4"/>
  <text x="217" y="58" text-anchor="middle">+ QR</text>
  <rect x="10" y="72" width="220" height="124"/>
  <text x="120" y="110" text-anchor="middle" font-size="18">Cake Friday</text>
  <rect x="58" y="92" width="124" height="26" stroke-dasharray="4 3"/>
  <rect x="40" y="128" width="70" height="56"/>
  <line x1="40" y1="128" x2="110" y2="184"/>
  <line x1="110" y1="128" x2="40" y2="184"/>
  <rect x="170" y="134" width="44" height="44"/>
  <rect x="174" y="138" width="10" height="10"/>
  <rect x="200" y="138" width="10" height="10"/>
  <rect x="174" y="164" width="10" height="10"/>
  <text x="120" y="212" text-anchor="middle">1920 × 1080</text>
  <line x1="240" y1="44" x2="240" y2="240"/>
  <text x="248" y="58">Layers</text>
  <text x="252" y="78">Cake Friday ▲▼</text>
  <text x="252" y="96">photo.jpg ▲▼</text>
  <line x1="246" y1="106" x2="352" y2="106"/>
  <text x="248" y="124">Font  Size</text>
  <text x="248" y="142">Colour  B  I</text>
  <text x="248" y="160">Align ◀ ■ ▶</text>
  <text x="248" y="178">Background</text>
  <rect x="248" y="208" width="66" height="20" rx="4"/>
  <text x="281" y="222" text-anchor="middle">Delete</text>
</svg>
```

On a narrow phone screen the side panel drops below the page.

- **Page**: always 1920 × 1080, the TV's shape. The page scales to fit the window. It has a background colour, and can have a background image that fills it (cover).
- **Text layer**: type straight into the layer on the page. Settings: font, size, colour, bold, italic, alignment (left, centre, right) and line spacing. Text wraps within the layer's width. If it overflows the layer's height, the editor shrinks it to fit and flags the layer.
- **Image layer**: pick a file from the device or paste one. Fit is cover, contain or stretch. The editor uploads the image to the kiosk server, which stores it with the design.
- **Box layer**: a rectangle with fill colour, border colour and width, and corner radius.
- **QR code layer**: type the link or text it holds. Settings:
  - Colours: dot colour and background colour, or a see-through background.
  - Dot shape: square, rounded or round dots.
  - Corner markers: square or rounded.
  - Error correction: low, medium, quartile or high (medium by default).
  - Quiet margin: on by default, can be turned off.
  - The layer always stays square when resized.
  - The panel warns when the dot and background colours lack the contrast a phone camera needs to scan it.
- **Editing**: click to select. Drag to move and pull the corner handles to resize, by mouse or touch. Moves snap to the page edges and centre lines. Arrow keys nudge the layer and Delete removes it. Undo with the button or Ctrl/Cmd+Z. Use the layer list to select a layer and reorder it.
- **QR encoding**: I chose to vendor one small MIT-licensed QR encoder file (qrcode-generator by Kazuhiko Arase) into `web/editor/vendor/` with its licence, not write Reed-Solomon coding from scratch. It is a single file loaded as is, so the "no npm, no build step" rule holds. Our code draws the dots itself from the encoder's matrix, which gives us the dot and corner styles.
- **Fonts**: a short list of fonts that every browser has (sans, serif, mono, and a heavy display font via the system stack). I chose not to load web fonts, so the page has nothing to fetch beyond itself.
- **Saving**: the editor saves the design (layers and all) to the kiosk server a second after each change, and the header shows "Saving…" or "Saved". Opening the edit link again, from any device, loads it for more editing. Each save also uploads a 1920 × 1080 PNG that the browser draws.
- **Make live**: the same as the link in Slack (below).
- **Download PNG**: a small link under the page, for anyone who wants the image itself.

## How it is built

The editor draws the page and the export from the same code, onto canvas. The editor view and the PNG then match exactly, and the editor needs no second layout engine. Handles, the selection outline and text editing go in a thin DOM overlay over the canvas. The overlay does not go into the PNG.

```mermaid
flowchart TD
  State["Design state (JSON: background, layers)"] --> Draw["draw(ctx, design, scale)"]
  Draw --> View[Editor canvas, scaled to window]
  Draw --> Export["Offscreen 1920×1080 canvas → PNG"]
  Overlay["DOM overlay: handles, text box"] -->|edits| State
  Panel[Side panel] -->|edits| State
  State -->|each change| Undo[Undo stack] 
  State -->|debounced save| Server["Kiosk server: design.json + slide.png"]
```

The editor is plain ES modules in `web/editor/`: `index.html`, `editor.css`, `editor.js` (UI and events), `draw.js` (canvas drawing, text wrapping and QR drawing) and `design.js` (state, undo, snapping). The listener's start-up copy of site files into `KIOSK_DIR` learns to copy this folder and its `vendor/` subfolder. The Python side gains a small `designs` module for storage, plus the new routes in `admin_server.py` and the `new slide` branch in `slack_source.py`.

## Out of scope

- Templates, presets, merge fields and conditions.
- A logo in the middle of the QR code, and gradient dots.
- Rotation, cropping, background removal, rich text with mixed styles inside one layer, other shapes, and web or uploaded fonts.
- Slack slash commands, buttons or other interactive messages: the flow uses plain links, so the app needs no new scopes.
- Knowing who clicked a link, or locking a design to its poster.
- HTTPS, or reaching the editor from outside the kiosk's network.

## How we will know it works

- Unit tests run with stdlib `unittest`, alongside the existing ones:
  - `new slide` creates a draft and replies with the three links.
  - The save and upload routes reject unknown IDs, files that are not images and oversized files.
  - Make live puts the PNG on the display with the usual removal date and replies in the thread. Update keeps the date.
  - Copy creates a new draft and a new top-level message, and the listener does not mark that message as ignored.
  - `remove` in a live slide's thread takes it off the display and keeps the design.
  - An untouched draft expires.
- `node --test` passes the JavaScript tests (no npm packages): text wrapping and shrink-to-fit, snapping, undo, and the QR matrix for a known link (its finder corners and size for each error level).
- By hand, with a test Slack channel and the kiosk on the network, in desktop Chrome, Safari and a phone:
  1. Post `new slide`, open Edit, and use each layer type.
  2. Move, resize, reorder and undo.
  3. Close the editor, open Edit again on another device, and check that the design comes back.
  4. Make it live, and check that it fills the TV with no letterbox bars.
  5. Scan each QR dot shape and corner style from the TV with a phone.
  6. Edit it, then press Update the TV.
  7. Copy it, and check the new thread.
  8. Remove it, and check that Edit still opens it.
- `grep -ri buzzshot` over the repo finds nothing.
- The README and the user guide (index, commands and FAQ) describe `new slide`.
