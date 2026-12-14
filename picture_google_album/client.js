// picture_google_album, Spectra full-bleed image. Renders one photo from a
// public Google Photos shared album filling the cell, with optional
// caption + sequence overlay and fit/fill/stretch/blurred scaling.

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

// The date is the photo's capture day as Google gives it (UTC), so it is
// formatted in UTC too: the day shown never shifts with the server's zone.
function fmtDate(iso, format, locale) {
  if (typeof iso !== "string" || !iso) return "";
  const day = iso.slice(0, 10);
  if (format === "iso") return day;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return day;
  try {
    return new Intl.DateTimeFormat(locale || "en", {
      dateStyle: format === "long" ? "long" : "medium", timeZone: "UTC",
    }).format(date);
  } catch {
    return day;
  }
}

const CAPTION_SCALE = { small: 1, medium: 1.4, large: 1.9 };
const CAPTION_CORNERS = ["bottom-left", "bottom-right", "top-left", "top-right"];

// The photo URL is a path on this Tesserae server. Behind Home Assistant's
// ingress the page itself sits under /api/hassio_ingress/<token>, so a bare
// "/plugins/..." would miss the app; add that prefix. Anything already
// prefixed, or not an app path (http(s), data:), is left alone.
function appUrl(u) {
  if (typeof u !== "string" || !u.startsWith("/") || u.startsWith("//")) return u;
  const m = /^\/api\/hassio_ingress\/[^/]+/.exec(globalThis.location?.pathname || "");
  return m && !u.startsWith(m[0] + "/") ? m[0] + u : u;
}

const PAIR_DIVIDER = { background: "var(--surface-sunken)", white: "#fff", black: "#000" };
const OBJECT_FIT = { fit: "contain", fill: "cover", stretch: "fill", blurred: "contain" };

function shapeOf(w, h) {
  if (!(w > 0 && h > 0)) return null;
  const r = w / h;
  return Math.abs(r - 1) <= 0.05 ? "square" : r > 1 ? "landscape" : "portrait";
}

export default function render(shadow, ctx) {
  const data = ctx?.data ?? {};
  const opts = ctx?.cell?.options || {};
  // Split view hides both options, so it never shows either overlay.
  const split = opts.orientation === "splitview";
  const showCaption = !split && opts.show_caption !== false;
  const showSequence = !split && opts.show_sequence !== false;
  const scale = OBJECT_FIT[opts.scale] ? opts.scale : "fit";
  const gap = Math.min(Math.max(Number(opts.pair_gap ?? 2) || 0, 0), 100);
  const divider = PAIR_DIVIDER[opts.pair_divider] ?? PAIR_DIVIDER.background;
  const css = `<link rel="stylesheet" href="/static/style/spectra-widgets.css">`;

  if (data.error) {
    shadow.innerHTML = `
      ${css}
      <div class="w" data-widget="picture_google_album">
        <div class="w-title"><i class="ph-bold ph-warning-circle"></i><h3>Album</h3></div>
        <div class="w-body"><p class="u-muted">${escapeHtml(data.error)}</p></div>
      </div>`;
    return;
  }

  if (!data.url) {
    shadow.innerHTML = `
      ${css}
      <div class="w is-bleed" data-widget="picture_google_album">
        <div class="bleed-empty">No photos.</div>
      </div>`;
    return;
  }

  // Split view: show the mate only when the drawn photo is the opposite
  // shape of the cell (portrait in a wide cell, landscape in a tall one).
  const cell = ctx?.cell;
  const cellShape = shapeOf(cell?.w, cell?.h)
    ?? (typeof ctx?.panel?.portrait === "boolean"
      ? (ctx.panel.portrait ? "portrait" : "landscape") : null);
  const photoShape = shapeOf(data.width, data.height);
  const pairLayout = split && data.url2
    && cellShape && photoShape && cellShape !== photoShape
    && cellShape !== "square" && photoShape !== "square"
    ? (cellShape === "landscape" ? "row" : "column") : null;
  const urls = (pairLayout ? [data.url, data.url2] : [data.url]).map((u) => escapeHtml(appUrl(u)));
  const paired = pairLayout !== null;
  const tile = (u) => `<div class="tile">${scale === "blurred"
    ? `<img class="backdrop" src="${u}" alt="" aria-hidden="true">` : ""}
    <img class="photo" src="${u}" alt=""></div>`;

  const captionBits = [];
  if (showCaption) {
    if (data.date && opts.show_date !== false) {
      captionBits.push(fmtDate(data.date, opts.date_format, ctx?.locale));
    }
    if (data.location && opts.show_location === true) captionBits.push(data.location);
    if (data.stream && opts.show_album !== false) captionBits.push(data.stream);
  }
  const corner = CAPTION_CORNERS.includes(opts.caption_position)
    ? opts.caption_position : "bottom-left";
  const atTop = corner.startsWith("top");
  const atRight = corner.endsWith("right");
  const capScale = CAPTION_SCALE[opts.caption_size] ?? 1;
  const seq = showSequence && data.index && data.count
    ? `${data.index} / ${data.count}` : "";

  const overlay = captionBits.length || seq
    ? `<div class="img-overlay${atTop ? " at-top" : ""}${atRight ? " at-right" : ""}">
         <span class="sub cap">${escapeHtml(captionBits.join(" · "))}</span>
         ${seq ? `<span class="sub seq">${escapeHtml(seq)}</span>` : ""}
       </div>`
    : "";

  shadow.innerHTML = `
    ${css}
    <style>
      .w.is-bleed { overflow: hidden; background: var(--surface-sunken); }
      .w.is-bleed > .tiles { position: absolute; inset: 0; display: flex;
        flex-direction: ${pairLayout === "column" ? "column" : "row"}; gap: ${gap}px; }
      .w.is-bleed > .tiles.paired { background: ${divider}; }
      .tile { position: relative; flex: 1; min-width: 0; min-height: 0; overflow: hidden; }
      .tile > img.photo { position: relative; width: 100%; height: 100%;
        object-fit: ${OBJECT_FIT[scale]}; display: block; }
      .tile > img.backdrop {
        position: absolute; inset: 0; width: 100%; height: 100%;
        object-fit: cover; filter: blur(14px) brightness(0.82);
        transform: scale(1.08);
      }
      .img-overlay { justify-content: space-between; gap: var(--space-2); }
      .img-overlay .seq { flex: none; font-variant-numeric: tabular-nums; }
      .img-overlay .sub { font-size: calc(var(--fs-caption) * ${capScale}); }
      /* Date, place and album together are often wider than a small cell:
         the caption wraps instead of being cut short. */
      .img-overlay .cap { white-space: normal; overflow-wrap: anywhere; }
      .img-overlay.at-right { align-items: flex-end; }
      .img-overlay.at-right .sub { max-width: 100%; text-align: right; }
      .img-overlay.at-top { inset: 0 0 auto 0;
        background: linear-gradient(to bottom, rgba(0, 0, 0, 0.6), transparent 80%); }
    </style>
    <div class="w is-bleed" data-widget="picture_google_album">
      <div class="tiles${paired ? " paired" : ""}">${urls.map(tile).join("")}</div>
      ${overlay}
    </div>`;
}
