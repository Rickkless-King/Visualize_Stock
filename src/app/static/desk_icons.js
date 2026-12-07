// Visualize_Stock 2.0 统一 1.5px 线性 SVG 图标库 & 确定性资产双字母徽标生成
(() => {
  "use strict";

  const svg = (paths, size = 14) =>
    `<svg class="desk-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;

  window.DESK_ICONS = {
    search: svg('<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>'),
    pin: svg('<path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>'),
    ma: svg('<path d="M3 16c3-6 6-8 9-4s6 1 9-6"/><path d="M3 20c4-3 8-4 18-7" stroke-dasharray="2.5 2.5"/>'),
    compare: svg('<path d="M12 5v14"/><path d="M5 12h14"/>'),
    grid1: svg('<rect x="3" y="3" width="18" height="18" rx="2"/>'),
    grid2: svg('<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M12 3v18"/>'),
    grid4: svg('<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M12 3v18"/><path d="M3 12h18"/>'),
    candle: svg('<path d="M9 5v4"/><rect x="7" y="9" width="4" height="6" rx="0.5"/><path d="M9 15v4"/><path d="M17 4v3"/><rect x="15" y="7" width="4" height="8" rx="0.5"/><path d="M17 15v4"/>'),
    line: svg('<path d="M3 17l6-6 4 4 8-8"/>'),
    risk: svg('<path d="M4 6h16"/><path d="M4 12h16"/><path d="M4 18h16"/><circle cx="9" cy="6" r="1.5" fill="currentColor"/><circle cx="15" cy="18" r="1.5" fill="currentColor"/>'),
    eye: svg('<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="2.5"/>'),
    trash: svg('<path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/>'),
    history: svg('<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>'),
    plus: svg('<path d="M12 5v14"/><path d="M5 12h14"/>'),
    edit: svg('<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>'),
    attach: svg('<path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/>'),
    send: svg('<path d="M22 2 11 13"/><path d="m22 2-7 20-4-9-9-4Z"/>'),
    expand: svg('<path d="M15 3h6v6"/><path d="M9 21H3v-6"/><path d="M21 3l-6 6"/><path d="M3 21l6-6"/>'),
    shrink: svg('<path d="M4 14h6v6"/><path d="M20 10h-6V4"/><path d="M14 10l6-6"/><path d="M4 20l6-6"/>'),
    sun: svg('<circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/>'),
    moon: svg('<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>'),
    key: svg('<circle cx="7.5" cy="15.5" r="4.5"/><path d="m11 12 9-9"/><path d="m18 5 2 2"/><path d="m15 8 2 2"/>'),
    drawerUp: svg('<path d="m18 15-6-6-6 6"/>'),
    drawerDown: svg('<path d="m6 9 6 6 6-6"/>'),
    close: svg('<path d="M18 6 6 18"/><path d="m6 6 12 12"/>'),
    chevronLeft: svg('<path d="m15 18-6-6 6-6"/>'),
    chevronRight: svg('<path d="m9 18 6-6-6-6"/>'),
    external: svg('<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>', 12),
    bolt: svg('<path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/>', 13),
    check: svg('<path d="M20 6 9 17l-5-5"/>', 11),
  };

  window.buildAssetMonogramDataUrl = function buildAssetMonogramDataUrl(ticker, brandColor) {
    const clean = String(ticker || "VS").replace(/^US:|^OKX:/, "").split("-")[0].slice(0, 2).toUpperCase() || "VS";
    const bg = /^#[0-9a-fA-F]{6}$/.test(String(brandColor || "")) ? brandColor : "#2563eb";
    const svgXml = `<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40" viewBox="0 0 40 40"><circle cx="20" cy="20" r="20" fill="${bg}"/><text x="50%" y="54%" dominant-baseline="middle" text-anchor="middle" fill="#ffffff" font-family="system-ui,sans-serif" font-size="14" font-weight="700">${clean}</text></svg>`;
    return "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svgXml);
  };
})();
