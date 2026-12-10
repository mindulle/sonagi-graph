#!/usr/bin/env python3
"""Canonical Live Design Audit Gate (Batch 3).

Runs headless Chromium via Playwright across configurable routes, viewports
(1440x900, 768x1024, 390x844), query languages (?lang=ko/?lang=en), and
themes (light/dark), emitting deterministic `dom_audit.json`.

Profiles:
- `webgl`: SwiftShader WebGL enabled, captures via CDP `Page.captureScreenshot`,
  verifies non-zero `<canvas>` and `stddev >= 8.0` non-blank output.
- `dom_static`: launches with `--disable-gpu` for fast DOM/CSS/layout audit.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from PIL import Image, ImageStat

DEFAULT_VIEWPORTS: Tuple[Tuple[str, int, int, int], ...] = (
    ("1440", 1440, 900, 1),
    ("768", 768, 1024, 1),
    ("390", 390, 844, 2),
)

DEFAULT_LEAK_PATTERNS: Tuple[str, ...] = (
    r"MDS-\d+",
    r"GRAPH-\d+",
    r"/home/ubuntu/",
)

DEFAULT_KO_CHROME_ALLOWLIST: Tuple[str, ...] = (
    "KO",
    "EN",
    "KR",
    "US",
    "UI",
    "UX",
    "MDS",
    "API",
    "URL",
    "SVG",
    "PDF",
    "PNG",
    "JPG",
    "HTML",
    "CSS",
    "JS",
    "TS",
    "HUD",
    "CTA",
    "AI",
    "LLM",
    "GitHub",
    "Figma",
    "Sonagi",
    "Mindulle",
    "Atelier",
)

COMMON_CHROMIUM_ARGS: Tuple[str, ...] = (
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-features=AsyncDns",
    "--disable-quic",
)

WEBGL_CHROMIUM_ARGS: Tuple[str, ...] = (
    "--enable-webgl",
    "--use-gl=angle",
    "--use-angle=swiftshader",
    "--enable-unsafe-swiftshader",
)

AUDIT_JS = r"""(cfg) => {
  const vw = cfg.vw;
  const vh = cfg.vh;
  const minTapPx = cfg.minTapPx;
  const radiusPx = cfg.radiusPx;
  const isKo = Boolean(cfg.isKo);
  const checkEndState = Boolean(cfg.checkEndState);
  const leakPatterns = cfg.leakPatterns || [];
  const allowlist = new Set((cfg.koChromeAllowlist || []).map(s => String(s).toLowerCase()));

  const docEl = document.documentElement;
  const body = document.body;
  const sw = docEl.scrollWidth;
  const cw = docEl.clientWidth;
  const overflow = sw > cw;
  const scrollHeight = Math.max(
    body ? body.scrollHeight : 0,
    docEl.scrollHeight
  );
  const fitsInViewport = scrollHeight <= vh;

  const isVisible = (el) => {
    if (!el) return false;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) <= 0.01) {
      return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };

  // Document-space geometry (#159). `getBoundingClientRect()` is viewport relative,
  // so the scroll offset is added here once. `scrollY` is also reported per entry so
  // the crop layer can document/verify the CSS px -> device px mapping.
  const scrollY = Math.round(window.scrollY || window.pageYOffset || 0);
  const scrollX = Math.round(window.scrollX || window.pageXOffset || 0);
  const rectOf = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 && r.height <= 0) return null;
    return {
      x: Math.round(r.left + scrollX),
      y: Math.round(r.top + scrollY),
      w: Math.round(r.width),
      h: Math.round(r.height),
    };
  };
  const unionRect = (ra, rb) => {
    if (!ra) return rb || null;
    if (!rb) return ra;
    const x = Math.min(ra.x, rb.x);
    const y = Math.min(ra.y, rb.y);
    const right = Math.max(ra.x + ra.w, rb.x + rb.w);
    const bottom = Math.max(ra.y + ra.h, rb.y + rb.h);
    return { x, y, w: right - x, h: bottom - y };
  };

  // Fonts
  const fontList = [...document.fonts];
  const fontsTotal = fontList.length;
  const fontsLoaded = fontList.filter(f => f.status === 'loaded').length;
  const fontsError = fontList.filter(f => f.status === 'error').length;
  const fontsReady = fontsError === 0 && (fontsTotal === 0 || document.fonts.status === 'loaded' || fontsLoaded > 0);

  // Broken images
  const brokenImages = [...document.querySelectorAll('img')]
    .filter(img => {
      const cs = getComputedStyle(img);
      if (cs.display === 'none' || cs.visibility === 'hidden') return false;
      return !img.complete || img.naturalWidth === 0;
    })
    .slice(0, 20)
    .map(img => ({
      src: (img.currentSrc || img.getAttribute('src') || '').slice(0, 120),
      alt: (img.getAttribute('alt') || '').slice(0, 40),
      rect: rectOf(img),
    }));

  // Duplicate H1
  const visibleH1s = [...document.querySelectorAll('h1')].filter(isVisible);
  const h1Count = visibleH1s.length;
  const duplicateH1 = h1Count > 1;
  const h1Texts = visibleH1s.slice(0, 5).map(el => (el.innerText || '').trim().slice(0, 60));

  // Clipping check (overflow hidden/clip containers + root viewport clipping)
  const docCs = getComputedStyle(docEl);
  const bodyCs = body ? getComputedStyle(body) : null;
  const rootHidden = (
    (docCs.overflowY === 'hidden' || docCs.overflowY === 'clip') ||
    (bodyCs && (bodyCs.overflowY === 'hidden' || bodyCs.overflowY === 'clip'))
  );
  const clippedContainers = [];
  for (const el of document.querySelectorAll('main, section, article, div, header, footer, nav, aside')) {
    if (!isVisible(el)) continue;
    if (el.getAttribute('aria-hidden') === 'true') continue;
    const cs = getComputedStyle(el);
    const clipY = (cs.overflowY === 'hidden' || cs.overflowY === 'clip') && el.scrollHeight > el.clientHeight + 2;
    const clipX = (cs.overflowX === 'hidden' || cs.overflowX === 'clip') && el.scrollWidth > el.clientWidth + 2;
    if ((clipY || clipX) && (el.innerText || '').trim().length > 0) {
      if (clippedContainers.length < 15) {
        clippedContainers.push({
          tag: el.tagName,
          id: el.id || '',
          className: String(el.className || '').slice(0, 60),
          scrollW: el.scrollWidth,
          clientW: el.clientWidth,
          scrollH: el.scrollHeight,
          clientH: el.clientHeight,
          rect: rectOf(el),
        });
      }
    }
  }
  const belowFoldClipped = [];
  if (fitsInViewport) {
    for (const el of document.querySelectorAll('h1, h2, h3, p, a, button, img')) {
      if (!isVisible(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.bottom > vh + 2 || r.right > vw + 2) {
        if (belowFoldClipped.length < 15) {
          belowFoldClipped.push({
            tag: el.tagName,
            text: (el.innerText || '').trim().slice(0, 32),
            bottom: Math.round(r.bottom),
            right: Math.round(r.right),
            rect: rectOf(el),
          });
        }
      }
    }
  }
  const rootOverflowHiddenClipping = Boolean(
    rootHidden && (scrollHeight > vh + 2 || belowFoldClipped.length > 0)
  );
  const clippingDetected = (
    rootOverflowHiddenClipping ||
    clippedContainers.length > 0 ||
    belowFoldClipped.length > 0
  );

  // Computed CSS parity: radius_px, Korean word-break: keep-all, tap targets, micro-text
  const radiusMismatches = [];
  let radiusCheckedCount = 0;
  if (radiusPx !== null && radiusPx !== undefined) {
    const radiusEls = document.querySelectorAll(
      '[data-radius], button, a[role="button"], input:not([type="hidden"]), select, textarea, .card, [class*="card"], [class*="btn"]'
    );
    for (const el of radiusEls) {
      if (!isVisible(el)) continue;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      const rawRadius = cs.borderTopLeftRadius || '0px';
      const actualPx = parseFloat(rawRadius);
      if (Number.isNaN(actualPx)) continue;
      const hasExplicit = el.hasAttribute('data-radius');
      // Skip circular/pill elements unless data-radius is explicitly set
      if (!hasExplicit && actualPx >= Math.min(r.width, r.height) / 2 - 1 && actualPx > 20) {
        continue;
      }
      if (!hasExplicit && actualPx === 0 && el.tagName !== 'BUTTON') {
        continue;
      }
      const expected = hasExplicit ? parseFloat(el.getAttribute('data-radius') || String(radiusPx)) : radiusPx;
      radiusCheckedCount++;
      if (Math.abs(actualPx - expected) > 1.0 && radiusMismatches.length < 20) {
        radiusMismatches.push({
          tag: el.tagName,
          text: (el.innerText || '').trim().slice(0, 24),
          expectedPx: expected,
          actualPx: Math.round(actualPx * 100) / 100,
        });
      }
    }
  }
  const radiusChecked = radiusPx !== null && radiusPx !== undefined;

  const hangulRe = /[\uac00-\ud7a3]/;
  const koreanKeepAllMissing = [];
  let koreanTextCount = 0;
  for (const el of document.querySelectorAll('p, h1, h2, h3, h4, h5, h6, li, blockquote, figcaption, td, th')) {
    if (!isVisible(el)) continue;
    const txt = (el.innerText || '').trim();
    if (!hangulRe.test(txt)) continue;
    koreanTextCount++;
    if (txt.length < 4) continue;
    const cs = getComputedStyle(el);
    if (cs.wordBreak !== 'keep-all') {
      if (koreanKeepAllMissing.length < 20) {
        koreanKeepAllMissing.push({
          tag: el.tagName,
          text: txt.slice(0, 32),
          wordBreak: cs.wordBreak,
        });
      }
    }
  }
  const koreanWordBreakOk = koreanTextCount > 0 ? koreanKeepAllMissing.length === 0 : null;

  const smallTargets = [];
  let smallTargetCount = 0;
  for (const el of document.querySelectorAll('a, button, [role="button"], input:not([type="hidden"]), select, textarea')) {
    if (!isVisible(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < minTapPx || r.height < minTapPx) {
      smallTargetCount++;
      if (smallTargets.length < 20) {
        smallTargets.push({
          tag: el.tagName,
          text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 24),
          w: Math.round(r.width),
          h: Math.round(r.height),
          minTapPx,
          rect: rectOf(el),
        });
      }
    }
  }

  let smallTextCount = 0;
  const smallTextSamples = [];
  for (const el of document.querySelectorAll('p, span, a, button, li, td, th, h1, h2, h3, h4, label, small, figcaption')) {
    if (!isVisible(el)) continue;
    const txt = (el.innerText || '').trim();
    if (txt.length <= 2) continue;
    const cs = getComputedStyle(el);
    const fs = parseFloat(cs.fontSize);
    if (!Number.isNaN(fs) && fs < 12.0) {
      smallTextCount++;
      if (smallTextSamples.length < 15) {
        smallTextSamples.push({
          tag: el.tagName,
          text: txt.slice(0, 24),
          fontSize: Math.round(fs * 100) / 100,
          rect: rectOf(el),
        });
      }
    }
  }

  // Leaf text bounding-box collision (ix > 8 && iy > 4)
  const overlaps = [];
  const leafCandidates = [...document.querySelectorAll('h1, h2, h3, h4, p, a, button, span, li')].filter(el => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return (
      r.width > 10 &&
      r.height > 8 &&
      cs.display !== 'none' &&
      cs.visibility !== 'hidden' &&
      parseFloat(cs.opacity) > 0.1 &&
      el.children.length === 0 &&
      (el.innerText || '').trim().length > 2
    );
  });
  for (let i = 0; i < leafCandidates.length; i++) {
    const a = leafCandidates[i].getBoundingClientRect();
    for (let j = i + 1; j < leafCandidates.length; j++) {
      const b = leafCandidates[j].getBoundingClientRect();
      const ix = Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left));
      const iy = Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
      if (ix > 8 && iy > 4 && !leafCandidates[i].contains(leafCandidates[j]) && !leafCandidates[j].contains(leafCandidates[i])) {
        if (overlaps.length < 15) {
          const aRect = rectOf(leafCandidates[i]);
          const bRect = rectOf(leafCandidates[j]);
          overlaps.push({
            a: (leafCandidates[i].innerText || '').trim().slice(0, 32),
            b: (leafCandidates[j].innerText || '').trim().slice(0, 32),
            ix: Math.round(ix),
            iy: Math.round(iy),
            rect: unionRect(aRect, bRect),
            aRect,
            bRect,
          });
        }
      }
    }
  }

  // Internal ID / command leak regex
  const bodyText = body ? (body.innerText || '') : '';
  const internalLeaks = [];
  for (const pat of leakPatterns) {
    try {
      const re = new RegExp(pat, 'g');
      let m;
      while ((m = re.exec(bodyText)) !== null && internalLeaks.length < 20) {
        const start = Math.max(0, m.index - 16);
        const end = Math.min(bodyText.length, m.index + m[0].length + 16);
        internalLeaks.push({
          pattern: pat,
          match: m[0],
          context: bodyText.slice(start, end).replace(/\s+/g, ' ').trim(),
        });
      }
    } catch (_err) {
      // ignore invalid regex
    }
  }

  // Scroll-threshold: end-state primary Act heading opacity >= 0.85.
  // Only measured when the caller scrolls to the end state (frac >= 0.85).
  const lowOpacityHeadings = [];
  let endStateHeadingCount = 0;
  if (checkEndState) {
    const primaryHeadings = [...document.querySelectorAll('[data-act-heading], main h1, main h2, article h1, h1')].filter(el => {
      const cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.visibility === 'hidden') return false;
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) return false;
      // Inspect headings that are either in/near the viewport or marked data-act-heading
      const inViewport = r.bottom > 0 && r.top < vh;
      return el.hasAttribute('data-act-heading') || inViewport;
    });
    endStateHeadingCount = primaryHeadings.length;
    for (const h of primaryHeadings) {
      const op = parseFloat(getComputedStyle(h).opacity);
      if (!Number.isNaN(op) && op < 0.85 && lowOpacityHeadings.length < 10) {
        lowOpacityHeadings.push({
          tag: h.tagName,
          text: (h.innerText || '').trim().slice(0, 40),
          opacity: Math.round(op * 1000) / 1000,
        });
      }
    }
  }
  const endStateHeadingOpacityOk = checkEndState
    ? (endStateHeadingCount > 0 ? lowOpacityHeadings.length === 0 : null)
    : null;

  // HUD vs Pill stepper sync
  const hudEl = document.querySelector('[data-hud-step], [data-hud-active]');
  const pillEl = document.querySelector(
    '[data-stepper-pill][aria-current], [data-stepper-pill][aria-selected="true"], [data-stepper-pill].active, [data-stepper-pill][data-active="true"], [data-pill-step]'
  );
  let stepperSyncPresent = false;
  let stepperSyncOk = null;
  let stepperSyncDetail = null;
  if (hudEl && pillEl) {
    stepperSyncPresent = true;
    const hudVal = (hudEl.getAttribute('data-hud-step') || hudEl.getAttribute('data-hud-active') || hudEl.innerText || '').trim();
    const pillVal = (pillEl.getAttribute('data-stepper-pill') || pillEl.getAttribute('data-pill-step') || pillEl.getAttribute('data-step') || pillEl.innerText || '').trim();
    if (hudVal && pillVal && hudVal.toLowerCase() !== pillVal.toLowerCase()) {
      stepperSyncOk = false;
      stepperSyncDetail = { hud: hudVal, pill: pillVal };
    }
  }

  // Scrim / overlay contrast
  const parseRgba = (str) => {
    if (!str) return null;
    const m = str.match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*[,/]\s*([\d.]+%?))?\s*\)/i);
    if (!m) return null;
    let a = 1.0;
    if (m[4] !== undefined) {
      a = m[4].endsWith('%') ? parseFloat(m[4]) / 100.0 : parseFloat(m[4]);
    }
    return { r: parseFloat(m[1]), g: parseFloat(m[2]), b: parseFloat(m[3]), a };
  };
  const compositeOver = (fg, bg) => {
    const a = fg.a;
    return {
      r: fg.r * a + bg.r * (1 - a),
      g: fg.g * a + bg.g * (1 - a),
      b: fg.b * a + bg.b * (1 - a),
      a: 1.0,
    };
  };
  const relLum = (c) => {
    const lin = (v) => {
      const s = v / 255.0;
      return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * lin(c.r) + 0.7152 * lin(c.g) + 0.0722 * lin(c.b);
  };
  const contrastRatio = (c1, c2) => {
    const l1 = relLum(c1);
    const l2 = relLum(c2);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };
  const resolveEffectiveBg = (el) => {
    const chain = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const bg = parseRgba(getComputedStyle(cur).backgroundColor);
      if (bg && bg.a > 0) chain.unshift(bg);
      cur = cur.parentElement;
    }
    let acc = { r: 255, g: 255, b: 255, a: 1 };
    for (const layer of chain) {
      acc = compositeOver(layer, acc);
    }
    return acc;
  };
  const scrimContrastFailures = [];
  const scrimHosts = document.querySelectorAll('[data-scrim], [class*="scrim"], [class*="overlay"], [data-over-scrim]');
  for (const host of scrimHosts) {
    if (!isVisible(host)) continue;
    const textTargets = host.matches('h1,h2,h3,h4,p,span,a,button')
      ? [host]
      : [...host.querySelectorAll('h1, h2, h3, h4, p, span, a, button')];
    for (const tel of textTargets) {
      if (!isVisible(tel)) continue;
      if (tel.children.length > 0 && (tel.innerText || '').trim().length === 0) continue;
      const txt = (tel.innerText || '').trim();
      if (!txt) continue;
      const cs = getComputedStyle(tel);
      const fg = parseRgba(cs.color);
      if (!fg) continue;
      const bg = resolveEffectiveBg(tel);
      const ratio = contrastRatio(fg.a < 1 ? compositeOver(fg, bg) : fg, bg);
      const fs = parseFloat(cs.fontSize) || 16;
      const fw = parseInt(cs.fontWeight, 10) || 400;
      const isLarge = fs >= 24 || (fs >= 18.66 && fw >= 700);
      const minRatio = isLarge ? 3.0 : 4.5;
      if (ratio < minRatio && scrimContrastFailures.length < 15) {
        scrimContrastFailures.push({
          tag: tel.tagName,
          text: txt.slice(0, 32),
          ratio: Math.round(ratio * 100) / 100,
          required: minRatio,
          rect: rectOf(tel),
        });
      }
    }
  }
  const scrimContrastOk = scrimHosts.length > 0 ? scrimContrastFailures.length === 0 : null;
  const scrimHostsCount = scrimHosts.length;

  // ?lang=ko chrome purity
  const koChromeUntranslated = [];
  const docLang = (docEl.getAttribute('lang') || '').toLowerCase();
  if (isKo || docLang.startsWith('ko')) {
    const asciiPhraseRe = /\b[A-Za-z]{3,}(?:\s+[A-Za-z]{2,}){1,}\b/;
    const chromeNodes = document.querySelectorAll('header a, header button, header span, nav a, nav button, footer a, footer p, [data-chrome]');
    for (const el of chromeNodes) {
      if (!isVisible(el)) continue;
      if (el.children.length > 0) continue;
      const txt = (el.innerText || '').trim();
      if (!txt || hangulRe.test(txt)) continue;
      if (/^[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}$/.test(txt) || /^https?:\/\//.test(txt)) continue;
      const words = txt.split(/\s+/).filter(Boolean);
      const nonAllowlisted = words.filter(w => !allowlist.has(w.toLowerCase()));
      if (nonAllowlisted.length >= 2 && asciiPhraseRe.test(txt)) {
        if (koChromeUntranslated.length < 15) {
          koChromeUntranslated.push({
            tag: el.tagName,
            text: txt.slice(0, 48),
          });
        }
      }
    }
  }
  const koChromePurityOk = (isKo || docLang.startsWith('ko')) ? koChromeUntranslated.length === 0 : null;

  // Canvas / WebGL check
  const canvases = [...document.querySelectorAll('canvas')].filter(c => {
    const r = c.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && c.width > 0 && c.height > 0;
  });

  // Keyboard reachability: clickable non-native elements that cannot receive focus.
  const clickableNonFocusable = [];
  for (const el of document.querySelectorAll('[onclick], [role="button"], [role="link"]')) {
    if (!isVisible(el)) continue;
    const tag = el.tagName.toLowerCase();
    if (tag === 'button' || tag === 'a' || tag === 'input' || tag === 'select' || tag === 'textarea') continue;
    const tabindex = el.getAttribute('tabindex');
    const hasKeyHandler = Boolean(el.getAttribute('onkeydown') || el.getAttribute('onkeyup'));
    if ((tabindex === null || tabindex === '-1') && !hasKeyHandler) {
      if (clickableNonFocusable.length < 15) {
        clickableNonFocusable.push({
          tag: el.tagName,
          text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 24),
          role: el.getAttribute('role') || '',
        });
      }
    }
  }
  const keyboardReachable = clickableNonFocusable.length === 0 ? null : false;
  const keyboardUnreachable = clickableNonFocusable;

  // Visible focus ring: focus first N tabbable elements, check computed outline/box-shadow.
  const focusRingMissing = [];
  if (cfg.checkFocusRing) {
    const focusables = [...document.querySelectorAll(
      'a[href], button:not([disabled]), input:not([type="hidden"]):not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    )].filter(isVisible).slice(0, 24);
    for (const el of focusables) {
      try {
        el.focus({ preventScroll: true });
      } catch (_err) {
        continue;
      }
      const cs = getComputedStyle(el);
      const outlineW = parseFloat(cs.outlineWidth) || 0;
      const outlineStyle = cs.outlineStyle;
      const hasOutline = outlineStyle !== 'none' && outlineW >= 1 && cs.outlineColor !== 'rgba(0, 0, 0, 0)';
      const hasShadow = cs.boxShadow && cs.boxShadow !== 'none';
      const hasRing = hasOutline || hasShadow;
      if (!hasRing && focusRingMissing.length < 15) {
        focusRingMissing.push({
          tag: el.tagName,
          text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 24),
          outlineStyle,
          outlineWidth: outlineW,
        });
      }
    }
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
  }
  const focusRingVisible = cfg.checkFocusRing
    ? (focusRingMissing.length === 0)
    : null;

  // Accessible name/role: interactive elements with no discernible name.
  const missingAccessibleNames = [];
  for (const el of document.querySelectorAll('a, button, [role="button"], input:not([type="hidden"]), select, textarea')) {
    if (!isVisible(el)) continue;
    const ariaLabel = el.getAttribute('aria-label');
    const labelledBy = el.getAttribute('aria-labelledby');
    const title = el.getAttribute('title');
    const text = (el.innerText || '').trim();
    const alt = el.getAttribute('alt') || '';
    const placeholder = el.getAttribute('placeholder') || '';
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (el.tagName === 'INPUT' && (type === 'submit' || type === 'button')) {
      if (!(el.getAttribute('value') || ariaLabel || text)) {
        if (missingAccessibleNames.length < 15) {
          missingAccessibleNames.push({ tag: el.tagName, type });
        }
      }
      continue;
    }
    if (!(text || ariaLabel || labelledBy || title || alt || placeholder)) {
      if (missingAccessibleNames.length < 15) {
        missingAccessibleNames.push({
          tag: el.tagName,
          role: el.getAttribute('role') || '',
          className: String(el.className || '').slice(0, 40),
        });
      }
    }
  }
  const screenreaderNameRoleOk = missingAccessibleNames.length === 0 ? null : false;

  // Motion is not the sole state indicator: proxies are hidden end-state headings and
  // desynced HUD/pill steppers (state represented only in motion).
  const motionStateOnlyViolations = [];
  if (checkEndState) {
    for (const h of lowOpacityHeadings) {
      motionStateOnlyViolations.push({ kind: 'hidden_end_state_heading', text: h.text, opacity: h.opacity });
    }
  }
  if (stepperSyncPresent && stepperSyncOk === false) {
    motionStateOnlyViolations.push({ kind: 'stepper_desync', detail: stepperSyncDetail });
  }

  // Slop metrics (#160): repeated 3-equal-track card grids + Korean line measure.
  // Grid tracks are read from the resolved computed value (px after layout), so
  // `repeat(3, 1fr)` and `1fr 1fr 1fr` both read as three near-equal tracks.
  const parseTrackSizes = (value) => {
    const parts = [];
    let depth = 0;
    let cur = '';
    for (const ch of String(value || '')) {
      if (ch === '(') depth += 1;
      else if (ch === ')') depth = Math.max(0, depth - 1);
      if (/\s/.test(ch) && depth === 0) {
        if (cur) { parts.push(cur); cur = ''; }
        continue;
      }
      cur += ch;
    }
    if (cur) parts.push(cur);
    return parts
      .map(tok => {
        const m = tok.match(/^(-?[\d.]+)px$/);
        return m ? parseFloat(m[1]) : NaN;
      })
      .filter(n => Number.isFinite(n));
  };
  const isThreeEqualTrack = (el) => {
    if (!el || el.nodeType !== 1) return false;
    const cs = getComputedStyle(el);
    if (!cs.display || cs.display.indexOf('grid') === -1) return false;
    const tracks = parseTrackSizes(cs.gridTemplateColumns);
    if (tracks.length !== 3) return false;
    const max = Math.max(...tracks);
    const min = Math.min(...tracks);
    return max > 0 && (max - min) <= 1;
  };
  const CARD_LEAF_TAGS = new Set(['h1','h2','h3','h4','h5','h6','p','img','svg','picture','i','button','a','ul','ol','blockquote','hr']);
  const cardSignature = (card) => {
    const parts = [];
    const walk = (node, depth) => {
      if (depth > 3 || parts.length >= 6) return;
      for (const child of node.children) {
        if (!isVisible(child)) continue;
        const tag = child.tagName.toLowerCase();
        let mapped = tag;
        const cls = String(child.getAttribute('class') || '');
        if (tag === 'svg' || tag === 'picture' || tag === 'i') mapped = 'icon';
        else if (tag === 'span' && /icon/i.test(cls)) mapped = 'icon';
        if (CARD_LEAF_TAGS.has(tag) || mapped === 'icon') {
          if (parts.indexOf(mapped) === -1) parts.push(mapped);
          continue;
        }
        walk(child, depth + 1);
        if (parts.length >= 6) return;
      }
    };
    walk(card, 0);
    return parts.join('+');
  };
  const repeatedCardGrids = [];
  const seenGridSections = new Set();
  for (const section of document.querySelectorAll('section, [data-section]')) {
    if (!isVisible(section) || seenGridSections.has(section)) continue;
    const grids = [];
    if (isThreeEqualTrack(section)) grids.push(section);
    for (const gridEl of section.querySelectorAll('div, ul, ol')) {
      if (grids.length >= 6) break;
      if (isThreeEqualTrack(gridEl)) grids.push(gridEl);
    }
    for (const grid of grids) {
      const cards = [...grid.children].filter(isVisible);
      if (cards.length < 3) continue;
      const counts = {};
      for (const card of cards) {
        const sig = cardSignature(card);
        if (!sig) continue;
        counts[sig] = (counts[sig] || 0) + 1;
      }
      let hit = null;
      for (const sig of Object.keys(counts)) {
        if (counts[sig] >= 3) { hit = sig; break; }
      }
      if (!hit) continue;
      seenGridSections.add(section);
      if (repeatedCardGrids.length < 20) {
        repeatedCardGrids.push({
          tag: (section.tagName || 'SECTION').toLowerCase(),
          id: section.id || '',
          signature: hit,
          cards: counts[hit],
          columns: 3,
        });
      }
      break;
    }
  }
  // 1개 섹션만으로는 발견하지 않는다(오탐 방지): 2개 이상 반복될 때만 기록한다.
  if (repeatedCardGrids.length < 2) repeatedCardGrids.length = 0;

  // Korean measure is only meaningful at phone width. Blocks use `height / lineHeight`
  // as a fast deterministic approximation; a per-character Range walk is too slow.
  let koreanMaxCharsPerLine = null;
  let koreanHeadingMaxLines = null;
  let koreanMeasureBlocks = 0;
  if (vw <= 500) {
    const lineHeightOf = (el, cs) => {
      const lh = parseFloat(cs.lineHeight);
      if (Number.isFinite(lh) && lh > 0) return lh;
      return (parseFloat(cs.fontSize) || 16) * 1.5;
    };
    const contentHeightOf = (el, cs) => {
      const r = el.getBoundingClientRect();
      const padT = parseFloat(cs.paddingTop) || 0;
      const padB = parseFloat(cs.paddingBottom) || 0;
      return Math.max(0, r.height - padT - padB);
    };
    const headingTags = new Set(['h1', 'h2', 'h3']);
    let nodeCount = 0;
    for (const el of document.querySelectorAll('p, li, blockquote, figcaption, td, th, h1, h2, h3, h4, h5, h6')) {
      if (nodeCount >= 1500) break;
      nodeCount += 1;
      if (!isVisible(el)) continue;
      const txt = (el.innerText || '').trim();
      if (txt.length < 8 || !hangulRe.test(txt)) continue;
      const cs = getComputedStyle(el);
      const lh = lineHeightOf(el, cs);
      const height = contentHeightOf(el, cs);
      if (height <= 0) continue;
      const lines = Math.max(1, Math.round(height / lh));
      if (headingTags.has(el.tagName.toLowerCase())) {
        if (koreanHeadingMaxLines === null || lines > koreanHeadingMaxLines) {
          koreanHeadingMaxLines = lines;
        }
        continue;
      }
      if (el.children.length > 0) continue;
      koreanMeasureBlocks += 1;
      const charsPerLine = txt.length / lines;
      if (koreanMaxCharsPerLine === null || charsPerLine > koreanMaxCharsPerLine) {
        koreanMaxCharsPerLine = Math.round(charsPerLine * 10) / 10;
      }
    }
  }

  // Cross-route parity hooks
  const headerEl = document.querySelector('header');
  const headerHeight = headerEl && isVisible(headerEl) ? Math.round(headerEl.getBoundingClientRect().height) : 0;
  const navLinks = [...document.querySelectorAll('header a, nav a')].map(a => ({
    text: (a.innerText || '').trim(),
    href: a.getAttribute('href') || '',
  }));
  const bodyFontFamily = bodyCs ? bodyCs.fontFamily : docCs.fontFamily;
  const bodyFontSize = bodyCs ? bodyCs.fontSize : docCs.fontSize;

  // Normalized zoom regions (#159). Deterministic order: kind priority, then DOM order.
  // Coordinates are document-space CSS px; multiply by dpr in Python for native crops.
  // Max 30 regions so dom_audit.json stays reviewable.
  const MAX_REGIONS = 30;
  const regionCounters = {};
  const regions = [];
  const pushRegion = (kind, rect, text, ref) => {
    if (!rect || regions.length >= MAX_REGIONS) return;
    const w = Math.round(rect.w || 0);
    const h = Math.round(rect.h || 0);
    if (w <= 0 && h <= 0) return;
    regionCounters[kind] = (regionCounters[kind] || 0) + 1;
    regions.push({
      id: kind + '-' + regionCounters[kind],
      kind,
      x: Math.round(rect.x || 0),
      y: Math.round(rect.y || 0),
      w,
      h,
      text: String(text || '').slice(0, 48),
      ref,
    });
  };
  for (const item of overlaps) {
    pushRegion('text_overlap', item.rect, (item.a || '') + ' × ' + (item.b || ''), 'overlaps');
  }
  for (const item of scrimContrastFailures) {
    pushRegion('scrim_contrast', item.rect, item.text, 'scrimContrastFailures');
  }
  for (const item of smallTargets) {
    pushRegion('small_target', item.rect, item.text, 'smallTargets');
  }
  for (const item of smallTextSamples) {
    pushRegion('micro_text', item.rect, item.text, 'smallTextSamples');
  }
  for (const item of brokenImages) {
    pushRegion('broken_image', item.rect, item.alt || item.src, 'brokenImages');
  }
  for (const item of clippedContainers) {
    pushRegion('clipping', item.rect, item.tag, 'clippedContainers');
  }
  for (const item of belowFoldClipped) {
    pushRegion('clipping', item.rect, item.text, 'belowFoldClipped');
  }

  return {
    title: document.title,
    scrollWidth: sw,
    clientWidth: cw,
    scrollHeight,
    viewportHeight: vh,
    narrowViewport: vw <= 340,
    overflow,
    fitsInViewport,
    clippingDetected,
    rootOverflowHiddenClipping,
    clippedContainers,
    belowFoldClipped,
    fontsReady,
    fontsLoaded,
    fontsTotal,
    brokenImages,
    h1Count,
    duplicateH1,
    h1Texts,
    radiusMismatches,
    radiusChecked,
    radiusCheckedCount,
    koreanWordBreakOk,
    koreanKeepAllMissing,
    koreanTextCount,
    tapTargetMinPx: minTapPx,
    smallTargetsCount: smallTargetCount,
    smallTargets,
    smallTextCount,
    smallTextSamples,
    overlaps,
    internalLeaks,
    endStateHeadingOpacityOk,
    lowOpacityHeadings,
    endStateHeadingCount,
    stepperSyncPresent,
    stepperSyncOk,
    stepperSyncDetail,
    scrimContrastOk,
    scrimContrastFailures,
    scrimHostsCount,
    koChromePurityOk,
    koChromeUntranslated,
    canvasCount: canvases.length,
    motionStateOnlyViolations,
    keyboardReachable,
    keyboardUnreachable,
    focusRingVisible,
    focusRingMissing,
    screenreaderNameRoleOk,
    missingAccessibleNames,
    navLinks,
    parityMetrics: {
      headerHeight,
      navLinkCount: navLinks.length,
      bodyFontFamily,
      bodyFontSize,
    },
    bodyText: bodyText.slice(0, 20000),
    repeatedCardGrids,
    koreanMaxCharsPerLine,
    koreanHeadingMaxLines,
    koreanMeasureBlocks,
    scrollY,
    regions,
  };
}"""


def _with_query_param(url: str, key: str, value: str) -> str:
    parsed = urlparse(url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    params[key] = value
    return urlunparse(parsed._replace(query=urlencode(params)))


def _join_route(base_url: str, route: str) -> str:
    parsed = urlparse(base_url)
    clean_route = route if route.startswith("/") else f"/{route}"
    return urlunparse(parsed._replace(path=clean_route))


def _slug(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in value).strip("_")
    return cleaned or "home"


def _png_stddev(png_bytes: bytes) -> float:
    with Image.open(io.BytesIO(png_bytes)) as img:
        gray = img.convert("L")
        return round(float(ImageStat.Stat(gray).stddev[0]), 4)


def _cdp_screenshot_bytes(page: Any) -> bytes:
    cdp = page.context.new_cdp_session(page)
    try:
        res = cdp.send("Page.captureScreenshot", {"format": "png"})
        return base64.b64decode(res["data"])
    finally:
        cdp.detach()


def compute_cross_route_parity(entries: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Compare layout/typography parity across crawled routes for each (origin, lang, theme, viewport)."""
    groups: Dict[Tuple[str, str, str, int, int], List[Mapping[str, Any]]] = {}
    for entry in entries:
        if float(entry.get("scrollFraction", 0.0)) > 0.05:
            continue
        parsed = urlparse(str(entry.get("url", "")))
        origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else "local"
        lang = str(entry.get("lang") or "")
        theme = str(entry.get("theme") or "light")
        vp = entry.get("viewport") or {}
        key = (origin, lang, theme, int(vp.get("width", 0)), int(vp.get("height", 0)))
        groups.setdefault(key, []).append(entry)

    deltas: List[Dict[str, Any]] = []
    for (origin, lang, theme, vw, vh), grp in sorted(groups.items()):
        routes = sorted({str(item.get("route", "/")) for item in grp})
        if len(routes) < 2:
            continue
        baseline = grp[0]
        base_pm = baseline.get("parityMetrics") or {}
        for item in grp[1:]:
            pm = item.get("parityMetrics") or {}
            diffs: Dict[str, Any] = {}
            for field in ("bodyFontFamily", "bodyFontSize", "navLinkCount"):
                if pm.get(field) != base_pm.get(field):
                    diffs[field] = {
                        "baseline": base_pm.get(field),
                        "actual": pm.get(field),
                    }
            base_hh = int(base_pm.get("headerHeight") or 0)
            act_hh = int(pm.get("headerHeight") or 0)
            if abs(act_hh - base_hh) > 4:
                diffs["headerHeight"] = {"baseline": base_hh, "actual": act_hh}
            if diffs:
                deltas.append(
                    {
                        "group": f"{origin} lang={lang or 'default'} theme={theme} {vw}x{vh}",
                        "baselineRoute": baseline.get("route"),
                        "route": item.get("route"),
                        "diffs": diffs,
                    }
                )
    return {
        "consistent": len(deltas) == 0,
        "deltas": deltas,
    }


def summarize_audit(
    entries: Sequence[Mapping[str, Any]],
    cross_route_parity: Mapping[str, Any],
    *,
    profile: str,
) -> Dict[str, Any]:
    """Summarize pass/fail gate results deterministically across all audited entries."""
    failures: List[Dict[str, str]] = []
    for entry in entries:
        tag = str(entry.get("tag", "unknown"))
        if entry.get("overflow"):
            failures.append({"tag": tag, "check": "horizontal_overflow"})
        if entry.get("consoleErrors"):
            failures.append({"tag": tag, "check": "console_errors"})
        if entry.get("pageErrors"):
            failures.append({"tag": tag, "check": "page_errors"})
        if entry.get("brokenImages"):
            failures.append({"tag": tag, "check": "broken_images"})
        if entry.get("fontsReady") is False:
            failures.append({"tag": tag, "check": "fonts_ready"})
        if entry.get("clippingDetected"):
            failures.append({"tag": tag, "check": "viewport_clipping"})
        if entry.get("radiusMismatches"):
            failures.append({"tag": tag, "check": "radius_parity"})
        if entry.get("koreanWordBreakOk") is False:
            failures.append({"tag": tag, "check": "korean_keep_all"})
        if int(entry.get("smallTargetsCount") or 0) > 0:
            failures.append({"tag": tag, "check": "tap_target_size"})
        if int(entry.get("smallTextCount") or 0) > 0:
            failures.append({"tag": tag, "check": "micro_text"})
        if entry.get("overlaps"):
            failures.append({"tag": tag, "check": "text_overlap"})
        if entry.get("duplicateH1"):
            failures.append({"tag": tag, "check": "duplicate_h1"})
        if entry.get("internalLeaks"):
            failures.append({"tag": tag, "check": "internal_leak"})
        if entry.get("endStateHeadingOpacityOk") is False:
            failures.append({"tag": tag, "check": "end_state_opacity"})
        if entry.get("stepperSyncOk") is False:
            failures.append({"tag": tag, "check": "stepper_sync"})
        if entry.get("scrimContrastOk") is False:
            failures.append({"tag": tag, "check": "scrim_contrast"})
        if entry.get("koChromePurityOk") is False:
            failures.append({"tag": tag, "check": "ko_chrome_purity"})
        if entry.get("keyboardReachable") is False:
            failures.append({"tag": tag, "check": "keyboard_reachability"})
        if entry.get("screenreaderNameRoleOk") is False:
            failures.append({"tag": tag, "check": "screenreader_name_role"})
        if entry.get("focusRingVisible") is False:
            failures.append({"tag": tag, "check": "focus_ring_visible"})
        if entry.get("narrowViewport") and entry.get("clippingDetected"):
            failures.append({"tag": tag, "check": "zoom_clipping"})
        if profile == "webgl" and entry.get("webglCanvasOk") is False:
            failures.append({"tag": tag, "check": "webgl_canvas"})

    if not cross_route_parity.get("consistent", True):
        failures.append({"tag": "cross_route", "check": "cross_route_parity"})

    return {
        "total_entries": len(entries),
        "passed": len(failures) == 0,
        "failure_count": len(failures),
        "failures": failures,
    }


def _discover_routes(
    browser: Any, base_url: str, wait_until: str, timeout_ms: int
) -> List[str]:
    ctx = browser.new_context(
        viewport={"width": 1440, "height": 900}, device_scale_factor=1
    )
    try:
        pg = ctx.new_page()
        pg.goto(base_url, wait_until=wait_until, timeout=timeout_ms)
        pg.evaluate("() => document.fonts.ready")
        pg.wait_for_timeout(400)
        links = pg.evaluate(
            """() => [...new Set(
                [...document.querySelectorAll('a[href]')]
                  .map(a => a.getAttribute('href') || '')
                  .filter(h => h.startsWith('/') && !h.startsWith('//') && !h.startsWith('/#'))
            )]"""
        )
        parsed = urlparse(base_url)
        initial = parsed.path or "/"
        routes = sorted(set([initial] + [str(r).split("#", 1)[0] for r in links if r]))
        return routes
    finally:
        ctx.close()


def _apply_theme(page: Any, theme: str) -> None:
    if theme == "dark":
        page.emulate_media(color_scheme="dark")
        page.evaluate(
            """() => {
              const btn = [...document.querySelectorAll('button')].find(x => {
                const t = (x.innerText || '') + ' ' + (x.getAttribute('aria-label') || '');
                return t.includes('야간') || t.toLowerCase().includes('night') || t.toLowerCase().includes('dark') || t.toLowerCase().includes('theme');
              });
              if (btn && !document.documentElement.classList.contains('dark') && document.documentElement.dataset.theme !== 'dark') {
                btn.click();
              }
            }"""
        )
    else:
        page.emulate_media(color_scheme="light")


def run_audit(
    urls: Sequence[str],
    *,
    profile: str = "dom_static",
    viewports: Sequence[Tuple[str, int, int, int]] = DEFAULT_VIEWPORTS,
    routes: Optional[Sequence[str]] = None,
    crawl: bool = False,
    langs: Optional[Sequence[str]] = None,
    themes: Optional[Sequence[str]] = None,
    scroll_fractions: Optional[Sequence[float]] = None,
    radius_px: Optional[float] = None,
    leak_patterns: Sequence[str] = DEFAULT_LEAK_PATTERNS,
    ko_chrome_allowlist: Sequence[str] = DEFAULT_KO_CHROME_ALLOWLIST,
    min_webgl_stddev: float = 8.0,
    shots_dir: Optional[Path] = None,
    crops: bool = False,
    patch_dir: Optional[Path] = None,
    wait_ms: Optional[int] = None,
    wait_until: str = "domcontentloaded",
    timeout_ms: int = 45000,
    focus_ring_viewports: Sequence[str] = ("1440",),
) -> Dict[str, Any]:
    """Run Playwright live design audit and return deterministic `dom_audit` dict."""
    if profile not in ("dom_static", "webgl"):
        raise ValueError(f"Unsupported audit profile: {profile!r}")
    if not urls:
        raise ValueError("At least one URL is required")

    from playwright.sync_api import sync_playwright

    settle_ms = (
        wait_ms if wait_ms is not None else (2400 if profile == "webgl" else 700)
    )
    fractions = (
        list(scroll_fractions)
        if scroll_fractions is not None
        else ([0.0, 0.94] if profile == "webgl" else [0.0])
    )
    lang_list: List[Optional[str]] = list(langs) if langs else [None]
    theme_list: List[str] = list(themes) if themes else ["light"]

    launch_args = list(COMMON_CHROMIUM_ARGS)
    if profile == "webgl":
        launch_args.extend(WEBGL_CHROMIUM_ARGS)
    else:
        launch_args.append("--disable-gpu")

    if shots_dir is not None:
        shots_dir.mkdir(parents=True, exist_ok=True)
    crop_dir: Optional[Path] = None
    if crops:
        crop_dir = patch_dir if patch_dir is not None else shots_dir
        if crop_dir is None:
            raise ValueError("--crops requires --patch-dir or --shots-dir")
        crop_dir.mkdir(parents=True, exist_ok=True)

    entries: List[Dict[str, Any]] = []

    # 컨테이너(#138)에서 시스템 Chromium을 지목할 수 있게 한다. 미지정이면 Playwright 기본.
    executable_path = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True, args=launch_args, executable_path=executable_path
        )
        try:
            for base_url in urls:
                parsed_base = urlparse(base_url)
                if routes:
                    target_routes = sorted(set(str(r) for r in routes))
                elif crawl and parsed_base.scheme in ("http", "https"):
                    target_routes = _discover_routes(
                        browser, base_url, wait_until, timeout_ms
                    )
                else:
                    target_routes = [parsed_base.path or "/"]

                for route in target_routes:
                    route_url = (
                        _join_route(base_url, route)
                        if parsed_base.scheme in ("http", "https")
                        and route != (parsed_base.path or "/")
                        else base_url
                    )
                    route_slug = (
                        "home" if route in ("", "/") else _slug(route.strip("/"))
                    )

                    for lang in lang_list:
                        target_url = (
                            _with_query_param(route_url, "lang", lang)
                            if lang
                            else route_url
                        )
                        for theme in theme_list:
                            for vp_label, vw, vh, dpr in viewports:
                                ctx = browser.new_context(
                                    viewport={"width": vw, "height": vh},
                                    device_scale_factor=dpr,
                                    color_scheme="dark" if theme == "dark" else "light",
                                )
                                try:
                                    page = ctx.new_page()
                                    console_errors: List[str] = []
                                    page_errors: List[str] = []
                                    page.on(
                                        "console",
                                        lambda msg: (
                                            console_errors.append(msg.text)
                                            if msg.type == "error"
                                            else None
                                        ),
                                    )
                                    page.on(
                                        "pageerror",
                                        lambda err: page_errors.append(str(err)),
                                    )

                                    page.goto(
                                        target_url,
                                        wait_until=wait_until,
                                        timeout=timeout_ms,
                                    )
                                    page.evaluate("() => document.fonts.ready")
                                    if theme == "dark":
                                        _apply_theme(page, theme)
                                    page.wait_for_timeout(settle_ms)

                                    min_tap_px = 44 if vw <= 480 else 40
                                    is_ko = (lang == "ko") or ("lang=ko" in target_url)

                                    lang_part = f"-{lang}" if lang else ""
                                    theme_part = (
                                        f"-{theme}"
                                        if len(theme_list) > 1 or theme != "light"
                                        else ""
                                    )

                                    # #159: full-page PNG captured at scroll=0 per viewport.
                                    # Region coordinates are document-space CSS px, so crops are
                                    # exact: round(css_px * dpr) against this native PNG.
                                    full_png_bytes: Optional[bytes] = None
                                    full_png_path: Optional[Path] = None
                                    if crops:
                                        page.evaluate("() => window.scrollTo(0, 0)")
                                        page.wait_for_timeout(60)
                                        full_png_bytes = page.screenshot(full_page=True)
                                        if crop_dir is not None:
                                            full_png_path = crop_dir / (
                                                f"{route_slug}{lang_part}{theme_part}"
                                                f"-{vp_label}-full.png"
                                            )
                                            full_png_path.write_bytes(full_png_bytes)

                                    for frac in fractions:
                                        if frac > 0:
                                            doc_h = page.evaluate(
                                                "() => Math.max(document.body ? document.body.scrollHeight : 0, document.documentElement.scrollHeight)"
                                            )
                                            page.evaluate(
                                                f"window.scrollTo(0, {round(doc_h * frac)})"
                                            )
                                            page.wait_for_timeout(
                                                max(300, settle_ms // 2)
                                            )

                                        metrics = page.evaluate(
                                            AUDIT_JS,
                                            {
                                                "vw": vw,
                                                "vh": vh,
                                                "minTapPx": min_tap_px,
                                                "radiusPx": radius_px,
                                                "isKo": is_ko,
                                                "checkEndState": frac >= 0.85,
                                                "checkFocusRing": vp_label
                                                in focus_ring_viewports,
                                                "leakPatterns": list(leak_patterns),
                                                "koChromeAllowlist": list(
                                                    ko_chrome_allowlist
                                                ),
                                            },
                                        )

                                        shot_stddev: Optional[float] = None
                                        non_blank: Optional[bool] = None
                                        webgl_ok: Optional[bool] = None

                                        scroll_part = (
                                            f"-s{int(round(frac * 100))}"
                                            if len(fractions) > 1 or frac > 0
                                            else ""
                                        )
                                        tag = f"{route_slug}{lang_part}{theme_part}-{vp_label}{scroll_part}"

                                        if profile == "webgl":
                                            png_bytes = _cdp_screenshot_bytes(page)
                                            shot_stddev = _png_stddev(png_bytes)
                                            non_blank = shot_stddev >= min_webgl_stddev
                                            webgl_ok = bool(
                                                metrics.get("canvasCount", 0) > 0
                                                and non_blank
                                            )
                                            if shots_dir is not None:
                                                (shots_dir / f"{tag}.png").write_bytes(
                                                    png_bytes
                                                )
                                        elif shots_dir is not None:
                                            png_bytes = page.screenshot(
                                                full_page=(vp_label == "1440")
                                            )
                                            shot_stddev = _png_stddev(png_bytes)
                                            non_blank = shot_stddev >= min_webgl_stddev
                                            (shots_dir / f"{tag}.png").write_bytes(
                                                png_bytes
                                            )

                                        metrics["tag"] = tag
                                        metrics["profile"] = profile
                                        metrics["url"] = target_url
                                        metrics["route"] = route
                                        metrics["lang"] = lang
                                        metrics["theme"] = theme
                                        metrics["viewport"] = {
                                            "width": vw,
                                            "height": vh,
                                            "dpr": dpr,
                                        }
                                        metrics["scrollFraction"] = frac
                                        metrics["dpr"] = dpr
                                        metrics["consoleErrors"] = console_errors[:10]
                                        metrics["pageErrors"] = page_errors[:10]
                                        metrics["screenshotStddev"] = shot_stddev
                                        metrics["nonBlank"] = non_blank
                                        metrics["webglCanvasOk"] = webgl_ok
                                        if crops:
                                            metrics["crops"] = True
                                        if full_png_path is not None:
                                            metrics["fullPageScreenshot"] = str(
                                                full_png_path
                                            )
                                        entries.append(metrics)
                                finally:
                                    ctx.close()
        finally:
            browser.close()

    cross_route_parity = compute_cross_route_parity(entries)
    summary = summarize_audit(entries, cross_route_parity, profile=profile)
    return {
        "schema_version": "1.0",
        "profile": profile,
        "urls": list(urls),
        "entries": entries,
        "cross_route_parity": cross_route_parity,
        "summary": summary,
    }


def parse_viewports(raw: Sequence[str]) -> List[Tuple[str, int, int, int]]:
    if not raw:
        return list(DEFAULT_VIEWPORTS)
    parsed: List[Tuple[str, int, int, int]] = []
    for item in raw:
        parts = item.lower().replace("×", "x").split("@")
        dims = parts[0].split("x")
        if len(dims) != 2:
            raise ValueError(
                f"Invalid viewport format {item!r}; expected WxH or WxH@DPR"
            )
        vw, vh = int(dims[0]), int(dims[1])
        dpr = int(parts[1]) if len(parts) > 1 else (2 if vw <= 480 else 1)
        parsed.append((str(vw), vw, vh, dpr))
    return parsed


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Canonical Playwright Live Design Audit Gate"
    )
    parser.add_argument(
        "--url", action="append", required=True, help="Target URL (repeatable)"
    )
    parser.add_argument(
        "--profile", choices=("dom_static", "webgl"), default="dom_static"
    )
    parser.add_argument(
        "--viewport", action="append", default=[], help="Viewport WxH[@DPR]"
    )
    parser.add_argument(
        "--route", action="append", default=[], help="Explicit route path"
    )
    parser.add_argument(
        "--crawl", action="store_true", help="Crawl internal routes from root"
    )
    parser.add_argument(
        "--lang", action="append", default=[], help="Language query param (e.g. ko, en)"
    )
    parser.add_argument(
        "--theme", action="append", default=[], help="Theme mode (light, dark)"
    )
    parser.add_argument(
        "--scroll-fraction",
        action="append",
        type=float,
        default=None,
        help="Scroll fraction 0.0~1.0 (repeatable)",
    )
    parser.add_argument(
        "--radius-px", type=float, default=None, help="Declared border-radius in px"
    )
    parser.add_argument("--min-webgl-stddev", type=float, default=8.0)
    parser.add_argument(
        "--out", type=Path, default=None, help="Write dom_audit.json path"
    )
    parser.add_argument(
        "--shots-dir",
        type=Path,
        default=None,
        help="Optional directory for screenshots",
    )
    parser.add_argument(
        "--crops",
        action="store_true",
        help=(
            "Capture a full-page PNG at scroll=0 for every viewport and record "
            "document-space zoom regions (#159). Opt-in; default behavior unchanged."
        ),
    )
    parser.add_argument(
        "--patch-dir",
        type=Path,
        default=None,
        help="Directory for --crops full-page PNGs (defaults to --shots-dir)",
    )
    parser.add_argument("--wait-ms", type=int, default=None)
    parser.add_argument("--wait-until", default="domcontentloaded")
    parser.add_argument("--timeout-ms", type=int, default=45000)
    parser.add_argument(
        "--focus-ring-viewport",
        action="append",
        default=[],
        help="Viewport label(s) where keyboard focus-ring probing runs (default: 1440)",
    )
    parser.add_argument(
        "--fail-on-gate", action="store_true", help="Exit 1 if any gate check fails"
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    report = run_audit(
        args.url,
        profile=args.profile,
        viewports=parse_viewports(args.viewport),
        routes=args.route or None,
        crawl=args.crawl,
        langs=args.lang or None,
        themes=args.theme or None,
        scroll_fractions=args.scroll_fraction,
        radius_px=args.radius_px,
        min_webgl_stddev=args.min_webgl_stddev,
        shots_dir=args.shots_dir,
        crops=bool(args.crops or args.patch_dir is not None),
        patch_dir=args.patch_dir,
        wait_ms=args.wait_ms,
        wait_until=args.wait_until,
        timeout_ms=args.timeout_ms,
        focus_ring_viewports=tuple(args.focus_ring_viewport) or ("1440",),
    )
    payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload + "\n", encoding="utf-8")
    else:
        print(payload)

    if args.fail_on_gate and not report["summary"]["passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
