/**
 * Vertical Rhythm Grid Protocol (VRGP v1.0)
 * Hybrid Snap Fallback (Safari/Firefox when CSS calc-size() is unavailable)
 * + Figma-Style Visual Debug Overlay & Live DOM Auditor (Shift+G or ?vr-grid=1)
 */
(function () {
  'use strict';

  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return;
  }

  var DEBUG_ROOT_ID = '__vr_debug_root';
  var DEBUG_HUD_ID = '__vr_debug_hud';
  var STORAGE_KEY = 'vr-debug';
  var TOLERANCE_PX = 0.5;

  var state = {
    debugOpen: false,
    showGrid: true,
    showCols: true,
    showAtom: false,
    showAudit: true,
    isSnapping: false,
    snapRaf: 0,
    overlayRaf: 0,
    resizeObserver: null,
    docResizeObserver: null
  };

  function supportsNativeCalcSize() {
    return (
      typeof CSS !== 'undefined' &&
      typeof CSS.supports === 'function' &&
      CSS.supports('block-size', 'calc-size(auto, round(up, size, 16px))')
    );
  }

  function measureCssLength(expr, fallbackPx) {
    if (!document.body) return fallbackPx;
    var probe = document.createElement('div');
    probe.style.cssText =
      'position:fixed;top:-9999px;left:-9999px;visibility:hidden;pointer-events:none;' +
      'padding:0;margin:0;border:0;height:' + expr + ';';
    document.body.appendChild(probe);
    var measured = probe.getBoundingClientRect().height;
    probe.remove();
    return measured > 0 ? measured : fallbackPx;
  }

  function getMetrics() {
    var rootStyle = getComputedStyle(document.documentElement);
    var atom = measureCssLength('var(--vr-u, 4px)', 4);
    var step = measureCssLength('var(--vr-step, 16px)', 16);
    var gutter = measureCssLength('var(--vr-gutter, 32px)', 32);
    var padX = measureCssLength('var(--vr-pad-x, 32px)', 32);
    var rawMaxW = rootStyle.getPropertyValue('--vr-max-w').trim();
    var maxW = rawMaxW && rawMaxW !== 'none' ? measureCssLength('var(--vr-max-w, 1440px)', 1440) : 1440;
    var colsRaw = parseInt(rootStyle.getPropertyValue('--vr-cols').trim(), 10);
    var cols = Number.isFinite(colsRaw) && colsRaw > 0 ? colsRaw : 4;

    return {
      atom: roundTo(atom, 2),
      step: roundTo(step, 2),
      cols: cols,
      gutter: roundTo(gutter, 2),
      padX: roundTo(padX, 2),
      maxW: roundTo(maxW, 2),
      nativeCalcSize: supportsNativeCalcSize()
    };
  }

  function roundTo(num, decimals) {
    var factor = Math.pow(10, decimals || 2);
    return Math.round(num * factor) / factor;
  }

  function signedMod(val, unit) {
    if (!unit || unit <= 0) return 0;
    var rem = ((val % unit) + unit) % unit;
    if (rem > unit / 2) rem -= unit;
    return roundTo(rem, 2);
  }

  function formatSelector(el) {
    if (!el || !el.tagName) return 'unknown';
    var name = el.tagName.toLowerCase();
    if (el.id) name += '#' + el.id;
    if (typeof el.className === 'string' && el.className.trim()) {
      var classes = el.className
        .trim()
        .split(/\s+/)
        .slice(0, 2)
        .join('.');
      if (classes) name += '.' + classes;
    }
    return name;
  }

  /* ------------------------------------------------------------------------
     Part A: Hybrid Snap Fallback (active only when calc-size() is unsupported)
     ------------------------------------------------------------------------ */
  function snapAll() {
    var nativeSupported = supportsNativeCalcSize();
    if (nativeSupported) {
      return { active: false, reason: 'native-calc-size', snapped: 0 };
    }

    var targets = document.querySelectorAll('[data-vr-snap]');
    if (!targets.length) {
      return { active: true, snapped: 0 };
    }

    var metrics = getMetrics();
    var snappedCount = 0;
    state.isSnapping = true;

    try {
      for (var i = 0; i < targets.length; i++) {
        var el = targets[i];
        var mode = el.getAttribute('data-vr-snap');
        var unit = mode === 'atom' ? metrics.atom : metrics.step;
        if (!unit || unit <= 0) continue;

        el.style.minBlockSize = '';
        var rect = el.getBoundingClientRect();
        if (rect.height <= 0 || rect.width <= 0) continue;

        var targetHeight = Math.ceil((rect.height - TOLERANCE_PX) / unit) * unit;
        if (targetHeight > rect.height + TOLERANCE_PX) {
          el.style.minBlockSize = roundTo(targetHeight, 2) + 'px';
          snappedCount++;
        }
      }
    } finally {
      requestAnimationFrame(function () {
        state.isSnapping = false;
      });
    }

    return { active: true, snapped: snappedCount };
  }

  function scheduleSnap() {
    if (state.isSnapping || state.snapRaf) return;
    state.snapRaf = requestAnimationFrame(function () {
      state.snapRaf = 0;
      snapAll();
      if (state.debugOpen) scheduleOverlayRender();
    });
  }

  function initSnapObservers() {
    if (supportsNativeCalcSize()) return;
    var targets = document.querySelectorAll('[data-vr-snap]');
    if (!targets.length) return;

    if (typeof ResizeObserver === 'function') {
      if (state.resizeObserver) state.resizeObserver.disconnect();
      state.resizeObserver = new ResizeObserver(function () {
        if (!state.isSnapping) scheduleSnap();
      });
      for (var i = 0; i < targets.length; i++) {
        state.resizeObserver.observe(targets[i]);
      }
    }
  }

  /* ------------------------------------------------------------------------
     Part B: Live Rhythm Auditor
     ------------------------------------------------------------------------ */
  function isDebugElement(el) {
    if (!el) return false;
    return !!(
      el.id === DEBUG_ROOT_ID ||
      el.id === DEBUG_HUD_ID ||
      (el.closest && (el.closest('#' + DEBUG_ROOT_ID) || el.closest('#' + DEBUG_HUD_ID)))
    );
  }

  function isAuditableElement(el) {
    if (!el || isDebugElement(el)) return false;
    var style = getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (style.position === 'fixed' || style.position === 'sticky') return false;
    var rect = el.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1) return false;
    return true;
  }

  function audit(customSelector) {
    var metrics = getMetrics();
    var selector =
      customSelector ||
      'header, main, section, article, footer, nav, aside, figure, [data-vr-audit], [data-vr-snap], .vr-grid > *';
    var candidates = document.querySelectorAll(selector);
    var seen = typeof Set === 'function' ? new Set() : null;

    var total = 0;
    var passed = 0;
    var issues = [];

    for (var i = 0; i < candidates.length; i++) {
      var el = candidates[i];
      if (seen) {
        if (seen.has(el)) continue;
        seen.add(el);
      }
      if (!isAuditableElement(el)) continue;

      var rect = el.getBoundingClientRect();
      var top = roundTo(rect.top + window.scrollY, 2);
      var height = roundTo(rect.height, 2);
      var isAtomOnly = el.getAttribute('data-vr-snap') === 'atom';
      var unit = isAtomOnly ? metrics.atom : metrics.step;

      var topDrift = signedMod(top, unit);
      var heightDrift = signedMod(height, unit);
      var atomAligned =
        Math.abs(signedMod(top, metrics.atom)) <= TOLERANCE_PX &&
        Math.abs(signedMod(height, metrics.atom)) <= TOLERANCE_PX;

      total++;
      if (Math.abs(topDrift) <= TOLERANCE_PX && Math.abs(heightDrift) <= TOLERANCE_PX) {
        passed++;
      } else {
        issues.push({
          selector: formatSelector(el),
          top: top,
          height: height,
          left: roundTo(rect.left + window.scrollX, 2),
          width: roundTo(rect.width, 2),
          unit: unit,
          topDrift: topDrift,
          heightDrift: heightDrift,
          atomAligned: atomAligned
        });
      }
    }

    return {
      metrics: metrics,
      total: total,
      passed: passed,
      failed: issues.length,
      issues: issues
    };
  }

  /* ------------------------------------------------------------------------
     Part C: Figma-Style Visual Debug Overlay & HUD
     ------------------------------------------------------------------------ */
  function ensureOverlayElements() {
    var root = document.getElementById(DEBUG_ROOT_ID);
    if (!root) {
      root = document.createElement('div');
      root.id = DEBUG_ROOT_ID;
      root.setAttribute('aria-hidden', 'true');
      root.style.cssText =
        'position:absolute;top:0;left:0;width:100%;pointer-events:none;z-index:2147483640;overflow:hidden;';
      document.body.appendChild(root);
    }

    var hud = document.getElementById(DEBUG_HUD_ID);
    if (!hud) {
      hud = document.createElement('div');
      hud.id = DEBUG_HUD_ID;
      hud.style.cssText =
        'position:fixed;bottom:16px;right:16px;z-index:2147483647;display:flex;align-items:center;' +
        'gap:6px;padding:8px 10px;border-radius:8px;background:rgba(15,16,20,0.92);' +
        'color:#f3f4f6;font:500 12px/16px ui-monospace,SFMono-Regular,Menlo,monospace;' +
        'box-shadow:0 8px 24px rgba(0,0,0,0.28);backdrop-filter:blur(8px);pointer-events:auto;';
      hud.addEventListener('click', handleHudClick);
      document.body.appendChild(hud);
    }

    return { root: root, hud: hud };
  }

  function handleHudClick(event) {
    var btn = event.target && event.target.closest ? event.target.closest('button[data-vr-action]') : null;
    if (!btn) return;
    var action = btn.getAttribute('data-vr-action');
    if (action === 'grid') state.showGrid = !state.showGrid;
    else if (action === 'cols') state.showCols = !state.showCols;
    else if (action === 'atom') state.showAtom = !state.showAtom;
    else if (action === 'audit') state.showAudit = !state.showAudit;
    else if (action === 'close') {
      toggleDebug(false);
      return;
    }
    renderOverlay();
  }

  function renderHudButton(label, action, active) {
    var bg = active ? '#7c3aed' : '#262833';
    var color = active ? '#ffffff' : '#9ca3af';
    return (
      '<button type="button" data-vr-action="' +
      action +
      '" style="border:0;border-radius:5px;padding:4px 8px;cursor:pointer;font:inherit;background:' +
      bg +
      ';color:' +
      color +
      ';">' +
      label +
      '</button>'
    );
  }

  function renderOverlay() {
    if (!state.debugOpen || !document.body) return;
    var els = ensureOverlayElements();
    var root = els.root;
    var hud = els.hud;

    var report = audit();
    var m = report.metrics;
    var docHeight = Math.max(
      document.documentElement.scrollHeight,
      document.body.scrollHeight,
      window.innerHeight
    );
    root.style.height = docHeight + 'px';

    var html = '';

    // 1. Columns layer (centered max-width container matching Figma 4-col grid)
    if (state.showCols) {
      var colDivs = '';
      for (var c = 0; c < m.cols; c++) {
        colDivs += '<div style="background:rgba(139,92,246,0.06);height:100%;"></div>';
      }
      html +=
        '<div style="position:absolute;inset:0;display:flex;justify-content:center;">' +
        '<div style="width:100%;max-width:' +
        m.maxW +
        'px;padding:0 ' +
        m.padX +
        'px;height:100%;box-sizing:border-box;display:grid;grid-template-columns:repeat(' +
        m.cols +
        ',minmax(0,1fr));column-gap:' +
        m.gutter +
        'px;">' +
        colDivs +
        '</div></div>';
    }

    // 2. Micro 4px atom grid layer
    if (state.showAtom) {
      html +=
        '<div style="position:absolute;inset:0;background-image:' +
        'linear-gradient(to bottom,rgba(139,92,246,0.08) 1px,transparent 1px),' +
        'linear-gradient(to right,rgba(139,92,246,0.08) 1px,transparent 1px);' +
        'background-size:' +
        m.atom +
        'px ' +
        m.atom +
        'px;"></div>';
    }

    // 3. Macro rhythm cell grid layer (16px / preset step)
    if (state.showGrid) {
      html +=
        '<div style="position:absolute;inset:0;background-image:' +
        'linear-gradient(to bottom,rgba(139,92,246,0.22) 1px,transparent 1px),' +
        'linear-gradient(to right,rgba(139,92,246,0.16) 1px,transparent 1px);' +
        'background-size:' +
        m.step +
        'px ' +
        m.step +
        'px;"></div>';
    }

    // 4. Audit failure highlights
    if (state.showAudit && report.issues.length) {
      for (var i = 0; i < report.issues.length; i++) {
        var issue = report.issues[i];
        var parts = [];
        if (Math.abs(issue.topDrift) > TOLERANCE_PX) {
          parts.push('Y ' + (issue.topDrift > 0 ? '+' : '') + issue.topDrift + 'px');
        }
        if (Math.abs(issue.heightDrift) > TOLERANCE_PX) {
          parts.push(
            'H ' +
              issue.height +
              'px (' +
              (issue.heightDrift > 0 ? '+' : '') +
              issue.heightDrift +
              'px)'
          );
        }
        var label = issue.selector + ' | ' + parts.join(' | ');
        html +=
          '<div style="position:absolute;top:' +
          issue.top +
          'px;left:' +
          issue.left +
          'px;width:' +
          issue.width +
          'px;height:' +
          issue.height +
          'px;outline:1.5px dashed #ef4444;outline-offset:-1px;background:rgba(239,68,68,0.05);">' +
          '<span style="position:absolute;top:0;left:0;background:#dc2626;color:#fff;' +
          'font:600 10px/14px ui-monospace,SFMono-Regular,Menlo,monospace;padding:1px 5px;' +
          'border-bottom-right-radius:4px;white-space:nowrap;">' +
          escapeHtml(label) +
          '</span></div>';
      }
    }

    root.innerHTML = html;

    var statusColor = report.failed === 0 ? '#34d399' : '#f87171';
    hud.innerHTML =
      '<span style="color:#c4b5fd;font-weight:700;">VR ' +
      m.step +
      'px</span>' +
      '<span style="color:#9ca3af;">(u:' +
      m.atom +
      'px)</span>' +
      '<span style="color:' +
      statusColor +
      ';padding:0 4px;">&#10003; ' +
      report.passed +
      ' / &#10007; ' +
      report.failed +
      '</span>' +
      renderHudButton('Grid', 'grid', state.showGrid) +
      renderHudButton('Cols', 'cols', state.showCols) +
      renderHudButton('4px', 'atom', state.showAtom) +
      renderHudButton('Audit', 'audit', state.showAudit) +
      renderHudButton('&#10005;', 'close', false);
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function scheduleOverlayRender() {
    if (!state.debugOpen || state.overlayRaf) return;
    state.overlayRaf = requestAnimationFrame(function () {
      state.overlayRaf = 0;
      renderOverlay();
    });
  }

  function removeOverlay() {
    var root = document.getElementById(DEBUG_ROOT_ID);
    var hud = document.getElementById(DEBUG_HUD_ID);
    if (root) root.remove();
    if (hud) hud.remove();
  }

  function toggleDebug(force) {
    var next = typeof force === 'boolean' ? force : !state.debugOpen;
    state.debugOpen = next;
    try {
      sessionStorage.setItem(STORAGE_KEY, next ? '1' : '0');
      if (!next && localStorage.getItem(STORAGE_KEY) === '1') {
        localStorage.setItem(STORAGE_KEY, '0');
      }
    } catch (_) {
      /* ignore storage access errors in private contexts */
    }

    if (next) {
      renderOverlay();
    } else {
      removeOverlay();
    }
    return next;
  }

  function shouldAutoOpenDebug() {
    try {
      var params = new URLSearchParams(window.location.search);
      if (params.get('vr-grid') === '1') return true;
      var sess = sessionStorage.getItem(STORAGE_KEY);
      if (sess === '1') return true;
      if (sess === '0') return false;
      return localStorage.getItem(STORAGE_KEY) === '1';
    } catch (_) {
      return false;
    }
  }

  function handleKeyDown(event) {
    if (!event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key !== 'G' && event.key !== 'g' && event.code !== 'KeyG') return;

    var target = event.target;
    if (
      target &&
      (target.tagName === 'INPUT' ||
        target.tagName === 'TEXTAREA' ||
        target.tagName === 'SELECT' ||
        target.isContentEditable)
    ) {
      return;
    }

    event.preventDefault();
    toggleDebug();
  }

  function boot() {
    snapAll();
    initSnapObservers();

    window.addEventListener('resize', scheduleSnap, { passive: true });
    window.addEventListener('keydown', handleKeyDown);

    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(scheduleSnap);
    }

    if (shouldAutoOpenDebug()) {
      toggleDebug(true);
    }
  }

  window.VRGrid = {
    getMetrics: getMetrics,
    snapAll: snapAll,
    audit: audit,
    toggleDebug: toggleDebug
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    boot();
  }
})();
