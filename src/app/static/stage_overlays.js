// Canvas coordinates in the caller's CSS-pixel coordinate system.
// geom: {left, right, top, bottom, x(barIndex), y(price)}. Indices address the full series.
(() => {
  "use strict";
  function clipped(ctx, g, paint) {
    ctx.save();
    try {
      ctx.beginPath();
      ctx.rect(g.left, g.top, g.right - g.left, g.bottom - g.top);
      ctx.clip();
      ctx.lineWidth = 1.5;
      ctx.setLineDash([]);
      paint();
    } finally {
      ctx.restore();
    }
  }

  // Each signal supplies side, signal_idx, signal_price and optional fill_idx, fill_price.
  function drawStrategySignals(ctx, geom, signals) {
    clipped(ctx, geom, () => {
      for (const s of signals) {
        if (!["buy", "sell"].includes(s.side)) continue;
        const up = s.side === "buy";
        ctx.fillStyle = ctx.strokeStyle = up ? "#23b88d" : "#ee7569";
        if (Number.isInteger(s.signal_idx) && Number.isFinite(s.signal_price)) {
          ctx.beginPath();
          ctx.arc(geom.x(s.signal_idx), geom.y(s.signal_price), 4, 0, 2 * Math.PI);
          ctx.stroke();
        }
        if (!Number.isInteger(s.fill_idx) || !Number.isFinite(s.fill_price)) continue;
        const x = geom.x(s.fill_idx), y = geom.y(s.fill_price), dy = up ? -5 : 5;
        ctx.beginPath();
        ctx.moveTo(x, y + dy);
        ctx.lineTo(x - 5, y - dy);
        ctx.lineTo(x + 5, y - dy);
        ctx.closePath();
        ctx.fill();
      }
    });
  }

  // stopPlan supplies stop_price, invalidation_label and precomputed review_idx.
  function drawThreeStateStop(ctx, geom, stopPlan) {
    if (!stopPlan) return;
    clipped(ctx, geom, () => {
      ctx.strokeStyle = "#df655e";
      ctx.fillStyle = "#923c39";
      ctx.font = "12px sans-serif";
      if (Number.isFinite(stopPlan.stop_price)) {
        const y = geom.y(stopPlan.stop_price);
        ctx.beginPath();
        ctx.moveTo(geom.left, y);
        ctx.lineTo(geom.right, y);
        ctx.stroke();
      }
      if (stopPlan.invalidation_label) ctx.fillText(stopPlan.invalidation_label, geom.left + 5, geom.top + 16);
      if (!Number.isInteger(stopPlan.review_idx)) return;
      const x = geom.x(stopPlan.review_idx);
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(x, geom.top);
      ctx.lineTo(x, geom.bottom);
      ctx.stroke();
      ctx.fillText("T+5", x + 3, geom.bottom - 4);
    });
  }

  // x(i) returns a bar centre and supports the slot immediately beyond the last bar.
  function drawBlindReplayCurtain(ctx, geom, cutoffIdx) {
    if (!Number.isInteger(cutoffIdx)) return;
    clipped(ctx, geom, () => {
      const boundary = (geom.x(cutoffIdx) + geom.x(cutoffIdx + 1)) / 2;
      const x = Math.max(geom.left, boundary);
      if (x >= geom.right) return;
      ctx.fillStyle = "rgba(38,47,61,0.76)";
      ctx.fillRect(x, geom.top, geom.right - x, geom.bottom - geom.top);
      ctx.fillStyle = "#fff";
      ctx.font = "12px sans-serif";
      ctx.fillText("🔒 未来已遮蔽", x + 6, geom.top + 18);
    });
  }
  window.StageOverlays = Object.freeze({drawStrategySignals, drawThreeStateStop, drawBlindReplayCurtain});
})();
