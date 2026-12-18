"""Built-in zero-dependency local UI render probe (`coco-ui-probe`).

Renders local HTML files or strictly loopback (`http://127.0.0.1`,
`http://localhost`, `http://[::1]`) URLs offscreen via an in-process macOS
Swift WebKit (`AppKit` + `WebKit` `WebView`) helper cached by source hash in
`$TMPDIR/coco-ui-probe-cache/`. Produces structured JSON including viewport
metrics, horizontal overflow detection, captured `console_errors` and
`page_errors`, optional `--eval-js` result, and optional PNG screenshot.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import html as html_lib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from threading import Event
import time
from typing import Any
from urllib.parse import urlparse
import uuid


_ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_VIEWPORT_RE = re.compile(r"^\s*(\d+)\s*[xX]\s*(\d+)\s*$")
_HEAD_OPEN_RE = re.compile(r"<head(?:\s[^>]*)?>", re.IGNORECASE)
_HTML_OPEN_RE = re.compile(r"<html(?:\s[^>]*)?>", re.IGNORECASE)
_DOCTYPE_RE = re.compile(r"<!doctype\s+[^>]*>", re.IGNORECASE)
_LINK_TAG_RE = re.compile(r"<link\b([^>]*)/?>", re.IGNORECASE)
_SCRIPT_SRC_TAG_RE = re.compile(r"<script\b([^>]*)>\s*</script>", re.IGNORECASE)
_ATTR_RE = re.compile(
    r"""([A-Za-z_:][-A-Za-z0-9_:.]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?"""
)
_CLOSE_STYLE_RE = re.compile(r"</style", re.IGNORECASE)
_CLOSE_SCRIPT_RE = re.compile(r"</script", re.IGNORECASE)

_PROBE_SHIM_JS = """(function() {
  if (window.__cocoProbeInstalled) { return; }
  window.__cocoProbeInstalled = true;
  window.__cocoProbeErrors = { console: [], page: [] };
  function fmtErr(e, fallback) {
    if (!e) { return fallback || 'Error'; }
    var msg = (e.message !== undefined && e.message !== null && String(e.message)) ? String(e.message) : String(e);
    var head = (e.name && msg.indexOf(String(e.name)) !== 0) ? (String(e.name) + ': ' + msg) : msg;
    if (e.stack) {
      var st = String(e.stack);
      return (msg && st.indexOf(msg) !== -1) ? st : (head + ' (' + st + ')');
    }
    return head;
  }
  function fmt(args) {
    var out = [];
    for (var i = 0; i < args.length; i++) {
      var a = args[i];
      if (a instanceof Error) {
        out.push(fmtErr(a));
      } else if (typeof a === 'object' && a !== null) {
        try { out.push(JSON.stringify(a)); } catch (e) { out.push(String(a)); }
      } else {
        out.push(String(a));
      }
    }
    return out.join(' ');
  }
  var origError = console.error;
  console.error = function() {
    try { window.__cocoProbeErrors.console.push(fmt(arguments)); } catch (e) {}
    if (origError) { return origError.apply(console, arguments); }
  };
  window.addEventListener('error', function(ev) {
    try {
      var fallback = (ev && ev.message) ? String(ev.message) : String(ev);
      var msg = (ev && ev.error) ? fmtErr(ev.error, fallback) : fallback;
      window.__cocoProbeErrors.page.push(msg);
    } catch (e) {}
  });
  window.addEventListener('unhandledrejection', function(ev) {
    try {
      var reason = ev ? ev.reason : 'unhandledrejection';
      var msg = (reason instanceof Error) ? fmtErr(reason) : String(reason);
      window.__cocoProbeErrors.page.push(msg);
    } catch (e) {}
  });
})();"""

_COLLECT_METRICS_JS = """(function() {
  try {
    if (typeof window.scrollTo === 'function') { window.scrollTo(0, 0); }
  } catch (e) {}
  var doc = document;
  var de = doc.documentElement;
  var body = doc.body;
  var sw = Math.max(de ? de.scrollWidth : 0, body ? body.scrollWidth : 0);
  var cw = de ? de.clientWidth : 0;
  var text = (body && typeof body.innerText === 'string') ? body.innerText.trim() : '';
  var interactive = doc.querySelectorAll("a[href],button,input,select,textarea,[role='button'],[tabindex]").length;
  var errs = window.__cocoProbeErrors || { console: [], page: [] };

  function isWsCode(c) {
    return c === 32 || c === 9 || c === 10 || c === 13;
  }

  function isWordCharCode(c) {
    return (c >= 97 && c <= 122) || (c >= 65 && c <= 90) || (c >= 48 && c <= 57) || c === 95;
  }

  function hasWholeWord(haystack, word) {
    if (!haystack || !word) { return false; }
    var pos = 0;
    var wLen = word.length;
    while (pos <= haystack.length - wLen) {
      var hit = haystack.indexOf(word, pos);
      if (hit === -1) { return false; }
      var leftOk = (hit === 0) || !isWordCharCode(haystack.charCodeAt(hit - 1));
      var rightIdx = hit + wLen;
      var rightOk = (rightIdx >= haystack.length) || !isWordCharCode(haystack.charCodeAt(rightIdx));
      if (leftOk && rightOk) { return true; }
      pos = hit + 1;
    }
    return false;
  }

  function splitWs(str) {
    var out = [];
    var s = String(str || '');
    var cur = '';
    for (var i = 0; i < s.length; i++) {
      if (isWsCode(s.charCodeAt(i))) {
        if (cur) { out.push(cur); cur = ''; }
      } else {
        cur += s.charAt(i);
      }
    }
    if (cur) { out.push(cur); }
    return out;
  }

  function selectorFor(el) {
    if (!el || !el.tagName) { return ''; }
    var tag = String(el.tagName).toLowerCase();
    if (el.id) { return tag + '#' + String(el.id); }
    var cls = '';
    if (typeof el.className === 'string' && el.className.trim()) {
      var parts = splitWs(el.className);
      var picked = [];
      for (var i = 0; i < parts.length && picked.length < 2; i++) {
        if (parts[i]) { picked.push(parts[i]); }
      }
      if (picked.length) { cls = '.' + picked.join('.'); }
    }
    return tag + cls;
  }

  function getRect(el) {
    if (!el || typeof el.getBoundingClientRect !== 'function') { return null; }
    try {
      var r = el.getBoundingClientRect();
      if (!r) { return null; }
      return {
        top: r.top,
        left: r.left,
        right: r.right,
        bottom: r.bottom,
        width: r.width,
        height: r.height
      };
    } catch (e) {
      return null;
    }
  }

  function isElementVisible(el) {
    if (!el) { return false; }
    var cs = window.getComputedStyle(el);
    if (!cs || cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') {
      return false;
    }
    var cur = el;
    while (cur && cur.nodeType === 1) {
      if (cur.hasAttribute && cur.hasAttribute('hidden')) { return false; }
      var curCs = (cur === el) ? cs : window.getComputedStyle(cur);
      if (curCs && curCs.display === 'none') { return false; }
      cur = cur.parentElement;
    }
    return true;
  }

  function hasZeroOpacityAncestor(el) {
    var cur = el;
    while (cur && (cur.nodeType === 1 || cur === el)) {
      var curCs = window.getComputedStyle(cur);
      if (curCs && curCs.opacity !== undefined && curCs.opacity !== '') {
        var op = parseFloat(curCs.opacity);
        if (!isNaN(op) && op <= 0.01) { return true; }
      }
      cur = cur.parentElement;
    }
    return false;
  }

  function isVisibleWithArea(el) {
    if (!isElementVisible(el)) { return false; }
    if (hasZeroOpacityAncestor(el)) { return false; }
    var r = getRect(el);
    return Boolean(r && r.width > 0 && r.height > 0);
  }

  function isStickyOrFixed(el) {
    var cur = el;
    while (cur && cur.nodeType === 1) {
      var curCs = window.getComputedStyle(cur);
      if (curCs && (curCs.position === 'sticky' || curCs.position === 'fixed')) {
        return true;
      }
      cur = cur.parentElement;
    }
    return false;
  }

  function closestTag(el, upperTag) {
    var cur = el ? el.parentElement : null;
    while (cur && cur.nodeType === 1) {
      if (String(cur.tagName || '').toUpperCase() === upperTag) { return cur; }
      cur = cur.parentElement;
    }
    return null;
  }

  function nodeContains(parent, child) {
    if (!parent || !child) { return false; }
    if (typeof parent.contains === 'function') { return parent.contains(child); }
    var cur = child;
    while (cur) {
      if (cur === parent) { return true; }
      cur = cur.parentElement;
    }
    return false;
  }

  function hasLargeControlLabel(el) {
    if ('labels' in el && el.labels) {
      for (var ei = 0; ei < el.labels.length; ei++) {
        var lb = el.labels[ei];
        if (lb && (!('control' in lb) || lb.control === el) && isVisibleWithArea(lb)) {
          var lr0 = getRect(lb);
          if (lr0 && lr0.width >= 24 && lr0.height >= 24) { return true; }
        }
      }
      return false;
    }
    var elId = el.id ? String(el.id) : '';
    var enc = closestTag(el, 'LABEL');
    if (enc && isVisibleWithArea(enc)) {
      var encFor = enc.getAttribute ? String(enc.getAttribute('for') || '').trim() : '';
      if ((!encFor || (elId && encFor === elId)) && (!('control' in enc) || enc.control === el)) {
        var er = getRect(enc);
        if (er && er.width >= 24 && er.height >= 24) { return true; }
      }
    }
    if (elId) {
      var h3Labels = doc.querySelectorAll('label[for]');
      for (var li = 0; li < h3Labels.length; li++) {
        var lbl = h3Labels[li];
        if (lbl && lbl.getAttribute && String(lbl.getAttribute('for') || '') === elId
            && (!('control' in lbl) || lbl.control === el) && isVisibleWithArea(lbl)) {
          var lr = getRect(lbl);
          if (lr && lr.width >= 24 && lr.height >= 24) { return true; }
        }
      }
    }
    return false;
  }

  function isSrOnlyOrVisuallyHidden(el, cs, rect) {
    if ((el.hasAttribute && el.hasAttribute('hidden')) || !cs || !rect || rect.width <= 0 || rect.height <= 0) {
      return false;
    }
    if (cs.position !== 'absolute' && cs.position !== 'fixed') { return false; }
    var hiddenOrClipOv = [cs.overflow, cs.overflowX, cs.overflowY].some(function(value) {
      return value === 'hidden' || value === 'clip';
    });
    var hasZeroClip = /^rect[(]0(?:px)?,?0(?:px)?,?0(?:px)?,?0(?:px)?[)]$/i.test(splitWs(cs.clip).join(''));
    var clipPath = cs.clipPath || cs.webkitClipPath;
    var hasClipPath = Boolean(clipPath && clipPath !== 'none');
    var tinyClipped = rect.width <= 2 && rect.height <= 2 && (hiddenOrClipOv || hasZeroClip || hasClipPath);
    var offscreen = rect.right <= 0 || rect.bottom <= 0;
    return tinyClipped || offscreen;
  }

  function isExemptSrOnlyControl(el, cs, rect) {
    if (!rect || rect.width <= 0 || rect.height <= 0 || !el.getAttribute
        || (el.hasAttribute && el.hasAttribute('hidden')) || el.getAttribute('role') === 'button') {
      return false;
    }
    var tag = String(el.tagName || '').toUpperCase();
    if (tag === 'INPUT' && String(el.type || '').toLowerCase() === 'file') {
      return isSrOnlyOrVisuallyHidden(el, cs, rect) || hasLargeControlLabel(el);
    }
    var href = tag === 'A' ? el.getAttribute('href') : null;
    return Boolean(href && href.charAt(0) === '#' && href.length > 1 && isSrOnlyOrVisuallyHidden(el, cs, rect));
  }

  var auditInteractive = doc.querySelectorAll("a[href],button,input:not([type='hidden']),select,textarea,[role='button']");
  var zeroSizeCount = 0;
  var smallTapCount = 0;
  var viewportWidth = window.innerWidth || cw || 0;
  for (var ii = 0; ii < auditInteractive.length; ii++) {
    var el = auditInteractive[ii];
    if (el.tagName === 'INPUT' && String(el.type || '').toLowerCase() === 'hidden') { continue; }
    if (!isElementVisible(el)) { continue; }
    var rect = el.getBoundingClientRect();
    var rw = rect ? rect.width : 0;
    var rh = rect ? rect.height : 0;
    if (rw === 0 || rh === 0) {
      zeroSizeCount += 1;
    } else if (viewportWidth <= 480 && (rw < 28 || rh < 28)
        && !isExemptSrOnlyControl(el, window.getComputedStyle(el), rect)) {
      smallTapCount += 1;
    }
  }

  var customProps = {};
  function scanCssTextForCustomProps(cssText) {
    if (!cssText) { return; }
    var raw = String(cssText);
    var clean = '';
    var idx = 0;
    while (idx < raw.length) {
      var cStart = raw.indexOf('/*', idx);
      if (cStart === -1) {
        clean += raw.slice(idx);
        break;
      }
      clean += raw.slice(idx, cStart);
      var cEnd = raw.indexOf('*/', cStart + 2);
      if (cEnd === -1) { break; }
      idx = cEnd + 2;
    }
    var pos = 0;
    while (pos < clean.length) {
      var hit = clean.indexOf('--', pos);
      if (hit === -1) { break; }
      var prevCode = hit > 0 ? clean.charCodeAt(hit - 1) : 59;
      var okPrev = (prevCode === 59 || prevCode === 123 || isWsCode(prevCode));
      var end = hit + 2;
      while (end < clean.length) {
        var cc = clean.charCodeAt(end);
        var okChar = (cc >= 97 && cc <= 122) || (cc >= 65 && cc <= 90) || (cc >= 48 && cc <= 57) || cc === 45 || cc === 95;
        if (!okChar) { break; }
        end += 1;
      }
      if (okPrev && end > hit + 2) {
        var k = end;
        while (k < clean.length && isWsCode(clean.charCodeAt(k))) { k += 1; }
        if (k < clean.length && clean.charAt(k) === ':') {
          customProps[clean.slice(hit, end)] = true;
        }
      }
      pos = end;
    }
  }

  function walkCssRules(rules) {
    if (!rules) { return; }
    for (var r = 0; r < rules.length; r++) {
      var rule = rules[r];
      if (!rule) { continue; }
      if (rule.style) {
        for (var p = 0; p < rule.style.length; p++) {
          var prop = rule.style[p];
          if (prop && prop.indexOf('--') === 0) { customProps[prop] = true; }
        }
        if (rule.style.cssText) { scanCssTextForCustomProps(rule.style.cssText); }
      }
      if (rule.cssText) { scanCssTextForCustomProps(rule.cssText); }
      if (rule.cssRules) {
        try { walkCssRules(rule.cssRules); } catch (e) {}
      }
    }
  }

  try {
    var sheets = doc.styleSheets || [];
    for (var si = 0; si < sheets.length; si++) {
      try { walkCssRules(sheets[si].cssRules); } catch (e) {}
    }
  } catch (e) {}

  try {
    var styleTags = doc.querySelectorAll('style');
    for (var ti = 0; ti < styleTags.length; ti++) {
      scanCssTextForCustomProps(styleTags[ti].textContent || '');
    }
  } catch (e) {}

  if (de) {
    try {
      var rootCs = window.getComputedStyle(de);
      if (rootCs) {
        for (var ri = 0; ri < rootCs.length; ri++) {
          var rProp = rootCs[ri];
          if (rProp && rProp.indexOf('--') === 0) { customProps[rProp] = true; }
        }
      }
    } catch (e) {}
    if (de.getAttribute && de.getAttribute('style')) {
      scanCssTextForCustomProps(de.getAttribute('style'));
    }
  }
  if (body && body.getAttribute && body.getAttribute('style')) {
    scanCssTextForCustomProps(body.getAttribute('style'));
  }

  function parseChannel(token, unitScale) {
    if (!token) { return NaN; }
    if (token.slice(-1) === '%') {
      var pct = parseFloat(token.slice(0, -1));
      return isNaN(pct) ? NaN : pct * 2.55;
    }
    var val = parseFloat(token);
    return isNaN(val) ? NaN : val * unitScale;
  }

  function parseAlpha(token) {
    if (!token) { return 1; }
    if (token.slice(-1) === '%') {
      var pct = parseFloat(token.slice(0, -1));
      return isNaN(pct) ? NaN : pct / 100;
    }
    return parseFloat(token);
  }

  function parseColorViaCanvas(s) {
    try {
      if (!doc || !doc.createElement) { return null; }
      var cv = doc.createElement('canvas');
      if (!cv || !cv.getContext) { return null; }
      cv.width = 1;
      cv.height = 1;
      var ctx = cv.getContext('2d');
      if (!ctx) { return null; }
      ctx.fillStyle = '#010203';
      var sentinelA = ctx.fillStyle;
      ctx.fillStyle = s;
      var afterA = ctx.fillStyle;
      ctx.fillStyle = '#040506';
      var sentinelB = ctx.fillStyle;
      ctx.fillStyle = s;
      var afterB = ctx.fillStyle;
      if (afterA !== afterB && afterA === sentinelA && afterB === sentinelB) { return null; }
      ctx.clearRect(0, 0, 1, 1);
      ctx.fillStyle = s;
      ctx.fillRect(0, 0, 1, 1);
      var px = ctx.getImageData(0, 0, 1, 1).data;
      return { r: px[0], g: px[1], b: px[2], a: px[3] / 255 };
    } catch (e) {
      return null;
    }
  }

  function parseColor(raw) {
    if (!raw) { return null; }
    var s = String(raw).trim().toLowerCase();
    if (s === 'transparent') { return { r: 0, g: 0, b: 0, a: 0 }; }
    var open = s.indexOf('(');
    var close = s.lastIndexOf(')');
    if (open !== -1 && close > open) {
      var fn = s.slice(0, open).trim();
      var inner = s.slice(open + 1, close).split('/').join(' ').split(',').join(' ').trim();
      var rawParts = inner.split(' ');
      var parts = [];
      for (var pi = 0; pi < rawParts.length; pi++) {
        if (rawParts[pi]) { parts.push(rawParts[pi]); }
      }
      if ((fn === 'rgb' || fn === 'rgba') && parts.length >= 3) {
        var r = parseChannel(parts[0], 1);
        var g = parseChannel(parts[1], 1);
        var b = parseChannel(parts[2], 1);
        var a = parts.length >= 4 ? parseAlpha(parts[3]) : 1;
        if (!isNaN(r) && !isNaN(g) && !isNaN(b) && !isNaN(a)) {
          return {
            r: Math.max(0, Math.min(255, Math.round(r))),
            g: Math.max(0, Math.min(255, Math.round(g))),
            b: Math.max(0, Math.min(255, Math.round(b))),
            a: Math.max(0, Math.min(1, a))
          };
        }
      } else if (fn === 'color' && parts.length >= 4) {
        var space = parts[0];
        if (space === 'srgb' || space === 'srgb-linear') {
          var cr = parseChannel(parts[1], 1);
          var cg = parseChannel(parts[2], 1);
          var cb = parseChannel(parts[3], 1);
          var ca = parts.length >= 5 ? parseAlpha(parts[4]) : 1;
          if (!isNaN(cr) && !isNaN(cg) && !isNaN(cb) && !isNaN(ca)) {
            var toSrgbUnit = function(rawVal, token) {
              var u = token.slice(-1) === '%' ? rawVal / 255 : rawVal;
              u = Math.max(0, Math.min(1, u));
              if (space === 'srgb-linear') {
                u = u <= 0.0031308 ? u * 12.92 : 1.055 * Math.pow(u, 1 / 2.4) - 0.055;
              }
              return Math.max(0, Math.min(255, Math.round(u * 255)));
            };
            return {
              r: toSrgbUnit(cr, parts[1]),
              g: toSrgbUnit(cg, parts[2]),
              b: toSrgbUnit(cb, parts[3]),
              a: Math.max(0, Math.min(1, ca))
            };
          }
        }
      }
    }
    return parseColorViaCanvas(s);
  }

  function compositeOver(fg, bg) {
    var a = Math.max(0, Math.min(1, fg.a));
    return {
      r: Math.round(fg.r * a + bg.r * (1 - a)),
      g: Math.round(fg.g * a + bg.g * (1 - a)),
      b: Math.round(fg.b * a + bg.b * (1 - a)),
      a: 1
    };
  }

  var white = { r: 255, g: 255, b: 255, a: 1 };
  var effBg = white;
  var rawBodyBg = '';
  if (de) {
    var htmlBg = parseColor(window.getComputedStyle(de).backgroundColor);
    if (htmlBg && htmlBg.a > 0) { effBg = compositeOver(htmlBg, effBg); }
  }
  if (body) {
    rawBodyBg = String(window.getComputedStyle(body).backgroundColor || '').trim().toLowerCase();
    var bodyBg = parseColor(rawBodyBg);
    if (bodyBg && bodyBg.a > 0) { effBg = compositeOver(bodyBg, effBg); }
  }
  var bodyContrastOk = true;
  if (body) {
    var rawBodyFg = String(window.getComputedStyle(body).color || '').trim().toLowerCase();
    var fg = parseColor(rawBodyFg);
    if (fg) {
      if (fg.a <= 0) {
        bodyContrastOk = false;
      } else {
        var effFg = compositeOver(fg, effBg);
        bodyContrastOk = !(effFg.r === effBg.r && effFg.g === effBg.g && effFg.b === effBg.b);
      }
    } else if (rawBodyFg && rawBodyBg && rawBodyBg !== 'transparent' && rawBodyFg === rawBodyBg) {
      bodyContrastOk = false;
    }
  }

  function rgbChroma(c) {
    if (!c) { return 0; }
    var mx = Math.max(c.r, c.g, c.b);
    var mn = Math.min(c.r, c.g, c.b);
    return (mx - mn) / 255;
  }

  function rgbLuminance(c) {
    function lin(v) {
      var u = v / 255;
      return u <= 0.03928 ? u / 12.92 : Math.pow((u + 0.055) / 1.055, 2.4);
    }
    return 0.2126 * lin(c.r) + 0.7152 * lin(c.g) + 0.0722 * lin(c.b);
  }

  function contrastRatio(c1, c2) {
    var l1 = rgbLuminance(c1);
    var l2 = rgbLuminance(c2);
    var hi = Math.max(l1, l2);
    var lo = Math.min(l1, l2);
    return (hi + 0.05) / (lo + 0.05);
  }

  function isSaturatedFilledButton(el, cs) {
    if (!cs) { return false; }
    var hasBgImg = cs.backgroundImage && cs.backgroundImage !== 'none';
    if (hasBgImg) { return true; }
    var bg = parseColor(cs.backgroundColor);
    if (!bg || bg.a < 0.25) { return false; }
    if (rgbChroma(bg) >= 0.18) { return true; }
    var compBg = compositeOver(bg, effBg);
    var dist = Math.abs(compBg.r - effBg.r) + Math.abs(compBg.g - effBg.g) + Math.abs(compBg.b - effBg.b);
    return dist >= 240 && bg.a >= 0.8;
  }

  function isFilledButton(el, cs) {
    if (isSaturatedFilledButton(el, cs)) { return true; }
    if (!cs) { return false; }
    var bg = parseColor(cs.backgroundColor);
    if (!bg || bg.a < 0.25) { return false; }
    var compBg = compositeOver(bg, effBg);
    var dist = Math.abs(compBg.r - effBg.r) + Math.abs(compBg.g - effBg.g) + Math.abs(compBg.b - effBg.b);
    return dist >= 160 && bg.a >= 0.6;
  }

  function isInlineTextLink(el, cs) {
    if (!el || String(el.tagName || '').toUpperCase() !== 'A') { return false; }
    if (!cs || cs.display !== 'inline') { return false; }
    var parent = el.parentElement;
    if (!parent) { return false; }
    var pTag = String(parent.tagName || '').toUpperCase();
    if (pTag === 'P' || pTag === 'LI' || pTag === 'SPAN' || pTag === 'DD' || pTag === 'TD' || pTag === 'BLOCKQUOTE') {
      return true;
    }
    var pText = String(parent.innerText || parent.textContent || '').trim();
    var aText = String(el.innerText || el.textContent || '').trim();
    return (pText.length - aText.length) >= 10;
  }

  function hasVisibleBorder(cs) {
    if (!cs) { return false; }
    var bw = parseFloat(cs.borderTopWidth);
    if (isNaN(bw) || bw <= 0) { return false; }
    var bs = String(cs.borderTopStyle || '').toLowerCase();
    if (!bs || bs === 'none' || bs === 'hidden') { return false; }
    var bc = parseColor(cs.borderTopColor);
    if (bc && bc.a <= 0.01) { return false; }
    return true;
  }

  function parseExplicitGridRow(cs) {
    if (!cs) { return null; }
    var grs = String(cs.gridRowStart || '').trim().toLowerCase();
    if (grs && grs !== 'auto' && grs !== 'normal') {
      var parsedStart = parseInt(grs, 10);
      if (!isNaN(parsedStart)) { return parsedStart; }
    }
    var gr = String(cs.gridRow || '').trim().toLowerCase();
    if (gr && gr !== 'auto' && gr !== 'auto / auto' && gr !== 'normal') {
      var slashIdx = gr.indexOf('/');
      var head = (slashIdx !== -1 ? gr.slice(0, slashIdx) : gr).trim();
      var parsedRow = parseInt(head, 10);
      if (!isNaN(parsedRow)) { return parsedRow; }
    }
    return null;
  }

  function hasDirectionalReorderBefore(anchorEl, candEl) {
    if (!anchorEl || !candEl) { return false; }
    var aChain = [];
    var curA = anchorEl;
    while (curA && curA.nodeType === 1 && aChain.length < 16) {
      aChain.push(curA);
      curA = curA.parentElement;
    }
    var curB = candEl;
    var bPrev = null;
    var stepsB = 0;
    while (curB && curB.nodeType === 1 && stepsB < 16) {
      var idxA = aChain.indexOf(curB);
      if (idxA !== -1) {
        if (idxA === 0 || !bPrev) { return false; }
        var aItem = aChain[idxA - 1];
        var bItem = bPrev;
        var commonCs = window.getComputedStyle(curB);
        if (commonCs && String(commonCs.flexDirection || '').toLowerCase() === 'column-reverse') {
          return true;
        }
        var aCs = window.getComputedStyle(aItem);
        var bCs = window.getComputedStyle(bItem);
        var aOrd = (aCs && !isNaN(parseInt(aCs.order, 10))) ? parseInt(aCs.order, 10) : 0;
        var bOrd = (bCs && !isNaN(parseInt(bCs.order, 10))) ? parseInt(bCs.order, 10) : 0;
        if (bOrd < aOrd) { return true; }
        var aRow = parseExplicitGridRow(aCs);
        var bRow = parseExplicitGridRow(bCs);
        if (bRow !== null && aRow !== null && bRow < aRow) { return true; }
        if (bRow !== null && aRow === null && bRow === 1) { return true; }
        return false;
      }
      bPrev = curB;
      curB = curB.parentElement;
      stepsB += 1;
    }
    return false;
  }

  var viewportHeight = window.innerHeight || (de ? de.clientHeight : 0) || 0;
  var ergSignals = [];
  var ergWarnings = [];
  var ctaFoldOverflowPx = 0;
  var columnBottomGapPx = 0;
  var maxBorderNesting = 0;
  var distinctFontSizes = 0;
  var mobileVisualDomInverted = false;
  var mobileBelowFoldFormCta = false;
  var repeatedItemActionCount = 0;
  var rawFocalCount = 0;
  var effectiveFocalCount = 0;
  var hiddenOverriddenCount = 0;
  var primaryCta = {
    found: false,
    selector: null,
    text: '',
    disabled: false,
    sticky: false,
    occluded: false,
    above_fold: false,
    rect: null
  };
  var ergApplicable = false;
  var ergReason = 'minimal page';
  var activeModalEl = null;
  var activeModalRect = null;
  var activeModalNative = false;
  var activeModalZ = 0;

  try {
    var modalCandidates = doc.querySelectorAll("dialog[open],[aria-modal='true'],[role='dialog'],[role='alertdialog']");
    for (var mi = 0; mi < modalCandidates.length; mi++) {
      var cand = modalCandidates[mi];
      if (!cand.getAttribute || !isVisibleWithArea(cand)) { continue; }
      var ariaModal = cand.getAttribute('aria-modal');
      if (ariaModal === 'false') { continue; }
      var modalTag = String(cand.tagName || '').toUpperCase();
      var modalRole = cand.getAttribute('role');
      var openDialog = modalTag === 'DIALOG' && cand.hasAttribute('open');
      var nativeModal = false;
      if (openDialog && typeof cand.matches === 'function') {
        try { nativeModal = cand.matches(':modal'); } catch (e) {}
      }
      var modalStyle = window.getComputedStyle(cand);
      var modalPos = modalStyle.position;
      var positioned = modalPos === 'fixed' || modalPos === 'absolute';
      var modalRect = getRect(cand);
      if (!modalRect) { continue; }
      var viewportArea = viewportWidth * viewportHeight;
      var visibleModalArea = Math.max(0, Math.min(modalRect.right, viewportWidth) - Math.max(0, modalRect.left))
        * Math.max(0, Math.min(modalRect.bottom, viewportHeight) - Math.max(0, modalRect.top));
      var coverage = viewportArea > 0 ? visibleModalArea / viewportArea : 0;
      var modalHasInteractive = false;
      for (var ai = 0; ai < auditInteractive.length; ai++) {
        if (auditInteractive[ai] !== cand && nodeContains(cand, auditInteractive[ai]) && isVisibleWithArea(auditInteractive[ai])) {
          modalHasInteractive = true;
          break;
        }
      }
      if (!(nativeModal || openDialog && (ariaModal === 'true' || positioned && (modalHasInteractive || coverage >= 1))
          || ariaModal === 'true' && (modalHasInteractive || positioned)
          || (modalRole === 'dialog' || modalRole === 'alertdialog') && modalPos === 'fixed' && coverage >= 0.5 && modalHasInteractive)) {
        continue;
      }

      var modalZ = parseInt(modalStyle.zIndex, 10) || 0;
      if (activeModalEl) {
        if (activeModalNative && !nativeModal) { continue; }
        if (activeModalNative === nativeModal) {
          var overlapLeft = Math.max(0, activeModalRect.left, modalRect.left);
          var overlapRight = Math.min(viewportWidth, activeModalRect.right, modalRect.right);
          var overlapTop = Math.max(0, activeModalRect.top, modalRect.top);
          var overlapBottom = Math.min(viewportHeight, activeModalRect.bottom, modalRect.bottom);
          var hit = null;
          if (overlapLeft < overlapRight && overlapTop < overlapBottom && typeof doc.elementFromPoint === 'function') {
            hit = doc.elementFromPoint((overlapLeft + overlapRight) / 2, (overlapTop + overlapBottom) / 2);
          }
          if (!nodeContains(cand, hit) && (nodeContains(activeModalEl, hit) || modalZ < activeModalZ)) { continue; }
        }
      }
      activeModalEl = cand;
      activeModalRect = modalRect;
      activeModalNative = nativeModal;
      activeModalZ = modalZ;
    }

    // 1. Collect visible form controls and side-by-side regions for applicability gate.
    var rawFormControls = doc.querySelectorAll("input,select,textarea");
    var visibleFormControls = [];
    for (var fci = 0; fci < rawFormControls.length; fci++) {
      var fce = rawFormControls[fci];
      if (activeModalEl && !nodeContains(activeModalEl, fce)) { continue; }
      var fTag = String(fce.tagName || '').toUpperCase();
      if (fTag === 'INPUT') {
        var fType = String(fce.type || (fce.getAttribute ? fce.getAttribute('type') : '') || 'text').toLowerCase();
        if (fType === 'hidden' || fType === 'submit' || fType === 'button' || fType === 'reset' || fType === 'image') {
          continue;
        }
      }
      if (!isVisibleWithArea(fce)) { continue; }
      var fcRect = getRect(fce);
      if (fcRect && !isSrOnlyOrVisuallyHidden(fce, window.getComputedStyle(fce), fcRect)) {
        visibleFormControls.push({ el: fce, rect: fcRect });
      }
    }

    var submitButtons = doc.querySelectorAll("button[type='submit'],input[type='submit'],form button:not([type='button']):not([type='reset'])");
    var visibleSubmitCount = 0;
    for (var sbi = 0; sbi < submitButtons.length; sbi++) {
      var submit = submitButtons[sbi];
      if ((!activeModalEl || nodeContains(activeModalEl, submit)) && isVisibleWithArea(submit)) { visibleSubmitCount += 1; }
    }

    var regionCandidates = [];
    var rawRegions = doc.querySelectorAll("main,aside,section,article,[role='main'],[role='complementary'],[role='region'],main > div,body > div");
    for (var rgi = 0; rgi < rawRegions.length; rgi++) {
      var rge = rawRegions[rgi];
      if (!isVisibleWithArea(rge)) { continue; }
      var rgRect = getRect(rge);
      if (!rgRect) { continue; }
      if (rgRect.width < 180 || rgRect.height < 120) { continue; }
      if (viewportWidth > 0 && rgRect.width >= viewportWidth * 0.88) { continue; }
      var dupReg = false;
      for (var dgi = 0; dgi < regionCandidates.length; dgi++) {
        if (regionCandidates[dgi].el === rge) { dupReg = true; break; }
      }
      if (!dupReg) {
        regionCandidates.push({ el: rge, rect: rgRect });
      }
    }
    var sideBySideSet = {};
    var sideBySideCount = 0;
    for (var s1 = 0; s1 < regionCandidates.length; s1++) {
      for (var s2 = s1 + 1; s2 < regionCandidates.length; s2++) {
        var ra = regionCandidates[s1];
        var rb = regionCandidates[s2];
        if (nodeContains(ra.el, rb.el) || nodeContains(rb.el, ra.el)) { continue; }
        var vOverlap = Math.min(ra.rect.bottom, rb.rect.bottom) - Math.max(ra.rect.top, rb.rect.top);
        var hSeparated = (ra.rect.right <= rb.rect.left + 8) || (rb.rect.right <= ra.rect.left + 8);
        if (vOverlap >= 80 && hSeparated) {
          if (!sideBySideSet[s1]) { sideBySideSet[s1] = true; sideBySideCount += 1; }
          if (!sideBySideSet[s2]) { sideBySideSet[s2] = true; sideBySideCount += 1; }
        }
      }
    }

    ergApplicable = (visibleFormControls.length >= 3) || (sideBySideCount >= 2);
    if (ergApplicable) {
      ergReason = 'visible_form_controls=' + visibleFormControls.length + ', side_by_side_regions=' + sideBySideCount;
    } else {
      ergReason = 'minimal page (visible_form_controls=' + visibleFormControls.length + ' < 3, side_by_side_regions=' + sideBySideCount + ' < 2)';
    }

    // 2. Detect primary CTA (runs on all pages for H2_OCCLUDED_CTA).
    var rawButtons = doc.querySelectorAll("button,[role='button'],input[type='submit'],input[type='button']");
    var visibleButtons = [];
    var bestBtn = null;
    var bestScore = -1e9;
    for (var bi = 0; bi < rawButtons.length; bi++) {
      var be = rawButtons[bi];
      if (activeModalEl && !nodeContains(activeModalEl, be)) { continue; }
      if (!isVisibleWithArea(be)) { continue; }
      var bRect = getRect(be);
      if (!bRect) { continue; }
      var bCs = window.getComputedStyle(be);
      var bText = '';
      if (String(be.tagName || '').toUpperCase() === 'INPUT') {
        bText = String(be.value || '').trim();
      } else {
        bText = String(be.innerText || be.textContent || '').trim();
      }
      var satFilled = isSaturatedFilledButton(be, bCs);
      var filled = isFilledButton(be, bCs);
      var score = 0;
      if (be.hasAttribute && be.hasAttribute('data-coco-primary') && String(be.getAttribute('data-coco-primary')).toLowerCase() !== 'false') {
        score += 10000;
      }
      if (satFilled) { score += 120; }
      else if (filled) { score += 60; }
      var bTag = String(be.tagName || '').toUpperCase();
      var bType = String(be.type || (be.getAttribute ? be.getAttribute('type') : '') || '').toLowerCase();
      if (bType === 'submit' && (bTag === 'BUTTON' || bTag === 'INPUT')) { score += 30; }
      var area = bRect.width * bRect.height;
      score += Math.min(40, area / 250);
      if (bCs) {
        var bBg = parseColor(bCs.backgroundColor);
        var bFg = parseColor(bCs.color);
        if (bBg && bFg && bBg.a >= 0.25) {
          var effBtnBg = compositeOver(bBg, effBg);
          var effBtnFg = compositeOver(bFg, effBtnBg);
          if (contrastRatio(effBtnFg, effBtnBg) >= 4.5) { score += 20; }
        }
      }
      if (bRect.width < 48 || bRect.height < 28) { score -= 15; }
      if (!bText) { score -= 10; }
      var entryBtn = { el: be, rect: bRect, cs: bCs, text: bText, satFilled: satFilled, score: score };
      visibleButtons.push(entryBtn);
      if (score > bestScore) {
        bestScore = score;
        bestBtn = entryBtn;
      }
    }

    var ctaOccludingSelector = '';
    if (bestBtn) {
      var ctaEl = bestBtn.el;
      var ctaRect = bestBtn.rect;
      var ctaDisabled = Boolean(ctaEl.disabled) || (ctaEl.getAttribute && String(ctaEl.getAttribute('aria-disabled') || '').toLowerCase() === 'true');
      var ctaSticky = isStickyOrFixed(ctaEl);
      var ctaAboveFold = viewportHeight > 0 ? (ctaRect.top >= -1 && ctaRect.bottom <= viewportHeight + 2) : true;
      var ctaOccluded = false;
      if (typeof doc.elementFromPoint === 'function' && viewportWidth > 0 && viewportHeight > 0) {
        var cx = ctaRect.left + ctaRect.width / 2;
        var cy = ctaRect.top + ctaRect.height / 2;
        if (cx >= 0 && cx <= viewportWidth && cy >= 0 && cy <= viewportHeight) {
          var hitEl = doc.elementFromPoint(cx, cy);
          if (hitEl && hitEl !== ctaEl && !nodeContains(ctaEl, hitEl) && !nodeContains(hitEl, ctaEl)) {
            ctaOccluded = true;
            ctaOccludingSelector = selectorFor(hitEl) || 'overlay';
          }
        }
      }
      primaryCta = {
        found: true,
        selector: selectorFor(ctaEl),
        text: bestBtn.text,
        disabled: ctaDisabled,
        sticky: ctaSticky,
        occluded: ctaOccluded,
        above_fold: ctaAboveFold,
        rect: {
          top: Math.round(ctaRect.top * 10) / 10,
          left: Math.round(ctaRect.left * 10) / 10,
          right: Math.round(ctaRect.right * 10) / 10,
          bottom: Math.round(ctaRect.bottom * 10) / 10,
          width: Math.round(ctaRect.width * 10) / 10,
          height: Math.round(ctaRect.height * 10) / 10
        }
      };
    }

    // 3. Deterministic HARD defects (run on ALL pages; exempt code/pre/kbd/samp & explicit literal-token containers).
    function collectLeakScanText(node) {
      if (!node) { return ''; }
      if (node.nodeType === 3) { return String(node.nodeValue || ''); }
      if (node.nodeType !== 1) { return ''; }
      var tag = String(node.tagName || '').toUpperCase();
      if (tag === 'BR' || tag === 'HR') { return ' '; }
      if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT' || tag === 'TEMPLATE'
          || tag === 'CODE' || tag === 'PRE' || tag === 'KBD' || tag === 'SAMP') {
        return ' ';
      }
      if (node.hasAttribute && node.hasAttribute('data-coco-allow-literal-tokens')) {
        return ' ';
      }
      if (tag !== 'BODY' && (!isElementVisible(node) || hasZeroOpacityAncestor(node))) {
        return ' ';
      }
      var cs = window.getComputedStyle(node);
      var disp = cs && cs.display ? String(cs.display).toLowerCase() : '';
      var isInline = (disp.indexOf('inline') === 0 || disp === 'contents');
      var kids = node.childNodes;
      var out = '';
      if (!kids || !kids.length) {
        out = String(node.innerText || node.textContent || '');
      } else {
        for (var ci = 0; ci < kids.length; ci++) {
          out += collectLeakScanText(kids[ci]);
        }
      }
      return isInline ? out : (' ' + out + ' ');
    }
    var leakScanText = (body && body.childNodes && body.childNodes.length) ? collectLeakScanText(body) : text;
    var leakTokens = [];
    if (hasWholeWord(leakScanText, 'undefined')) { leakTokens.push('undefined'); }
    if (hasWholeWord(leakScanText, 'NaN')) { leakTokens.push('NaN'); }
    if (leakScanText.indexOf('[object Object]') !== -1) { leakTokens.push('[object Object]'); }
    if (leakTokens.length > 0) {
      ergSignals.push({
        id: 'H5_RENDER_LEAK',
        severity: 'hard',
        message: 'Visible text contains raw JS render leak token(s): ' + leakTokens.join(', '),
        evidence_selector: 'body'
      });
    }

    if (primaryCta.found && primaryCta.occluded) {
      ergSignals.push({
        id: 'H2_OCCLUDED_CTA',
        severity: 'hard',
        message: 'Primary CTA (' + primaryCta.selector + ') is occluded at its center by ' + (ctaOccludingSelector || 'an obscuring element'),
        evidence_selector: primaryCta.selector || 'body'
      });
    }

    var hiddenSkipTags = {
      TEMPLATE: 1, SCRIPT: 1, STYLE: 1, META: 1, LINK: 1, HEAD: 1,
      TITLE: 1, NOSCRIPT: 1, DATALIST: 1, OPTION: 1, SOURCE: 1, PARAM: 1
    };
    var hiddenEls = doc.querySelectorAll('[hidden]');
    var firstHiddenOverriddenSel = '';
    for (var hi = 0; hi < hiddenEls.length; hi++) {
      var hel = hiddenEls[hi];
      if (!hel || hel.nodeType !== 1) { continue; }
      var hTag = String(hel.tagName || '').toUpperCase();
      if (hiddenSkipTags[hTag]) { continue; }
      var hCs = window.getComputedStyle(hel);
      if (!hCs) { continue; }
      var hDisp = String(hCs.display || '').toLowerCase();
      var hVis = String(hCs.visibility || '').toLowerCase();
      if (hDisp === 'none' || hVis === 'hidden' || hVis === 'collapse') { continue; }
      var hAttrVal = hel.getAttribute ? String(hel.getAttribute('hidden') || '').trim().toLowerCase() : '';
      var hContentVis = String(hCs.contentVisibility || '').toLowerCase();
      if (hAttrVal === 'until-found' && hContentVis === 'hidden') { continue; }
      var hOp = parseFloat(hCs.opacity);
      if (!isNaN(hOp) && hOp <= 0.01) { continue; }
      if (hasZeroOpacityAncestor(hel)) { continue; }
      var hHiddenAnc = false;
      var hAnc = hel.parentElement;
      while (hAnc && hAnc.nodeType === 1) {
        var hAncTag = String(hAnc.tagName || '').toUpperCase();
        if (hiddenSkipTags[hAncTag]) { hHiddenAnc = true; break; }
        var hAncCs = window.getComputedStyle(hAnc);
        if (hAncCs && String(hAncCs.display || '').toLowerCase() === 'none') {
          hHiddenAnc = true;
          break;
        }
        hAnc = hAnc.parentElement;
      }
      if (hHiddenAnc) { continue; }
      var hRect = getRect(hel);
      if (!hRect || !(hRect.width > 0 && hRect.height > 0)) { continue; }
      hiddenOverriddenCount += 1;
      if (!firstHiddenOverriddenSel) {
        firstHiddenOverriddenSel = selectorFor(hel) || hTag.toLowerCase();
      }
    }
    if (hiddenOverriddenCount > 0) {
      ergSignals.push({
        id: 'H4_HIDDEN_ATTR_OVERRIDDEN',
        severity: 'hard',
        message: hiddenOverriddenCount + ' [hidden] element(s) remain visibly rendered because CSS overrides display:none (first: ' + firstHiddenOverriddenSel + ')',
        evidence_selector: firstHiddenOverriddenSel || '[hidden]'
      });
    }

    var addAdvisory = function(id, message, sel) {
      ergSignals.push({
        id: id,
        severity: 'advisory',
        message: message,
        evidence_selector: sel || 'body'
      });
      ergWarnings.push(id + ': ' + message);
    };

    // A4_FOCAL_COUNT also applies to forms too small for the layout advisories.
    if (viewportHeight > 0) {
      var isInsideChromeLandmark = function(node) {
        var cur = node;
        while (cur && cur.nodeType === 1 && cur !== body && cur !== de) {
          var t = String(cur.tagName || '').toUpperCase();
          var r = cur.getAttribute ? String(cur.getAttribute('role') || '').trim().toLowerCase() : '';
          if (t === 'NAV' || t === 'HEADER' || t === 'FOOTER'
              || r === 'navigation' || r === 'toolbar' || r === 'menubar' || r === 'tablist' || r === 'menu') {
            return true;
          }
          cur = cur.parentElement;
        }
        return false;
      };
      var collectNonButtonText = function(el) {
        if (!el) { return ''; }
        if (el.nodeType === 3) { return String(el.nodeValue || ''); }
        if (el.nodeType !== 1) { return ''; }
        var t = String(el.tagName || '').toUpperCase();
        var r = el.getAttribute ? String(el.getAttribute('role') || '').trim().toLowerCase() : '';
        if (t === 'BUTTON' || t === 'INPUT' || t === 'SELECT' || t === 'TEXTAREA' || r === 'button'
            || t === 'SCRIPT' || t === 'STYLE' || t === 'NOSCRIPT' || t === 'TEMPLATE') {
          return ' ';
        }
        if (!isElementVisible(el) || hasZeroOpacityAncestor(el)) { return ' '; }
        var kids = el.childNodes;
        if (!kids || !kids.length) { return String(el.textContent || ''); }
        var acc = '';
        for (var k = 0; k < kids.length; k++) {
          acc += collectNonButtonText(kids[k]);
        }
        return ' ' + acc + ' ';
      };
      var isInsideInteractiveTrigger = function(el, stopNode) {
        var p = el ? el.parentElement : null;
        while (p && p.nodeType === 1 && p !== stopNode) {
          var pt = String(p.tagName || '').toUpperCase();
          var pr = p.getAttribute ? String(p.getAttribute('role') || '').trim().toLowerCase() : '';
          if (pt === 'BUTTON' || pt === 'A' || pt === 'INPUT' || pt === 'SELECT' || pt === 'TEXTAREA'
              || pr === 'button' || pr === 'menuitem' || pr === 'tab') {
            return true;
          }
          p = p.parentElement;
        }
        return false;
      };
      var isSubstantiveListItem = function(node) {
        var cleanTxt = splitWs(collectNonButtonText(node)).join(' ');
        if (cleanTxt.length >= 3) { return true; }
        if (typeof node.querySelectorAll === 'function') {
          var metaEls = node.querySelectorAll('h1,h2,h3,h4,h5,h6,p,dt,dd,time,img');
          for (var mi = 0; mi < metaEls.length; mi++) {
            var metaEl = metaEls[mi];
            if (!metaEl || !isVisibleWithArea(metaEl)) { continue; }
            if (isInsideInteractiveTrigger(metaEl, node)) { continue; }
            if (String(metaEl.tagName || '').toUpperCase() === 'IMG') { return true; }
            if (splitWs(collectNonButtonText(metaEl)).join(' ').length > 0) { return true; }
          }
        }
        return false;
      };
      var itemContainerKind = function(node) {
        if (!node || node.nodeType !== 1) { return ''; }
        var tag = String(node.tagName || '').toUpperCase();
        var role = node.getAttribute ? String(node.getAttribute('role') || '').trim().toLowerCase() : '';
        if (tag === 'ARTICLE') { return 'article'; }
        if (tag === 'TR' || role === 'row') { return 'row'; }
        if (tag === 'LI' || role === 'listitem') { return 'listitem'; }
        return '';
      };
      var findRepeatedItemContainer = function(btnEl) {
        if (!btnEl || isInsideChromeLandmark(btnEl)) { return null; }
        var cur = btnEl.parentElement;
        while (cur && cur.nodeType === 1 && cur !== body && cur !== de) {
          var kind = itemContainerKind(cur);
          if (kind && cur.parentElement && !isInsideChromeLandmark(cur)) {
            if (kind === 'listitem' && !isSubstantiveListItem(cur)) {
              cur = cur.parentElement;
              continue;
            }
            var par = cur.parentElement;
            var sibs = par.children || [];
            var sibCount = 0;
            for (var si = 0; si < sibs.length; si++) {
              var sib = sibs[si];
              if (itemContainerKind(sib) === kind && isVisibleWithArea(sib)) {
                if (kind === 'listitem' && !isSubstantiveListItem(sib)) { continue; }
                sibCount += 1;
              }
            }
            if (sibCount >= 2) {
              return { item: cur, parent: par, kind: kind };
            }
          }
          cur = cur.parentElement;
        }
        return null;
      };

      var aboveFoldFocal = [];
      var firstFocalSel = '';
      for (var fbi = 0; fbi < visibleButtons.length; fbi++) {
        var vb = visibleButtons[fbi];
        if (vb.satFilled && vb.rect.top < viewportHeight && vb.rect.bottom > 0) {
          aboveFoldFocal.push(vb);
          if (!firstFocalSel) { firstFocalSel = selectorFor(vb.el); }
        }
      }
      rawFocalCount = aboveFoldFocal.length;

      var itemEls = [];
      var itemSatCounts = [];
      var countBtnIntoItem = function(itemNode) {
        for (var ii2 = 0; ii2 < itemEls.length; ii2++) {
          if (itemEls[ii2] === itemNode) {
            itemSatCounts[ii2] += 1;
            return;
          }
        }
        itemEls.push(itemNode);
        itemSatCounts.push(1);
      };
      var getItemSatCount = function(itemNode) {
        for (var ii3 = 0; ii3 < itemEls.length; ii3++) {
          if (itemEls[ii3] === itemNode) { return itemSatCounts[ii3]; }
        }
        return 0;
      };
      for (var vbi = 0; vbi < visibleButtons.length; vbi++) {
        if (!visibleButtons[vbi].satFilled) { continue; }
        var allMatch = findRepeatedItemContainer(visibleButtons[vbi].el);
        if (allMatch) { countBtnIntoItem(allMatch.item); }
      }

      var focalGroups = [];
      var ungroupedFocalCount = 0;
      for (var afi = 0; afi < aboveFoldFocal.length; afi++) {
        var itemMatch = findRepeatedItemContainer(aboveFoldFocal[afi].el);
        if (itemMatch && getItemSatCount(itemMatch.item) <= 2) {
          var grp = null;
          for (var gi = 0; gi < focalGroups.length; gi++) {
            if (focalGroups[gi].parent === itemMatch.parent && focalGroups[gi].kind === itemMatch.kind) {
              grp = focalGroups[gi];
              break;
            }
          }
          if (!grp) {
            grp = { parent: itemMatch.parent, kind: itemMatch.kind, count: 0, items: [] };
            focalGroups.push(grp);
          }
          grp.count += 1;
          if (grp.items.indexOf(itemMatch.item) === -1) {
            grp.items.push(itemMatch.item);
          }
        } else {
          ungroupedFocalCount += 1;
        }
      }

      effectiveFocalCount = ungroupedFocalCount;
      for (var gj = 0; gj < focalGroups.length; gj++) {
        if (focalGroups[gj].items.length >= 2) {
          repeatedItemActionCount += focalGroups[gj].count;
          effectiveFocalCount += 1;
        } else {
          effectiveFocalCount += focalGroups[gj].count;
        }
      }

      var isMobileBelowFoldFormCta = (
        effectiveFocalCount === 0
        && viewportWidth > 0 && viewportWidth < 500
        && visibleFormControls.length >= 4
        && primaryCta.found && !primaryCta.occluded && !primaryCta.above_fold
        && Boolean(primaryCta.rect && primaryCta.rect.top >= viewportHeight)
      );
      if (isMobileBelowFoldFormCta) {
        mobileBelowFoldFormCta = true;
      }
      if (effectiveFocalCount > 3 || (effectiveFocalCount === 0 && !isMobileBelowFoldFormCta && (visibleFormControls.length >= 2 || visibleSubmitCount > 0))) {
        addAdvisory(
          'A4_FOCAL_COUNT',
          'Above-fold saturated filled primary button count is ' + effectiveFocalCount + ' (expected 1..3)',
          firstFocalSel || (primaryCta.selector || 'body')
        );
      }
    }

    // 4. Advisory ergonomics signals (run ONLY when applicable=true).
    if (ergApplicable) {

      // A1_SCROLL_BACK
      if (bestBtn && !primaryCta.sticky && visibleFormControls.length > 0 && viewportHeight > 0) {
        var ctaForm = closestTag(bestBtn.el, 'FORM');
        var scopedControls = visibleFormControls;
        if (ctaForm) {
          var formControls = [];
          for (var sfi = 0; sfi < visibleFormControls.length; sfi++) {
            if (nodeContains(ctaForm, visibleFormControls[sfi].el)) {
              formControls.push(visibleFormControls[sfi]);
            }
          }
          if (formControls.length >= 2) { scopedControls = formControls; }
        }
        var firstCtrlTop = scopedControls[0].rect.top;
        var lastCtrlBottom = scopedControls[0].rect.bottom;
        for (var sci = 1; sci < scopedControls.length; sci++) {
          if (scopedControls[sci].rect.top < firstCtrlTop) { firstCtrlTop = scopedControls[sci].rect.top; }
          if (scopedControls[sci].rect.bottom > lastCtrlBottom) { lastCtrlBottom = scopedControls[sci].rect.bottom; }
        }
        var cRect = bestBtn.rect;
        if (cRect.top < firstCtrlTop - 1 && ((lastCtrlBottom - cRect.bottom > 0.25 * viewportHeight) || (lastCtrlBottom > viewportHeight && primaryCta.above_fold))) {
          addAdvisory(
            'A1_SCROLL_BACK',
            'Primary CTA (' + primaryCta.selector + ') is positioned above form inputs while controls extend far below (top=' + Math.round(cRect.top) + ', last_control_bottom=' + Math.round(lastCtrlBottom) + ', vh=' + viewportHeight + ') without sticky positioning',
            primaryCta.selector
          );
        }
      }

      // A7_BARREN_REGIONS
      if (viewportWidth > 0 && viewportHeight > 0) {
        var vpArea = viewportWidth * viewportHeight;
        var ctrlMinL = viewportWidth;
        var ctrlMinT = viewportHeight;
        var ctrlMaxR = 0;
        var ctrlMaxB = 0;
        var hasCtrlAboveFold = false;
        for (var ci = 0; ci < visibleFormControls.length; ci++) {
          var cr = visibleFormControls[ci].rect;
          if (cr.top < viewportHeight && cr.bottom > 0 && cr.left < viewportWidth && cr.right > 0) {
            hasCtrlAboveFold = true;
            ctrlMinL = Math.min(ctrlMinL, Math.max(0, cr.left));
            ctrlMinT = Math.min(ctrlMinT, Math.max(0, cr.top));
            ctrlMaxR = Math.max(ctrlMaxR, Math.min(viewportWidth, cr.right));
            ctrlMaxB = Math.max(ctrlMaxB, Math.min(viewportHeight, cr.bottom));
          }
        }
        for (var cbi = 0; cbi < visibleButtons.length; cbi++) {
          var cbr = visibleButtons[cbi].rect;
          if (cbr.top < viewportHeight && cbr.bottom > 0 && cbr.left < viewportWidth && cbr.right > 0) {
            hasCtrlAboveFold = true;
            ctrlMinL = Math.min(ctrlMinL, Math.max(0, cbr.left));
            ctrlMinT = Math.min(ctrlMinT, Math.max(0, cbr.top));
            ctrlMaxR = Math.max(ctrlMaxR, Math.min(viewportWidth, cbr.right));
            ctrlMaxB = Math.max(ctrlMaxB, Math.min(viewportHeight, cbr.bottom));
          }
        }
        var controlRegionArea = hasCtrlAboveFold ? Math.max(0, ctrlMaxR - ctrlMinL) * Math.max(0, ctrlMaxB - ctrlMinT) : 0;

        var rawBoxes = doc.querySelectorAll('div,section,aside,article,main');
        var barrenEls = [];
        var barrenArea = 0;
        for (var bxi = 0; bxi < rawBoxes.length; bxi++) {
          var bx = rawBoxes[bxi];
          if (!isVisibleWithArea(bx)) { continue; }
          var bxCs = window.getComputedStyle(bx);
          if (bxCs && bxCs.position === 'fixed') { continue; }
          var ancestorCounted = false;
          for (var abi = 0; abi < barrenEls.length; abi++) {
            if (nodeContains(barrenEls[abi], bx)) { ancestorCounted = true; break; }
          }
          if (ancestorCounted) { continue; }
          var bxr = getRect(bx);
          if (!bxr) { continue; }
          var visW = Math.max(0, Math.min(viewportWidth, bxr.right) - Math.max(0, bxr.left));
          var visH = Math.max(0, Math.min(viewportHeight, bxr.bottom) - Math.max(0, bxr.top));
          var visArea = visW * visH;
          if (visArea < 0.08 * vpArea) { continue; }
          if (typeof bx.querySelector === 'function') {
            if (bx.querySelector("a[href],button,input,select,textarea,[role='button']")) { continue; }
            if (bx.querySelector('img,svg,canvas,video,audio,iframe,table,pre,code')) { continue; }
          }
          var bxText = String(bx.innerText || bx.textContent || '').trim();
          if (bxText.length >= 40) { continue; }
          barrenEls.push(bx);
          barrenArea += visArea;
        }
        if (barrenEls.length > 0 && barrenArea > controlRegionArea) {
          addAdvisory(
            'A7_BARREN_REGIONS',
            'Empty/low-information region area (' + Math.round(barrenArea) + 'px2 across ' + barrenEls.length + ' box(es)) exceeds above-fold control region area (' + Math.round(controlRegionArea) + 'px2)',
            selectorFor(barrenEls[0])
          );
        }
      }

      // A8_BLANK_CANVAS
      var textInputs = [];
      var blankInputs = [];
      for (var tii = 0; tii < visibleFormControls.length; tii++) {
        var tie = visibleFormControls[tii].el;
        var tiTag = String(tie.tagName || '').toUpperCase();
        var isTextControl = false;
        if (tiTag === 'TEXTAREA') {
          isTextControl = true;
        } else if (tiTag === 'INPUT') {
          var tiType = String(tie.type || (tie.getAttribute ? tie.getAttribute('type') : '') || 'text').toLowerCase();
          if (tiType === '' || tiType === 'text' || tiType === 'search' || tiType === 'url' || tiType === 'tel' || tiType === 'email' || tiType === 'number' || tiType === 'password') {
            isTextControl = true;
          }
        }
        if (!isTextControl) { continue; }
        textInputs.push(tie);
        var valStr = String(tie.value || '').trim();
        var phStr = tie.getAttribute ? String(tie.getAttribute('placeholder') || '').trim() : '';
        if (!valStr && !phStr) {
          blankInputs.push(tie);
        }
      }
      if (textInputs.length > 0 && (blankInputs.length * 2 >= textInputs.length)) {
        addAdvisory(
          'A8_BLANK_CANVAS',
          blankInputs.length + ' of ' + textInputs.length + ' visible text inputs lack both default value and placeholder guidance',
          selectorFor(blankInputs[0])
        );
      }

      // A9_DISABLED_NO_REASON
      if (bestBtn && primaryCta.disabled) {
        var dCta = bestBtn.el;
        var hasTitle = Boolean(dCta.getAttribute && String(dCta.getAttribute('title') || '').trim());
        var hasDescribedBy = false;
        if (dCta.getAttribute) {
          var dbRaw = String(dCta.getAttribute('aria-describedby') || '').trim();
          if (dbRaw) {
            var dbIds = splitWs(dbRaw);
            for (var dbi = 0; dbi < dbIds.length; dbi++) {
              if (typeof doc.getElementById === 'function') {
                var dbEl = doc.getElementById(dbIds[dbi]);
                if (dbEl && String(dbEl.innerText || dbEl.textContent || '').trim()) {
                  hasDescribedBy = true;
                  break;
                }
              } else {
                hasDescribedBy = true;
                break;
              }
            }
          }
        }
        var hasSiblingReason = false;
        var dParent = dCta.parentElement;
        if (dParent && dParent.childNodes) {
          for (var sni = 0; sni < dParent.childNodes.length; sni++) {
            var sib = dParent.childNodes[sni];
            if (!sib || sib === dCta) { continue; }
            if (sib.nodeType === 3) {
              if (String(sib.nodeValue || '').trim().length >= 4) { hasSiblingReason = true; break; }
            } else if (sib.nodeType === 1 && isElementVisible(sib)) {
              var sTag = String(sib.tagName || '').toUpperCase();
              if (sTag === 'BUTTON' || sTag === 'INPUT' || sTag === 'SELECT' || sTag === 'TEXTAREA') { continue; }
              if (String(sib.innerText || sib.textContent || '').trim().length >= 4) { hasSiblingReason = true; break; }
            }
          }
        }
        if (!hasTitle && !hasDescribedBy && !hasSiblingReason) {
          addAdvisory(
            'A9_DISABLED_NO_REASON',
            'Primary CTA (' + primaryCta.selector + ') is disabled without title, aria-describedby, or adjacent explanatory text',
            primaryCta.selector
          );
        }
      }

      // H1_CLIPPED_LABEL
      var labelNodes = doc.querySelectorAll("button,label,h1,h2,h3,h4,h5,h6,[role='button']");
      var clippedEls = [];
      for (var cli = 0; cli < labelNodes.length; cli++) {
        var cle = labelNodes[cli];
        if (!isVisibleWithArea(cle)) { continue; }
        var clText = String(cle.innerText || cle.textContent || '').trim();
        if (!clText) { continue; }
        var clCs = window.getComputedStyle(cle);
        if (!clCs) { continue; }
        var ovX = clCs.overflowX || clCs.overflow || 'visible';
        var tOv = clCs.textOverflow || 'clip';
        if (ovX !== 'visible' && cle.clientWidth > 0 && cle.scrollWidth > cle.clientWidth + 1 && tOv !== 'ellipsis') {
          clippedEls.push(cle);
        }
      }
      if (clippedEls.length > 0) {
        addAdvisory(
          'H1_CLIPPED_LABEL',
          clippedEls.length + ' visible button/label/heading element(s) clip text without ellipsis (first: ' + selectorFor(clippedEls[0]) + ')',
          selectorFor(clippedEls[0])
        );
      }

      // H3_SMALL_TARGET (WCAG 2.5.8 <24px on desktop AND mobile, honoring inline-link, true checkbox/radio label, and unmodified UA-control exceptions)
      var hasAuthorAxisSize = function(el, cs, axis) {
        var wm = String((cs && cs.writingMode) || '').toLowerCase();
        var isVert = (wm.indexOf('vertical') === 0 || wm.indexOf('sideways') === 0);
        var props = (axis === 'w')
          ? (isVert ? ['width', 'max-width', 'block-size', 'max-block-size'] : ['width', 'max-width', 'inline-size', 'max-inline-size'])
          : (isVert ? ['height', 'max-height', 'inline-size', 'max-inline-size'] : ['height', 'max-height', 'block-size', 'max-block-size']);
        var camel = {
          'width': 'width', 'max-width': 'maxWidth', 'height': 'height', 'max-height': 'maxHeight',
          'inline-size': 'inlineSize', 'max-inline-size': 'maxInlineSize',
          'block-size': 'blockSize', 'max-block-size': 'maxBlockSize'
        };
        var isExplicit = function(val) {
          var s = String(val || '').trim().toLowerCase();
          return Boolean(s && s !== 'auto' && s !== 'none' && s !== 'initial' && s !== 'inherit' && s !== 'unset');
        };
        var styleHasAny = function(st) {
          if (!st) { return false; }
          for (var pi = 0; pi < props.length; pi++) {
            var p = props[pi];
            var v = (typeof st.getPropertyValue === 'function') ? st.getPropertyValue(p) : '';
            if (!v) { v = st[camel[p]]; }
            if (isExplicit(v)) { return true; }
          }
          return false;
        };
        if (styleHasAny(el.style)) { return true; }
        var matchFn = el.matches || el.webkitMatchesSelector;
        if (typeof matchFn !== 'function' || !doc.styleSheets) { return false; }
        var mediaActive = function(mediaList) {
          var mt = mediaList && mediaList.mediaText ? String(mediaList.mediaText).trim() : '';
          if (!mt || mt.toLowerCase() === 'all') { return true; }
          if (typeof window.matchMedia !== 'function') { return true; }
          try { return Boolean(window.matchMedia(mt).matches); } catch (e) { return false; }
        };
        var scanRules = function(rules) {
          if (!rules) { return false; }
          for (var ri = 0; ri < rules.length; ri++) {
            var rule = rules[ri];
            if (!rule) { continue; }
            if (rule.selectorText && rule.style) {
              var matched = false;
              try { matched = matchFn.call(el, rule.selectorText); } catch (e) { matched = false; }
              if (matched && styleHasAny(rule.style)) { return true; }
            } else if (rule.cssRules) {
              if (rule.media && !mediaActive(rule.media)) { continue; }
              if (rule.type === 12 && rule.conditionText && window.CSS && typeof window.CSS.supports === 'function') {
                try { if (!window.CSS.supports(rule.conditionText)) { continue; } } catch (e) { continue; }
              }
              if (scanRules(rule.cssRules)) { return true; }
            }
          }
          return false;
        };
        for (var si = 0; si < doc.styleSheets.length; si++) {
          var sheet = doc.styleSheets[si];
          if (!sheet || sheet.disabled) { continue; }
          if (sheet.media && !mediaActive(sheet.media)) { continue; }
          try {
            if (scanRules(sheet.cssRules)) { return true; }
          } catch (e) {}
        }
        return false;
      };
      var isUserAgentOrLabeledTarget = function(el, cs, stRect) {
        var tag = String(el.tagName || '').toUpperCase();
        var typ = tag === 'INPUT' ? String(el.type || '').toLowerCase() : '';
        var isCheckOrRadio = (tag === 'INPUT' && (typ === 'checkbox' || typ === 'radio'));
        var isUaWidget = (tag === 'SELECT') || isCheckOrRadio || (tag === 'INPUT' && typ === 'range');
        if (!isUaWidget) { return false; }
        if (isCheckOrRadio && hasLargeControlLabel(el)) { return true; }
        var app = String((cs && (cs.appearance || cs.webkitAppearance)) || '').toLowerCase();
        if (!app || app === 'none') { return false; }
        if (stRect.width < 24 && hasAuthorAxisSize(el, cs, 'w')) { return false; }
        if (stRect.height < 24 && hasAuthorAxisSize(el, cs, 'h')) { return false; }
        return true;
      };
      var smallTargetEls = [];
      for (var sti = 0; sti < auditInteractive.length; sti++) {
        var ste = auditInteractive[sti];
        if (ste.tagName === 'INPUT' && String(ste.type || '').toLowerCase() === 'hidden') { continue; }
        if (!isVisibleWithArea(ste)) { continue; }
        var stCs = window.getComputedStyle(ste);
        if (isInlineTextLink(ste, stCs)) { continue; }
        var stRect = getRect(ste);
        if (stRect && stRect.width > 0 && stRect.height > 0 && (stRect.width < 24 || stRect.height < 24)) {
          if (isExemptSrOnlyControl(ste, stCs, stRect) || isUserAgentOrLabeledTarget(ste, stCs, stRect)) { continue; }
          smallTargetEls.push(ste);
        }
      }
      if (smallTargetEls.length > 0) {
        addAdvisory(
          'H3_SMALL_TARGET',
          smallTargetEls.length + ' visible interactive control(s) are smaller than 24x24px (WCAG 2.5.8; first: ' + selectorFor(smallTargetEls[0]) + ')',
          selectorFor(smallTargetEls[0])
        );
      }

      // H4_UNNAMED_CONTROL
      var labelForMap = {};
      var labelForEls = doc.querySelectorAll('label[for]');
      for (var lfi = 0; lfi < labelForEls.length; lfi++) {
        var lfEl = labelForEls[lfi];
        var lfFor = lfEl && lfEl.getAttribute ? String(lfEl.getAttribute('for') || '').trim() : '';
        var lfTxt = lfEl ? String(lfEl.innerText || lfEl.textContent || '').trim() : '';
        if (lfFor && lfTxt) { labelForMap[lfFor] = true; }
      }
      var unnamedEls = [];
      for (var uni = 0; uni < visibleFormControls.length; uni++) {
        var une = visibleFormControls[uni].el;
        var hasName = false;
        if (une.getAttribute) {
          if (String(une.getAttribute('aria-label') || '').trim()) { hasName = true; }
          if (!hasName && String(une.getAttribute('title') || '').trim()) { hasName = true; }
          if (!hasName) {
            var lbBy = String(une.getAttribute('aria-labelledby') || '').trim();
            if (lbBy) {
              var lbIds = splitWs(lbBy);
              for (var lbi = 0; lbi < lbIds.length; lbi++) {
                if (typeof doc.getElementById === 'function') {
                  var refEl = doc.getElementById(lbIds[lbi]);
                  if (refEl && String(refEl.innerText || refEl.textContent || '').trim()) { hasName = true; break; }
                } else {
                  hasName = true;
                  break;
                }
              }
            }
          }
        }
        if (!hasName && une.id && labelForMap[String(une.id)]) { hasName = true; }
        if (!hasName && une.labels && une.labels.length > 0) {
          for (var lni = 0; lni < une.labels.length; lni++) {
            if (String(une.labels[lni].innerText || une.labels[lni].textContent || '').trim()) {
              hasName = true;
              break;
            }
          }
        }
        if (!hasName) {
          var ancLabel = closestTag(une, 'LABEL');
          if (ancLabel && String(ancLabel.innerText || ancLabel.textContent || '').trim()) { hasName = true; }
        }
        if (!hasName) { unnamedEls.push(une); }
      }
      if (unnamedEls.length > 0) {
        addAdvisory(
          'H4_UNNAMED_CONTROL',
          unnamedEls.length + ' visible form control(s) lack an accessible label, aria-label, aria-labelledby, or title (first: ' + selectorFor(unnamedEls[0]) + ')',
          selectorFor(unnamedEls[0])
        );
      }

      // V1_CTA_BELOW_FOLD (desktop advisory)
      if (viewportWidth >= 1024 && viewportHeight > 0 && bestBtn && !primaryCta.sticky) {
        if (bestBtn.rect.bottom > viewportHeight + 4) {
          ctaFoldOverflowPx = Math.round((bestBtn.rect.bottom - viewportHeight) * 10) / 10;
          addAdvisory(
            'V1_CTA_BELOW_FOLD',
            'Primary CTA (' + primaryCta.selector + ') extends ' + ctaFoldOverflowPx + 'px below desktop fold (bottom=' + Math.round(bestBtn.rect.bottom) + ', vh=' + viewportHeight + ')',
            primaryCta.selector
          );
        }
      }

      // V3_COLUMN_IMBALANCE (desktop advisory — top-level dual columns without occupied space below shorter column)
      if (viewportWidth >= 1024 && viewportHeight > 0) {
        var allLayoutEls = doc.querySelectorAll('body,div,main,section,article,aside,form');
        var imbalancedColEl = null;
        for (var li3 = 0; li3 < allLayoutEls.length; li3++) {
          var lEl = allLayoutEls[li3];
          if (!isVisibleWithArea(lEl)) { continue; }
          var lCs = window.getComputedStyle(lEl);
          var lDisp = lCs ? String(lCs.display || '').toLowerCase() : '';
          if (lDisp !== 'grid' && lDisp !== 'inline-grid' && lDisp !== 'flex' && lDisp !== 'inline-flex') {
            continue;
          }
          var lKids = lEl.children || [];
          var visCols = [];
          for (var ki = 0; ki < lKids.length; ki++) {
            var kEl = lKids[ki];
            if (!isVisibleWithArea(kEl)) { continue; }
            var kCs = window.getComputedStyle(kEl);
            if (kCs && (kCs.position === 'fixed' || kCs.position === 'absolute')) { continue; }
            var kRect = getRect(kEl);
            if (!kRect || kRect.width < 200 || kRect.height < 40) { continue; }
            visCols.push({ el: kEl, rect: kRect });
          }
          if (visCols.length < 2) { continue; }
          for (var ca = 0; ca < visCols.length; ca++) {
            for (var cb = ca + 1; cb < visCols.length; cb++) {
              var colA = visCols[ca];
              var colB = visCols[cb];
              var hSep = (colA.rect.right <= colB.rect.left + 8) || (colB.rect.right <= colA.rect.left + 8);
              if (!hSep) { continue; }
              if ((colA.rect.width + colB.rect.width) < 0.55 * viewportWidth && visCols.length > 2) { continue; }
              var vOv = Math.min(colA.rect.bottom, colB.rect.bottom) - Math.max(colA.rect.top, colB.rect.top);
              var topAligned = Math.abs(colA.rect.top - colB.rect.top) <= 48;
              if (vOv < 20 && !topAligned) { continue; }
              var shorterCol = (colA.rect.bottom < colB.rect.bottom) ? colA : colB;
              var tallerCol = (colA.rect.bottom < colB.rect.bottom) ? colB : colA;
              var spaceBelowOccupied = false;
              for (var cc = 0; cc < visCols.length; cc++) {
                if (cc === ca || cc === cb) { continue; }
                var otherR = visCols[cc].rect;
                var hOvOther = Math.min(shorterCol.rect.right, otherR.right) - Math.max(shorterCol.rect.left, otherR.left);
                if (hOvOther > 20 && otherR.top >= shorterCol.rect.bottom - 8 && otherR.top < tallerCol.rect.bottom) {
                  spaceBelowOccupied = true;
                  break;
                }
              }
              if (spaceBelowOccupied) { continue; }
              var gapPx = Math.round(tallerCol.rect.bottom - shorterCol.rect.bottom);
              if (gapPx > columnBottomGapPx) {
                columnBottomGapPx = gapPx;
                imbalancedColEl = shorterCol.el;
              }
            }
          }
        }
        if (columnBottomGapPx > 0.35 * viewportHeight && imbalancedColEl) {
          addAdvisory(
            'V3_COLUMN_IMBALANCE',
            'Side-by-side desktop columns have ' + columnBottomGapPx + 'px bottom gap (exceeds 35% of viewport height ' + viewportHeight + 'px)',
            selectorFor(imbalancedColEl)
          );
        }
      }

      // V4_CRAMPED_SCROLL_CLIP (advisory)
      var scrollCandEls = doc.querySelectorAll('textarea,pre,code,div,section,aside,article');
      var crampedEls = [];
      for (var v4i = 0; v4i < scrollCandEls.length; v4i++) {
        var v4e = scrollCandEls[v4i];
        if (!isVisibleWithArea(v4e)) { continue; }
        var v4Tag = String(v4e.tagName || '').toUpperCase();
        var v4Cs = window.getComputedStyle(v4e);
        if (!v4Cs) { continue; }
        var v4OvY = String(v4Cs.overflowY || v4Cs.overflow || 'visible').toLowerCase();
        var isCodeOrText = (v4Tag === 'TEXTAREA' || v4Tag === 'PRE' || v4Tag === 'CODE');
        var hasClipOverflow = (v4OvY === 'auto' || v4OvY === 'scroll' || v4OvY === 'hidden' || v4OvY === 'clip');
        if (isCodeOrText) {
          if (v4Tag !== 'TEXTAREA' && !hasClipOverflow) { continue; }
        } else {
          if (!hasClipOverflow) { continue; }
          if (!String(v4e.innerText || v4e.textContent || '').trim()) { continue; }
          if (typeof v4e.querySelector === 'function' && v4e.querySelector('button,input,select,textarea')) { continue; }
        }
        if (v4e.clientHeight > 0 && v4e.scrollHeight > v4e.clientHeight + 4) {
          var v4Fs = parseFloat(v4Cs.fontSize);
          if (isNaN(v4Fs) || v4Fs <= 0) { v4Fs = 14; }
          var v4Lh = parseFloat(v4Cs.lineHeight);
          if (isNaN(v4Lh) || v4Lh <= 0) { v4Lh = v4Fs * 1.4; }
          var v4PadV = (parseFloat(v4Cs.paddingTop) || 0) + (parseFloat(v4Cs.paddingBottom) || 0);
          var v4InnerH = Math.max(0, v4e.clientHeight - v4PadV);
          if (v4InnerH < 1.8 * v4Lh || v4e.clientHeight < 1.8 * v4Lh) {
            crampedEls.push(v4e);
          }
        }
      }
      if (crampedEls.length > 0) {
        addAdvisory(
          'V4_CRAMPED_SCROLL_CLIP',
          crampedEls.length + ' scrollable text/code container(s) clip overflowing content at under 1.8 visible lines (first: ' + selectorFor(crampedEls[0]) + ')',
          selectorFor(crampedEls[0])
        );
      }

      // V5_REDUNDANT_CHOICE_AFFORDANCE (advisory)
      var v5HitEl = null;
      var v5Reason = '';
      var choiceInputs = doc.querySelectorAll("input[type='radio'],input[type='checkbox']");
      for (var v5i = 0; v5i < choiceInputs.length; v5i++) {
        var cInp = choiceInputs[v5i];
        if (!isVisibleWithArea(cInp)) { continue; }
        var cInpCs = window.getComputedStyle(cInp);
        var cAppStd = String((cInpCs && cInpCs.appearance) || '').toLowerCase();
        var cAppWk = String((cInpCs && cInpCs.webkitAppearance) || '').toLowerCase();
        if (cAppStd === 'none' || cAppWk === 'none') { continue; }
        var cRect5 = getRect(cInp);
        if (!cRect5 || cRect5.width <= 2 || cRect5.height <= 2) { continue; }
        var cLbl = closestTag(cInp, 'LABEL');
        if (!cLbl || !isVisibleWithArea(cLbl)) { continue; }
        var cLblCs = window.getComputedStyle(cLbl);
        if (!hasVisibleBorder(cLblCs)) { continue; }
        var cPadH = (parseFloat(cLblCs.paddingLeft) || 0) + (parseFloat(cLblCs.paddingRight) || 0);
        var cRad = parseFloat(cLblCs.borderTopLeftRadius) || parseFloat(cLblCs.borderRadius) || 0;
        if (cPadH >= 12 || cRad >= 6) {
          v5HitEl = cLbl;
          v5Reason = 'Bordered pill/card label (' + selectorFor(cLbl) + ') renders a redundant visible native ' + String(cInp.type || 'choice').toLowerCase() + ' control inside it';
          break;
        }
      }
      if (!v5HitEl) {
        var selectEls = [];
        var textInputRects = [];
        for (var v5j = 0; v5j < visibleFormControls.length; v5j++) {
          var v5Item = visibleFormControls[v5j];
          var v5Tag = String(v5Item.el.tagName || '').toUpperCase();
          if (v5Tag === 'SELECT') {
            selectEls.push(v5Item);
          } else if (v5Tag === 'INPUT') {
            var v5Type = String(v5Item.el.type || (v5Item.el.getAttribute ? v5Item.el.getAttribute('type') : '') || 'text').toLowerCase();
            if (v5Type !== 'radio' && v5Type !== 'checkbox' && v5Type !== 'range' && v5Type !== 'file' && v5Type !== 'color') {
              textInputRects.push(v5Item);
            }
          }
        }
        for (var si5 = 0; si5 < selectEls.length && !v5HitEl; si5++) {
          var sItem = selectEls[si5];
          var sCs5 = window.getComputedStyle(sItem.el);
          var sAppStd = String((sCs5 && sCs5.appearance) || '').toLowerCase();
          var sAppWk = String((sCs5 && sCs5.webkitAppearance) || '').toLowerCase();
          if (sAppStd === 'none' || sAppWk === 'none') { continue; }
          for (var ti5 = 0; ti5 < textInputRects.length; ti5++) {
            var tItem = textInputRects[ti5];
            var sameRowTop = Math.abs(sItem.rect.top - tItem.rect.top) < 12;
            var sameRowMid = Math.abs((sItem.rect.top + sItem.rect.height / 2) - (tItem.rect.top + tItem.rect.height / 2)) < 12;
            var rowAdjacent = (sItem.rect.right <= tItem.rect.left + 8) || (tItem.rect.right <= sItem.rect.left + 8);
            if ((sameRowTop || sameRowMid) && rowAdjacent && (tItem.rect.height - sItem.rect.height) > 6) {
              v5HitEl = sItem.el;
              v5Reason = 'Unstyled native select (' + selectorFor(sItem.el) + ', h=' + Math.round(sItem.rect.height) + 'px) is >6px shorter than adjacent input (' + selectorFor(tItem.el) + ', h=' + Math.round(tItem.rect.height) + 'px) in the same row';
              break;
            }
          }
        }
      }
      if (v5HitEl) {
        addAdvisory('V5_REDUNDANT_CHOICE_AFFORDANCE', v5Reason, selectorFor(v5HitEl));
      }
    }

    // 5. Page-wide visual telemetry & mobile visual-vs-DOM inversion check (runs even for 1..2 control mobile forms).
    if (viewportWidth > 0 && viewportWidth <= 640 && visibleFormControls.length > 0) {
      var primaryInputEl = null;
      var formEls = doc.querySelectorAll('form');
      var bestFormCount = 0;
      for (var fi = 0; fi < formEls.length; fi++) {
        var fe = formEls[fi];
        if (!isVisibleWithArea(fe)) { continue; }
        var fCnt = 0;
        for (var fci2 = 0; fci2 < visibleFormControls.length; fci2++) {
          if (nodeContains(fe, visibleFormControls[fci2].el)) { fCnt += 1; }
        }
        if (fCnt > bestFormCount) {
          bestFormCount = fCnt;
          primaryInputEl = fe;
        }
      }
      if (!primaryInputEl) {
        var fallbackUp = visibleFormControls[0].el.parentElement;
        while (fallbackUp && fallbackUp !== body && fallbackUp !== de) {
          var fbTag = String(fallbackUp.tagName || '').toUpperCase();
          if (fbTag === 'SECTION' || fbTag === 'ARTICLE' || fbTag === 'DIV') {
            primaryInputEl = fallbackUp;
            break;
          }
          fallbackUp = fallbackUp.parentElement;
        }
      }
      if (primaryInputEl) {
        var inputRefEl = primaryInputEl;
        var curUp = primaryInputEl;
        while (curUp && curUp.parentElement && curUp.parentElement !== de) {
          var upPar = curUp.parentElement;
          var upParCs = window.getComputedStyle(upPar);
          var upDisp = upParCs ? String(upParCs.display || '').toLowerCase() : '';
          if (upDisp.indexOf('grid') !== -1 || upDisp.indexOf('flex') !== -1) {
            inputRefEl = curUp;
            break;
          }
          if (upPar === body) { break; }
          curUp = upPar;
        }
        var v2Cands = doc.querySelectorAll('section,aside,article,div');
        var v2InvertedEl = null;
        var v2AnchorEl = null;
        for (var v2i = 0; v2i < v2Cands.length; v2i++) {
          var v2c = v2Cands[v2i];
          if (!isVisibleWithArea(v2c)) { continue; }
          var v2Cs = window.getComputedStyle(v2c);
          if (v2Cs && (v2Cs.position === 'fixed' || v2Cs.position === 'sticky')) { continue; }
          var v2r = getRect(v2c);
          if (!v2r || v2r.width < 40 || v2r.height < 20) { continue; }
          if (typeof v2c.querySelector === 'function') {
            if (v2c.querySelector("input:not([type='hidden']):not([type='button']):not([type='submit']):not([type='reset']),select,textarea")) {
              continue;
            }
          }
          var anchorEl = inputRefEl;
          if (nodeContains(anchorEl, v2c) || nodeContains(v2c, anchorEl)) {
            anchorEl = null;
            var walkCtrl = visibleFormControls[0].el;
            while (walkCtrl && walkCtrl.parentElement && walkCtrl.parentElement !== body && walkCtrl.parentElement !== de) {
              if (!nodeContains(walkCtrl.parentElement, v2c)) {
                walkCtrl = walkCtrl.parentElement;
              } else {
                break;
              }
            }
            if (walkCtrl && !nodeContains(walkCtrl, v2c) && !nodeContains(v2c, walkCtrl)) {
              anchorEl = walkCtrl;
            }
          }
          if (!anchorEl || typeof anchorEl.compareDocumentPosition !== 'function') { continue; }
          if ((anchorEl.compareDocumentPosition(v2c) & 4) === 0) { continue; }
          var aRect = getRect(anchorEl);
          if (!aRect) { continue; }
          var horizOverlap = Math.min(v2r.right, aRect.right) - Math.max(v2r.left, aRect.left);
          var verticallyHoisted = (v2r.bottom <= aRect.top + 8) || (v2r.top < aRect.top - 24 && v2r.bottom < aRect.bottom - 24);
          if (horizOverlap > 20 && verticallyHoisted && hasDirectionalReorderBefore(anchorEl, v2c)) {
            v2InvertedEl = v2c;
            v2AnchorEl = anchorEl;
            break;
          }
        }
        if (v2InvertedEl) {
          mobileVisualDomInverted = true;
          addAdvisory(
            'V2_VISUAL_DOM_ORDER',
            'Non-form container (' + selectorFor(v2InvertedEl) + ') follows primary input (' + selectorFor(v2AnchorEl) + ') in DOM order but is visually hoisted above it on narrow viewport via CSS reordering',
            selectorFor(v2InvertedEl)
          );
        }
      }
    }

    // Border nesting & distinct font size telemetry (measured on all pages; V6 warning gated by ergApplicable).
    var borderTags = {
      DIV: 1, SECTION: 1, ARTICLE: 1, ASIDE: 1, MAIN: 1,
      FORM: 1, FIELDSET: 1, PRE: 1, NAV: 1, HEADER: 1, FOOTER: 1
    };
    var borderContainers = doc.querySelectorAll('div,section,article,aside,main,form,fieldset,pre,nav,header,footer');
    var deepestBorderEl = null;
    for (var bi6 = 0; bi6 < borderContainers.length; bi6++) {
      var bEl6 = borderContainers[bi6];
      if (!isVisibleWithArea(bEl6)) { continue; }
      var bCs6 = window.getComputedStyle(bEl6);
      if (!hasVisibleBorder(bCs6)) { continue; }
      var depth6 = 1;
      var curB6 = bEl6.parentElement;
      while (curB6 && curB6.nodeType === 1) {
        var curBTag = String(curB6.tagName || '').toUpperCase();
        if (borderTags[curBTag] && isVisibleWithArea(curB6)) {
          if (hasVisibleBorder(window.getComputedStyle(curB6))) {
            depth6 += 1;
          }
        }
        curB6 = curB6.parentElement;
      }
      if (depth6 > maxBorderNesting) {
        maxBorderNesting = depth6;
        deepestBorderEl = bEl6;
      }
    }
    if (ergApplicable && maxBorderNesting >= 4 && deepestBorderEl) {
      addAdvisory(
        'V6_BORDER_NESTING',
        'Visible bordered container nesting depth reaches ' + maxBorderNesting + ' levels (max recommended: 2..3; deepest: ' + selectorFor(deepestBorderEl) + ')',
        selectorFor(deepestBorderEl)
      );
    }

    var fontSizeSet = {};
    var fontNodes = doc.querySelectorAll('h1,h2,h3,h4,h5,h6,p,label,button,input,textarea,select,pre,small,span');
    for (var fsi = 0; fsi < fontNodes.length; fsi++) {
      var fse = fontNodes[fsi];
      if (!isVisibleWithArea(fse)) { continue; }
      var fsTag = String(fse.tagName || '').toUpperCase();
      if (fsTag === 'INPUT' && String(fse.type || '').toLowerCase() === 'hidden') { continue; }
      var hasTxt = (fsTag === 'INPUT' || fsTag === 'TEXTAREA' || fsTag === 'SELECT')
        || (String(fse.innerText || fse.textContent || '').trim().length > 0);
      if (!hasTxt) { continue; }
      var fsCs = window.getComputedStyle(fse);
      if (fsCs && fsCs.fontSize) {
        var fsVal = parseFloat(fsCs.fontSize);
        if (!isNaN(fsVal) && fsVal > 0) {
          fontSizeSet[String(Math.round(fsVal))] = true;
        }
      }
    }
    distinctFontSizes = Object.keys(fontSizeSet).length;
  } catch (e) {}

  return JSON.stringify({
    dom_metrics: {
      title: doc.title || "",
      root_text_len: text.length,
      scroll_width: sw,
      client_width: cw,
      horizontal_overflow: sw > cw,
      interactive_count: interactive
    },
    audit: {
      zero_size_interactive_count: zeroSizeCount,
      small_tap_target_count: smallTapCount,
      css_custom_property_count: Object.keys(customProps).length,
      landmark_counts: {
        header: doc.querySelectorAll('header').length,
        main: doc.querySelectorAll('main').length,
        nav: doc.querySelectorAll('nav').length,
        aside: doc.querySelectorAll('aside').length,
        button: doc.querySelectorAll('button').length,
        input: doc.querySelectorAll('input').length
      },
      body_contrast_ok: bodyContrastOk,
      ergonomics: {
        applicable: ergApplicable,
        reason: ergReason,
        primary_cta: primaryCta,
        signals: ergSignals,
        visual_telemetry: {
          cta_fold_overflow_px: ctaFoldOverflowPx,
          column_bottom_gap_px: columnBottomGapPx,
          max_border_nesting: maxBorderNesting,
          distinct_font_sizes: distinctFontSizes,
          mobile_visual_dom_inverted: mobileVisualDomInverted,
          mobile_below_fold_form_cta: mobileBelowFoldFormCta,
          repeated_item_action_count: repeatedItemActionCount,
          raw_focal_count: rawFocalCount,
          effective_focal_count: effectiveFocalCount,
          hidden_overridden_count: hiddenOverriddenCount,
          active_modal_detected: Boolean(activeModalEl)
        }
      },
      ergonomics_warnings: ergWarnings
    },
    console_errors: Array.isArray(errs.console) ? errs.console : [],
    page_errors: Array.isArray(errs.page) ? errs.page : []
  });
})();"""

_SWIFT_SOURCE = f"""import AppKit
import Foundation
import WebKit

struct ProbeConfig: Decodable {{
    let mode: String
    let url: String?
    let html: String?
    let baseURL: String?
    let allowedHost: String?
    let allowedPort: Int?
    let width: Int
    let height: Int
    let waitMs: Int
    let clickText: String?
    let htmlHash: String?
    let outPath: String?
    let evalJs: String?
    let resultPath: String
    let timeoutSec: Double
}}

let probeShimJS = \"\"\"
{_PROBE_SHIM_JS}
\"\"\"

let collectMetricsJS = \"\"\"
{_COLLECT_METRICS_JS}
\"\"\"

final class ProbeRunner: NSObject, WebFrameLoadDelegate, WebResourceLoadDelegate, WebPolicyDelegate {{
    let config: ProbeConfig
    let window: NSWindow
    let webView: WebView
    var finished = false
    var appliedInteraction = false
    var clickTextMatched: Bool? = nil
    var loadGeneration = 0
    var nextResourceId = 0
    var activeResourceIds = Set<Int>()
    var lastResourceActivityAt = Date()
    var settleTask: DispatchWorkItem?
    var interactionTask: DispatchWorkItem?

    init(config: ProbeConfig) {{
        self.config = config
        let rect = NSRect(x: 0, y: 0, width: config.width, height: config.height)
        self.window = NSWindow(
            contentRect: rect,
            styleMask: [.borderless],
            backing: .buffered,
            defer: false
        )
        self.webView = WebView(frame: rect, frameName: nil, groupName: nil)!
        super.init()
        self.webView.frame = rect
        self.webView.frameLoadDelegate = self
        self.webView.resourceLoadDelegate = self
        self.webView.policyDelegate = self
        self.webView.drawsBackground = true
        self.window.contentView = self.webView
        self.window.setFrame(rect, display: true)
    }}

    func start() {{
        let timeoutTimer = Timer.scheduledTimer(withTimeInterval: config.timeoutSec, repeats: false) {{ [weak self] _ in
            guard let self = self, !self.finished else {{ return }}
            self.finishWithError(code: "PROBE_TIMEOUT", message: "UI probe timed out after \\(self.config.timeoutSec)s")
        }}
        RunLoop.main.add(timeoutTimer, forMode: .common)

        if config.mode == "html", let html = config.html {{
            let base: URL? = config.baseURL.map {{ URL(fileURLWithPath: $0, isDirectory: true) }}
            webView.mainFrame.loadHTMLString(html, baseURL: base)
        }} else if config.mode == "url", let urlStr = config.url, let url = URL(string: urlStr) {{
            webView.mainFrame.load(URLRequest(url: url))
        }} else {{
            finishWithError(code: "INPUT_INVALID", message: "Invalid probe config mode")
        }}
    }}

    private func isAllowedURL(_ url: URL) -> Bool {{
        let scheme = (url.scheme ?? "").lowercased()
        if let allowedPort = config.allowedPort {{
            guard let rawAllowedHost = config.allowedHost?.lowercased(), !rawAllowedHost.isEmpty else {{
                return false
            }}
            if scheme == "about" {{
                return url.absoluteString.lowercased() == "about:blank"
            }}
            if scheme == "data" || scheme == "blob" {{
                return true
            }}
            if scheme == "http" {{
                let host = (url.host ?? "").lowercased()
                let normalizedHost = (host == "[::1]") ? "::1" : host
                let normalizedAllowed = (rawAllowedHost == "[::1]") ? "::1" : rawAllowedHost
                let effectivePort = url.port ?? 80
                return normalizedHost == normalizedAllowed
                    && effectivePort == allowedPort
                    && url.user == nil
                    && url.password == nil
            }}
            return false
        }}
        if scheme == "http" || scheme == "https" {{
            let host = (url.host ?? "").lowercased()
            let loopback = (host == "127.0.0.1" || host == "localhost" || host == "::1" || host == "[::1]")
            return scheme == "http" && loopback && url.user == nil && url.password == nil
        }}
        return true
    }}

    func webView(_ sender: WebView!, didClearWindowObject windowObject: WebScriptObject!, for frame: WebFrame!) {{
        windowObject?.evaluateWebScript(probeShimJS)
        if config.allowedPort != nil {{
            windowObject?.evaluateWebScript(
                "(function(){{try{{Object.defineProperty(window,'WebSocket',{{value:function(){{throw new Error('WebSocket blocked by allowed-origin policy');}},configurable:false,writable:false}});}}catch(e){{}}}})();"
            )
        }}
    }}

    private func isTrackedResourceURL(_ url: URL) -> Bool {{
        let scheme = (url.scheme ?? "").lowercased()
        return scheme == "http" || scheme == "https" || scheme == "file"
    }}

    func webView(
        _ sender: WebView!,
        identifierForInitialRequest request: URLRequest!,
        from dataSource: WebDataSource!
    ) -> Any! {{
        nextResourceId += 1
        return NSNumber(value: nextResourceId)
    }}

    func webView(
        _ sender: WebView!,
        resource identifier: Any!,
        willSend request: URLRequest!,
        redirectResponse: URLResponse!,
        from dataSource: WebDataSource!
    ) -> URLRequest! {{
        guard let req = request, let url = req.url else {{
            if let num = identifier as? NSNumber {{
                activeResourceIds.remove(num.intValue)
            }}
            return config.allowedPort != nil ? nil : request
        }}
        if isAllowedURL(url) {{
            if let num = identifier as? NSNumber, isTrackedResourceURL(url) {{
                activeResourceIds.insert(num.intValue)
                lastResourceActivityAt = Date()
            }}
            return req
        }}
        if let num = identifier as? NSNumber {{
            activeResourceIds.remove(num.intValue)
        }}
        return nil
    }}

    func webView(
        _ sender: WebView!,
        resource identifier: Any!,
        didFinishLoadingFrom dataSource: WebDataSource!
    ) {{
        if let num = identifier as? NSNumber, activeResourceIds.remove(num.intValue) != nil {{
            lastResourceActivityAt = Date()
        }}
    }}

    func webView(
        _ sender: WebView!,
        resource identifier: Any!,
        didFailLoadingWithError error: Error!,
        from dataSource: WebDataSource!
    ) {{
        if let num = identifier as? NSNumber, activeResourceIds.remove(num.intValue) != nil {{
            lastResourceActivityAt = Date()
        }}
    }}

    func webView(
        _ webView: WebView!,
        decidePolicyForNavigationAction actionInformation: [AnyHashable: Any]!,
        request: URLRequest!,
        frame: WebFrame!,
        decisionListener listener: WebPolicyDecisionListener!
    ) {{
        guard let url = request?.url else {{
            if config.allowedPort != nil {{
                listener?.ignore()
            }} else {{
                listener?.use()
            }}
            return
        }}
        if isAllowedURL(url) {{
            listener?.use()
        }} else {{
            listener?.ignore()
        }}
    }}

    func webView(
        _ webView: WebView!,
        decidePolicyForNewWindowAction actionInformation: [AnyHashable: Any]!,
        request: URLRequest!,
        newFrameName frameName: String!,
        decisionListener listener: WebPolicyDecisionListener!
    ) {{
        guard let url = request?.url else {{
            listener?.ignore()
            return
        }}
        if isAllowedURL(url) {{
            listener?.use()
        }} else {{
            listener?.ignore()
        }}
    }}

    func webView(_ sender: WebView!, didFailProvisionalLoadWithError error: Error!, for frame: WebFrame!) {{
        if frame === sender.mainFrame && !finished {{
            finishWithError(code: "LOAD_FAILED", message: error?.localizedDescription ?? "Provisional load failed")
        }}
    }}

    func webView(_ sender: WebView!, didFailLoadWithError error: Error!, for frame: WebFrame!) {{
        if frame === sender.mainFrame && !finished {{
            finishWithError(code: "LOAD_FAILED", message: error?.localizedDescription ?? "Load failed")
        }}
    }}

    func webView(_ sender: WebView!, didStartProvisionalLoadFor frame: WebFrame!) {{
        if frame === sender.mainFrame {{
            loadGeneration += 1
            settleTask?.cancel()
            interactionTask?.cancel()
        }}
    }}

    func webView(_ sender: WebView!, didFinishLoadFor frame: WebFrame!) {{
        guard frame === sender.mainFrame, !finished else {{ return }}
        let generation = loadGeneration
        if !appliedInteraction && (config.clickText != nil || config.htmlHash != nil) {{
            appliedInteraction = true
            startInteractionSequence(generation: generation)
            return
        }}
        scheduleCollect(generation: generation)
    }}

    private func scheduleCollect(generation: Int) {{
        guard !finished, generation == loadGeneration else {{ return }}
        let delay = Double(max(0, config.waitMs)) / 1000.0
        settleTask?.cancel()
        let task = DispatchWorkItem {{ [weak self] in
            self?.collectAndFinish()
        }}
        settleTask = task
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: task)
    }}

    private func startInteractionSequence(generation: Int) {{
        let hasClick = (config.clickText != nil)
        let rawInitial = hasClick
            ? min(max(0.20, Double(max(0, config.waitMs)) / 2000.0), 0.50)
            : 0.10
        let initialDelay = min(rawInitial, max(0.05, config.timeoutSec * 0.15))
        interactionTask?.cancel()
        let task = DispatchWorkItem {{ [weak self] in
            guard let self = self, !self.finished, generation == self.loadGeneration else {{ return }}
            if let hash = self.config.htmlHash {{
                self.applyHash(hash)
            }}
            guard generation == self.loadGeneration else {{ return }}
            if let target = self.config.clickText {{
                let networkIdleBudget = min(
                    max(1.50, Double(max(0, self.config.waitMs)) / 1000.0 * 3.0),
                    max(0.40, self.config.timeoutSec * 0.25)
                )
                let findBudget = min(
                    max(0.65, Double(max(0, self.config.waitMs)) / 1000.0),
                    max(0.30, self.config.timeoutSec * 0.25)
                )
                self.attemptClickText(
                    target: target,
                    generation: generation,
                    networkIdleDeadline: Date().addingTimeInterval(networkIdleBudget),
                    findBudget: findBudget,
                    findDeadline: nil
                )
            }} else {{
                self.scheduleCollect(generation: generation)
            }}
        }}
        interactionTask = task
        DispatchQueue.main.asyncAfter(deadline: .now() + initialDelay, execute: task)
    }}

    private func attemptClickText(
        target: String,
        generation: Int,
        networkIdleDeadline: Date,
        findBudget: TimeInterval,
        findDeadline: Date?
    ) {{
        guard !finished, generation == loadGeneration else {{ return }}
        let now = Date()
        if findDeadline == nil {{
            let ready = webView.stringByEvaluatingJavaScript(from: "String(document.readyState || '')") == "complete"
            let networkQuiet = activeResourceIds.isEmpty && now.timeIntervalSince(lastResourceActivityAt) >= 0.08
            if (!ready || !networkQuiet) && now < networkIdleDeadline {{
                interactionTask?.cancel()
                let pollTask = DispatchWorkItem {{ [weak self] in
                    self?.attemptClickText(
                        target: target,
                        generation: generation,
                        networkIdleDeadline: networkIdleDeadline,
                        findBudget: findBudget,
                        findDeadline: nil
                    )
                }}
                interactionTask = pollTask
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.05, execute: pollTask)
                return
            }}
        }}
        let effectiveFindDeadline = findDeadline ?? now.addingTimeInterval(findBudget)
        let clicked = tryClickText(target)
        if clicked {{
            clickTextMatched = true
        }}
        guard !finished, generation == loadGeneration else {{ return }}
        if clicked {{
            scheduleCollect(generation: generation)
            return
        }}
        if Date() < effectiveFindDeadline {{
            interactionTask?.cancel()
            let pollTask = DispatchWorkItem {{ [weak self] in
                self?.attemptClickText(
                    target: target,
                    generation: generation,
                    networkIdleDeadline: networkIdleDeadline,
                    findBudget: findBudget,
                    findDeadline: effectiveFindDeadline
                )
            }}
            interactionTask = pollTask
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.06, execute: pollTask)
        }} else {{
            clickTextMatched = false
            scheduleCollect(generation: generation)
        }}
    }}

    private func applyHash(_ hash: String) {{
        guard let data = try? JSONSerialization.data(withJSONObject: [hash]),
              let arguments = String(data: data, encoding: .utf8) else {{ return }}
        let script = "(function(args){{ if (args[0]) {{ window.location.hash = args[0]; }} }})(\\(arguments));"
        _ = webView.stringByEvaluatingJavaScript(from: script)
    }}

    private func tryClickText(_ target: String) -> Bool {{
        guard let data = try? JSONSerialization.data(withJSONObject: [target]),
              let arguments = String(data: data, encoding: .utf8) else {{ return false }}
        let script = \"\"\"
        (function(args) {{
          if (!args[0]) {{ return '0'; }}
          var elements = document.querySelectorAll("a[href],button,[role='button'],[role='tab'],[role='link'],summary,input[type='button'],input[type='submit']");
          for (var i = 0; i < elements.length; i++) {{
            var el = elements[i];
            var isDisabled = Boolean(el.disabled)
              || (el.getAttribute && (el.getAttribute('disabled') !== null || String(el.getAttribute('aria-disabled') || '').toLowerCase() === 'true'));
            if (!isDisabled && typeof el.matches === 'function') {{
              try {{ if (el.matches(':disabled')) {{ isDisabled = true; }} }} catch (e) {{}}
            }}
            if (isDisabled) {{ continue; }}
            var rect = el.getBoundingClientRect();
            if (rect.width <= 0 || rect.height <= 0 || getComputedStyle(el).visibility !== 'visible') {{ continue; }}
            var visible = true;
            for (var parent = el; parent; parent = parent.parentElement) {{
              if (getComputedStyle(parent).opacity === '0') {{ visible = false; break; }}
            }}
            if (!visible) {{ continue; }}
            var text = el.tagName === 'INPUT' ? el.value : (el.innerText || el.textContent || '');
            if (text.trim() === args[0]) {{
              el.click();
              return '1';
            }}
          }}
          return '0';
        }})(\\(arguments));
        \"\"\"
        return webView.stringByEvaluatingJavaScript(from: script) == "1"
    }}

    func collectAndFinish() {{
        guard !finished else {{ return }}
        finished = true
        settleTask?.cancel()
        interactionTask?.cancel()

        var evalResult: Any = NSNull()
        var evalErrors: [String] = []
        if let evalCode = config.evalJs {{
            if let encodedData = try? JSONSerialization.data(withJSONObject: [evalCode]),
               let encodedArr = String(data: encodedData, encoding: .utf8) {{
                let evalWrapper = \"\"\"
                (function() {{
                  var code = (\\(encodedArr))[0];
                  try {{
                    var v = (0, eval)(code);
                    if (typeof v === 'undefined') {{
                      return JSON.stringify({{ ok: true, value: null }});
                    }}
                    try {{
                      return JSON.stringify({{ ok: true, value: v }});
                    }} catch (serErr) {{
                      return JSON.stringify({{ ok: true, value: String(v) }});
                    }}
                  }} catch (e) {{
                    var head = (e && e.name && e.message) ? (String(e.name) + ': ' + String(e.message)) : String(e);
                    var msg = (e && e.stack && String(e.stack).indexOf(String(e.message || '')) === -1)
                      ? (head + ' (' + String(e.stack) + ')')
                      : ((e && e.stack) ? String(e.stack) : head);
                    return JSON.stringify({{ ok: false, error: msg }});
                  }}
                }})();
                \"\"\"
                if let rawEval = webView.stringByEvaluatingJavaScript(from: evalWrapper),
                   let data = rawEval.data(using: .utf8),
                   let parsed = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {{
                    if let ok = parsed["ok"] as? Bool, ok {{
                        evalResult = parsed["value"] ?? NSNull()
                    }} else if let errStr = parsed["error"] as? String {{
                        evalErrors.append("eval-js error: \\(errStr)")
                    }} else {{
                        evalErrors.append("eval-js error: malformed JS evaluation payload")
                    }}
                }} else {{
                    evalErrors.append("eval-js error: failed to evaluate or decode JS result")
                }}
            }}
        }}

        webView.layoutSubtreeIfNeeded()
        webView.displayIfNeeded()

        guard let rawMetrics = webView.stringByEvaluatingJavaScript(from: collectMetricsJS),
              let data = rawMetrics.data(using: .utf8),
              let parsed = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let domMetrics = parsed["dom_metrics"] as? [String: Any],
              let auditMetrics = parsed["audit"] as? [String: Any],
              let consoleErrors = parsed["console_errors"] as? [String],
              var pageErrors = parsed["page_errors"] as? [String] else {{
            writeResult([
                "ok": false,
                "code": "CAPTURE_FAILED",
                "error": [
                    "code": "CAPTURE_FAILED",
                    "message": "Failed to collect DOM metrics and error logs from WebView",
                ],
            ])
            NSApp.terminate(nil)
            return
        }}
        pageErrors.append(contentsOf: evalErrors)

        var screenshotPathValue: Any = NSNull()
        if let outPath = config.outPath {{
            let bounds = webView.bounds
            guard let rep = webView.bitmapImageRepForCachingDisplay(in: bounds) else {{
                writeResult([
                    "ok": false,
                    "code": "CAPTURE_FAILED",
                    "error": ["code": "CAPTURE_FAILED", "message": "Failed to allocate bitmap representation"],
                ])
                NSApp.terminate(nil)
                return
            }}
            webView.cacheDisplay(in: bounds, to: rep)
            guard let pngData = rep.representation(using: .png, properties: [:]) else {{
                writeResult([
                    "ok": false,
                    "code": "CAPTURE_FAILED",
                    "error": ["code": "CAPTURE_FAILED", "message": "Failed to encode PNG screenshot"],
                ])
                NSApp.terminate(nil)
                return
            }}
            do {{
                let outURL = URL(fileURLWithPath: outPath)
                try FileManager.default.createDirectory(
                    at: outURL.deletingLastPathComponent(),
                    withIntermediateDirectories: true
                )
                try pngData.write(to: outURL, options: .atomic)
                screenshotPathValue = outURL.standardizedFileURL.path
            }} catch {{
                writeResult([
                    "ok": false,
                    "code": "CAPTURE_FAILED",
                    "error": ["code": "CAPTURE_FAILED", "message": "Failed to write PNG: \\(error.localizedDescription)"],
                ])
                NSApp.terminate(nil)
                return
            }}
        }}

        var payload: [String: Any] = [
            "ok": true,
            "engine": "macos-webkit",
            "viewport": ["width": config.width, "height": config.height],
            "screenshot_path": screenshotPathValue,
            "console_errors": consoleErrors,
            "page_errors": pageErrors,
            "dom_metrics": domMetrics,
            "audit": auditMetrics,
            "eval_result": evalResult,
        ]
        if config.clickText != nil {{
            payload["click_text_matched"] = clickTextMatched ?? false
        }}
        writeResult(payload)
        NSApp.terminate(nil)
    }}

    func finishWithError(code: String, message: String) {{
        finished = true
        settleTask?.cancel()
        interactionTask?.cancel()
        writeResult([
            "ok": false,
            "code": code,
            "error": ["code": code, "message": message],
        ])
        NSApp.terminate(nil)
    }}

    func writeResult(_ dict: [String: Any]) {{
        if let data = try? JSONSerialization.data(withJSONObject: dict, options: []) {{
            try? data.write(to: URL(fileURLWithPath: config.resultPath), options: .atomic)
        }}
    }}
}}

guard CommandLine.arguments.count >= 2 else {{
    fputs("Usage: webkit-probe <config.json>\\n", stderr)
    exit(2)
}}

let configPath = CommandLine.arguments[1]
guard let configData = try? Data(contentsOf: URL(fileURLWithPath: configPath)),
      let config = try? JSONDecoder().decode(ProbeConfig.self, from: configData) else {{
    fputs("Failed to parse probe config\\n", stderr)
    exit(2)
}}

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
let runner = ProbeRunner(config: config)
DispatchQueue.main.async {{
    runner.start()
}}
app.run()
"""


class _ProbeError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def as_payload(self) -> dict:
        return {
            "ok": False,
            "code": self.code,
            "error": {
                "code": self.code,
                "message": self.message,
            },
        }


class _ProbeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _ProbeError("INPUT_INVALID", message)


def _has_traversal(raw: str) -> bool:
    if "\x00" in raw:
        return True
    parts = PurePosixPath(raw.replace("\\", "/")).parts
    return ".." in parts


def _parse_allowed_origin(raw_origin: str | None) -> tuple[str, int] | None:
    if raw_origin is None:
        return None
    if not isinstance(raw_origin, str) or not raw_origin.strip():
        raise _ProbeError("INPUT_INVALID", "--allowed-origin must be a non-empty loopback http:// origin")
    if (
        "\x00" in raw_origin
        or any(ch in raw_origin for ch in ("\r", "\n", "\t", " ", "?", "#"))
        or raw_origin != raw_origin.strip()
    ):
        raise _ProbeError("INPUT_INVALID", "--allowed-origin contains forbidden whitespace, query, fragment, or control characters")
    try:
        parsed = urlparse(raw_origin)
    except ValueError as exc:
        raise _ProbeError("INPUT_INVALID", f"Invalid --allowed-origin: {exc}") from exc
    if parsed.scheme.lower() != "http":
        raise _ProbeError("INPUT_INVALID", "--allowed-origin must use the http:// scheme")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise _ProbeError("INPUT_INVALID", "--allowed-origin must not contain userinfo")
    if parsed.path or parsed.params or parsed.query or parsed.fragment:
        raise _ProbeError("INPUT_INVALID", "--allowed-origin must not contain a path, params, query, or fragment")
    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_LOOPBACK_HOSTS:
        raise _ProbeError(
            "INPUT_INVALID",
            f"--allowed-origin host {host or '<empty>'!r} is forbidden; only loopback hosts (127.0.0.1, localhost, [::1]) are allowed",
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise _ProbeError("INPUT_INVALID", f"Invalid port in --allowed-origin: {exc}") from exc
    if port is None or not (1 <= port <= 65535):
        raise _ProbeError("INPUT_INVALID", "--allowed-origin must specify an explicit port within 1..65535")
    expected_netloc = f"[{host}]:{port}" if host == "::1" else f"{host}:{port}"
    if parsed.netloc.lower() != expected_netloc or raw_origin.lower() != f"http://{expected_netloc}":
        raise _ProbeError("INPUT_INVALID", "--allowed-origin must be a canonical http://<loopback-host>:<port> origin")
    return host, port


def _validate_loopback_url(raw_url: str) -> str:
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise _ProbeError("INPUT_INVALID", "--url must be a non-empty loopback HTTP URL")
    if "\x00" in raw_url or any(ch in raw_url for ch in ("\r", "\n", "\t")) or raw_url != raw_url.strip():
        raise _ProbeError("INPUT_INVALID", "--url contains forbidden whitespace or control characters")
    try:
        parsed = urlparse(raw_url)
    except ValueError as exc:
        raise _ProbeError("INPUT_INVALID", f"Invalid URL: {exc}") from exc
    if parsed.scheme.lower() != "http":
        raise _ProbeError(
            "INPUT_INVALID",
            "Only http:// loopback URLs (127.0.0.1, localhost, [::1]) are permitted",
        )
    if parsed.username is not None or parsed.password is not None:
        raise _ProbeError("INPUT_INVALID", "Credentials are not permitted in --url")
    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_LOOPBACK_HOSTS:
        raise _ProbeError(
            "INPUT_INVALID",
            f"External host {host or '<empty>'!r} is forbidden; only loopback hosts (127.0.0.1, localhost, [::1]) are allowed",
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise _ProbeError("INPUT_INVALID", f"Invalid port in --url: {exc}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise _ProbeError("INPUT_INVALID", "URL port must be between 1 and 65535")
    return raw_url


def _validate_html_path(raw_path: str) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise _ProbeError("INPUT_INVALID", "--html must be a non-empty file path")
    if _has_traversal(raw_path):
        raise _ProbeError("INPUT_INVALID", "--html must not contain parent traversal ('..') or NUL bytes")
    candidate = Path(raw_path)
    if not candidate.exists() or not candidate.is_file():
        raise _ProbeError("INPUT_INVALID", f"HTML file does not exist: {raw_path}")
    return candidate.resolve()


def _validate_out_path(raw_path: str, *, allow_dir: bool = False) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise _ProbeError("INPUT_INVALID", "--out must be a non-empty file path")
    if _has_traversal(raw_path):
        raise _ProbeError("INPUT_INVALID", "--out must not contain parent traversal ('..') or NUL bytes")
    candidate = Path(raw_path)
    if not allow_dir and candidate.exists() and candidate.is_dir():
        raise _ProbeError("INPUT_INVALID", f"--out points to an existing directory: {raw_path}")
    return candidate


def _parse_viewport(raw: str, *, flag: str = "--viewport") -> tuple[int, int]:
    match = _VIEWPORT_RE.match(raw or "")
    if not match:
        raise _ProbeError("INPUT_INVALID", f"{flag} must have the format <width>x<height> (e.g. 1440x900)")
    width, height = int(match.group(1)), int(match.group(2))
    if not (1 <= width <= 8192 and 1 <= height <= 8192):
        raise _ProbeError("INPUT_INVALID", f"{flag} width and height must be within 1..8192")
    return width, height


def _parse_viewports(raw: str) -> list[tuple[int, int]]:
    if not isinstance(raw, str) or not raw.strip():
        raise _ProbeError("INPUT_INVALID", "--viewports must be a non-empty comma-separated list of <W>x<H>")
    parts = [part.strip() for part in raw.split(",")]
    if not parts or any(not part for part in parts):
        raise _ProbeError("INPUT_INVALID", "--viewports contains an empty entry")
    if len(parts) > 16:
        raise _ProbeError("INPUT_INVALID", "--viewports supports at most 16 viewports per invocation")
    return [_parse_viewport(part, flag="--viewports") for part in parts]


def _resolve_viewport_out_path(out_path: Path | None, width: int, height: int, *, multi: bool) -> Path | None:
    if out_path is None:
        return None
    if not multi:
        return out_path
    if out_path.exists() and out_path.is_dir():
        return out_path / f"probe-{width}x{height}.png"
    suffix = out_path.suffix or ".png"
    stem = out_path.stem if out_path.suffix else out_path.name
    return out_path.parent / f"{stem}-{width}x{height}{suffix}"


_HARD_ERGONOMICS_IDS = frozenset({"H2_OCCLUDED_CTA", "H4_HIDDEN_ATTR_OVERRIDDEN", "H5_RENDER_LEAK"})
_STRICT_ERGONOMICS_IDS = frozenset({
    "A1_SCROLL_BACK",
    "A8_BLANK_CANVAS",
    "A9_DISABLED_NO_REASON",
    "H1_CLIPPED_LABEL",
    "H3_SMALL_TARGET",
    "H4_UNNAMED_CONTROL",
    "V2_VISUAL_DOM_ORDER",
})


def _compute_audit_issues(entry: dict, *, prefix: str = "", strict_ergonomics: bool = False) -> list[str]:
    issues: list[str] = []
    tag = f"[{prefix}] " if prefix else ""
    if entry.get("ok") is not True:
        issues.append(f"{tag}probe failed")
    for err in entry.get("console_errors") or []:
        issues.append(f"{tag}console_error: {err}")
    for err in entry.get("page_errors") or []:
        issues.append(f"{tag}page_error: {err}")
    dm = entry.get("dom_metrics") or {}
    if dm.get("horizontal_overflow") is True:
        issues.append(
            f"{tag}horizontal_overflow: scroll_width={dm.get('scroll_width')} > client_width={dm.get('client_width')}"
        )
    audit = entry.get("audit") or {}
    zero_count = audit.get("zero_size_interactive_count") or 0
    if isinstance(zero_count, int) and zero_count > 0:
        issues.append(f"{tag}zero_size_interactive_count={zero_count}")
    if audit.get("body_contrast_ok") is False:
        issues.append(f"{tag}body_contrast_ok=false (body text color matches effective background)")
    erg = audit.get("ergonomics")
    if isinstance(erg, dict):
        for sig in erg.get("signals") or []:
            if not isinstance(sig, dict):
                continue
            sig_id = str(sig.get("id") or "").strip()
            if not sig_id:
                continue
            severity = str(sig.get("severity") or "").strip().lower()
            is_hard = severity == "hard" or sig_id in _HARD_ERGONOMICS_IDS
            is_strict_promoted = strict_ergonomics and sig_id in _STRICT_ERGONOMICS_IDS
            if is_hard or is_strict_promoted:
                msg = str(sig.get("message") or "").strip()
                sel = str(sig.get("evidence_selector") or "").strip()
                detail = f"{sig_id}: {msg}" if msg else sig_id
                if sel:
                    detail += f" ({sel})"
                issues.append(f"{tag}{detail}")
    return issues


def _parse_click_text(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 80 or "\0" in raw:
        raise _ProbeError("INPUT_INVALID", "Click text must contain 1..80 characters without NUL")
    return raw.strip()


def _parse_hash(raw: str) -> str:
    if (not isinstance(raw, str) or not raw.startswith("#")
            or any(ch.isspace() or ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in raw)):
        raise _ProbeError("INPUT_INVALID", "Hash must start with # and contain no whitespace or control characters")
    return raw


def _parse_wait_ms(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise _ProbeError("INPUT_INVALID", "--wait-ms must be an integer") from exc
    if not (0 <= value <= 60000):
        raise _ProbeError("INPUT_INVALID", "--wait-ms must be within 0..60000")
    return value


def _parse_timeout(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise _ProbeError("INPUT_INVALID", "--timeout must be a number") from exc
    if not math.isfinite(value) or not (1.0 <= value <= 120.0):
        raise _ProbeError("INPUT_INVALID", "--timeout must be within 1..120 seconds")
    return value


def _load_eval_js(raw: str | None) -> str | None:
    if raw is None:
        return None
    if not raw.startswith("@"):
        return raw
    script_path_raw = raw[1:]
    if not script_path_raw.strip() or _has_traversal(script_path_raw):
        raise _ProbeError("INPUT_INVALID", "--eval-js @file path is invalid or contains '..'")
    script_path = Path(script_path_raw)
    if not script_path.exists() or not script_path.is_file():
        raise _ProbeError("INPUT_INVALID", f"--eval-js file does not exist: {script_path_raw}")
    try:
        return script_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise _ProbeError("INPUT_INVALID", f"Failed to read --eval-js file: {exc}") from exc


def _parse_tag_attrs(attr_str: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for match in _ATTR_RE.finditer(attr_str):
        key = match.group(1).lower()
        val = match.group(2)
        if val is None:
            val = match.group(3)
        if val is None:
            val = match.group(4) or ""
        attrs[key] = html_lib.unescape(val)
    return attrs


def _resolve_local_asset(base_dir: Path, raw_ref: str) -> Path | None:
    ref = raw_ref.strip()
    if not ref:
        return None
    lower = ref.lower()
    if lower.startswith(("http://", "https://", "//", "data:", "blob:", "javascript:", "#", "/")):
        return None
    clean_ref = ref.split("?", 1)[0].split("#", 1)[0].strip()
    if not clean_ref or _has_traversal(clean_ref):
        return None
    candidate = (base_dir / clean_ref).resolve()
    if not candidate.is_relative_to(base_dir) or not candidate.is_file():
        return None
    return candidate


def _inline_local_assets(html_text: str, base_dir: Path) -> str:
    def replace_link(match: re.Match[str]) -> str:
        attrs = _parse_tag_attrs(match.group(1))
        rel_tokens = {tok.lower() for tok in attrs.get("rel", "").split()}
        href = attrs.get("href", "")
        if "stylesheet" not in rel_tokens or not href:
            return match.group(0)
        asset = _resolve_local_asset(base_dir, href)
        if asset is None:
            return match.group(0)
        try:
            css = asset.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return match.group(0)
        safe_css = _CLOSE_STYLE_RE.sub(r"<\\/style", css)
        media = attrs.get("media", "").strip()
        if media:
            escaped_media = html_lib.escape(media, quote=True)
            return f'<style media="{escaped_media}">\n{safe_css}\n</style>'
        return f"<style>\n{safe_css}\n</style>"

    def replace_script(match: re.Match[str]) -> str:
        attrs = _parse_tag_attrs(match.group(1))
        src = attrs.get("src", "")
        if not src:
            return match.group(0)
        asset = _resolve_local_asset(base_dir, src)
        if asset is None:
            return match.group(0)
        try:
            js = asset.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return match.group(0)
        script_type = attrs.get("type", "").strip()
        type_part = f' type="{html_lib.escape(script_type, quote=True)}"' if script_type else ""
        has_defer = "defer" in attrs
        has_async = "async" in attrs
        if has_defer or has_async:
            b64 = base64.b64encode(js.encode("utf-8")).decode("ascii")
            sched = (" defer" if has_defer else "") + (" async" if has_async else "")
            return f'<script{type_part}{sched} src="data:text/javascript;charset=utf-8;base64,{b64}"></script>'
        safe_js = _CLOSE_SCRIPT_RE.sub(r"<\\/script", js)
        return f"<script{type_part}>\n{safe_js}\n</script>"

    out = _LINK_TAG_RE.sub(replace_link, html_text)
    out = _SCRIPT_SRC_TAG_RE.sub(replace_script, out)
    return out


def _inject_probe_shim(html_text: str) -> str:
    shim_tag = f"<script>{_PROBE_SHIM_JS}</script>"
    for pattern in (_HEAD_OPEN_RE, _HTML_OPEN_RE, _DOCTYPE_RE):
        match = pattern.search(html_text)
        if match:
            pos = match.end()
            return html_text[:pos] + "\n" + shim_tag + "\n" + html_text[pos:]
    return shim_tag + "\n" + html_text


def _is_safe_private_dir(path: Path, uid: int) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return (
        stat.S_ISDIR(st.st_mode)
        and not stat.S_ISLNK(st.st_mode)
        and st.st_uid == uid
        and (st.st_mode & 0o077) == 0
    )


def _is_safe_executable(path: Path, uid: int) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return (
        stat.S_ISREG(st.st_mode)
        and not stat.S_ISLNK(st.st_mode)
        and st.st_uid == uid
        and (st.st_mode & 0o022) == 0
        and os.access(path, os.X_OK)
    )


def _compile_macos_webkit_binary(
    swiftc: str,
    target_dir: Path,
    binary_path: Path,
    *,
    cancel_event: Event | None = None,
    deadline: float | None = None,
) -> Path:
    token = f"{os.getpid()}-{uuid.uuid4().hex[:10]}"
    tmp_swift = target_dir / f".webkit-probe-{token}.swift"
    tmp_bin = target_dir / f".webkit-probe-{token}.bin"
    proc: subprocess.Popen[str] | None = None
    try:
        if cancel_event is not None and cancel_event.is_set():
            raise _ProbeError("PROBE_CANCELLED", "UI probe compilation cancelled")
        compile_deadline = time.monotonic() + 60.0
        if deadline is not None:
            compile_deadline = min(compile_deadline, deadline)
        if time.monotonic() >= compile_deadline:
            raise _ProbeError("PROBE_TIMEOUT", "UI probe overall deadline exceeded before compilation")
        tmp_swift.write_text(_SWIFT_SOURCE, encoding="utf-8")
        with tempfile.TemporaryFile(mode="w+b") as log_file:
            proc = subprocess.Popen(
                [
                    swiftc,
                    "-Onone",
                    "-suppress-warnings",
                    str(tmp_swift),
                    "-o",
                    str(tmp_bin),
                    "-framework",
                    "AppKit",
                    "-framework",
                    "WebKit",
                ],
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    _terminate_and_reap_process(proc)
                    raise _ProbeError("PROBE_CANCELLED", "UI probe compilation cancelled")
                if proc.poll() is not None:
                    break
                remaining = compile_deadline - time.monotonic()
                if remaining <= 0:
                    _terminate_and_reap_process(proc)
                    if deadline is not None and time.monotonic() >= deadline:
                        raise _ProbeError("PROBE_TIMEOUT", "UI probe overall deadline exceeded during compilation")
                    raise _ProbeError("ENGINE_UNAVAILABLE", "Compiling macOS WebKit probe helper timed out")
                step = min(remaining, 0.05)
                if cancel_event is not None:
                    cancel_event.wait(step)
                else:
                    time.sleep(step)
            proc.wait(timeout=2.0)
            log_file.seek(0)
            log_text = log_file.read(8192).decode("utf-8", errors="replace")
        if proc.returncode != 0 or not tmp_bin.is_file():
            detail = log_text.strip()[:400]
            raise _ProbeError(
                "ENGINE_UNAVAILABLE",
                f"Failed to compile macOS WebKit probe helper: {detail or f'exit {proc.returncode}'}",
            )
        os.chmod(tmp_bin, 0o700)
        os.replace(tmp_bin, binary_path)
        return binary_path
    except _ProbeError:
        raise
    except subprocess.TimeoutExpired as exc:
        if proc is not None:
            _terminate_and_reap_process(proc)
        raise _ProbeError("ENGINE_UNAVAILABLE", "Compiling macOS WebKit probe helper timed out") from exc
    except OSError as exc:
        if proc is not None:
            _terminate_and_reap_process(proc)
        raise _ProbeError("ENGINE_UNAVAILABLE", f"Failed to prepare macOS WebKit probe cache: {exc}") from exc
    finally:
        if proc is not None and proc.poll() is None:
            _terminate_and_reap_process(proc)
        for leftover in (tmp_swift, tmp_bin):
            try:
                if leftover.exists() or leftover.is_symlink():
                    leftover.unlink()
            except OSError:
                pass


def _ensure_macos_webkit_binary(
    *,
    cancel_event: Event | None = None,
    deadline: float | None = None,
) -> tuple[Path, tempfile.TemporaryDirectory[str] | None]:
    if sys.platform != "darwin":
        raise _ProbeError(
            "ENGINE_UNAVAILABLE",
            f"Local UI probe engine unavailable on platform {sys.platform!r}; requires macOS with swiftc.",
        )
    swiftc = shutil.which("swiftc")
    if not swiftc:
        raise _ProbeError(
            "ENGINE_UNAVAILABLE",
            "Local UI probe engine unavailable: `swiftc` not found on PATH.",
        )
    uid = os.geteuid()
    source_hash = hashlib.sha256(_SWIFT_SOURCE.encode("utf-8")).hexdigest()[:12]
    cache_dir = Path(tempfile.gettempdir()) / f"coco-ui-probe-cache-{uid}"
    binary_path = cache_dir / f"webkit-probe-{source_hash}"

    try:
        if not os.path.lexists(cache_dir):
            os.mkdir(cache_dir, 0o700)
            os.chmod(cache_dir, 0o700)
    except OSError:
        pass

    if _is_safe_private_dir(cache_dir, uid):
        if os.path.lexists(binary_path):
            if _is_safe_executable(binary_path, uid):
                return binary_path, None
        else:
            compiled = _compile_macos_webkit_binary(
                swiftc,
                cache_dir,
                binary_path,
                cancel_event=cancel_event,
                deadline=deadline,
            )
            if _is_safe_executable(compiled, uid):
                return compiled, None

    # Untrusted cache directory or binary (e.g. symlink / wrong owner / loose mode):
    # fall back cleanly to an isolated private temporary directory.
    fallback = tempfile.TemporaryDirectory(prefix="coco-ui-probe-priv-")
    try:
        fallback_dir = Path(fallback.name)
        os.chmod(fallback_dir, 0o700)
        compiled = _compile_macos_webkit_binary(
            swiftc,
            fallback_dir,
            fallback_dir / f"webkit-probe-{source_hash}",
            cancel_event=cancel_event,
            deadline=deadline,
        )
        return compiled, fallback
    except Exception:
        fallback.cleanup()
        raise


def _build_parser() -> _ProbeArgumentParser:
    parser = _ProbeArgumentParser(
        prog="coco-ui-probe",
        description="Local zero-dependency UI render probe for CoCo verification.",
    )
    parser.add_argument("--url", default=None, help="Loopback http:// URL (127.0.0.1, localhost, [::1])")
    parser.add_argument(
        "--allowed-origin",
        default=None,
        help="Optional strict loopback origin http://<host>:<port> restricting all browser requests and navigations",
    )
    parser.add_argument("--html", default=None, help="Path to local HTML file (no '..' traversal)")
    parser.add_argument("--viewport", default="1440x900", help="Viewport size <W>x<H> (default: 1440x900)")
    parser.add_argument(
        "--viewports",
        default=None,
        help="Comma-separated list of <W>x<H> viewports rendered sequentially (overrides --viewport)",
    )
    parser.add_argument(
        "--audit",
        action="store_true",
        default=False,
        help="Collect extended DOM/aesthetic audit metrics and compute audit_passed / audit_issues",
    )
    parser.add_argument(
        "--strict-ergonomics",
        action="store_true",
        default=False,
        help="Promote core HCI ergonomics warnings into blocking audit_issues",
    )
    parser.add_argument("--out", default=None, help="Optional output PNG screenshot path (or directory with --viewports)")
    parser.add_argument("--wait-ms", default="300", help="Post-load settle delay in ms (default: 300)")
    parser.add_argument("--click-text", type=_parse_click_text, help="Click the first visible control with this exact text")
    parser.add_argument("--html-hash", type=_parse_hash, help="Set the URL fragment when rendering --html")
    parser.add_argument("--eval-js", default=None, help="Optional JS expression/script or @path/to/file.js")
    parser.add_argument(
        "--inline-assets",
        action="store_true",
        default=False,
        help="Inline same-directory relative CSS/JS assets when rendering --html",
    )
    parser.add_argument("--timeout", default="20.0", help="Probe timeout in seconds (default: 20.0)")
    parser.add_argument("--json", action="store_true", default=False, help="Emit structured JSON (default)")
    return parser


def _terminate_and_reap_process(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is not None:
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
        return
    try:
        proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=1.5)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


def _execute_single_viewport(
    binary_path: Path,
    *,
    mode: str,
    url_value: str | None,
    html_content: str | None,
    base_url_dir: str | None,
    allowed_host: str | None = None,
    allowed_port: int | None = None,
    width: int,
    height: int,
    wait_ms: int,
    out_path: Path | None,
    eval_js: str | None,
    timeout: float,
    click_text: str | None = None,
    html_hash: str | None = None,
    cancel_event: Event | None = None,
    deadline: float | None = None,
) -> dict:
    if cancel_event is not None and cancel_event.is_set():
        raise _ProbeError("PROBE_CANCELLED", "UI probe cancelled")

    effective_timeout = float(timeout)
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _ProbeError("PROBE_TIMEOUT", "UI probe overall deadline exceeded")
        effective_timeout = min(effective_timeout, max(0.5, remaining))

    with tempfile.TemporaryDirectory(prefix="coco-ui-probe-run-") as run_dir:
        run_root = Path(run_dir)
        config_path = run_root / "config.json"
        result_path = run_root / "result.json"
        stdout_path = run_root / "stdout.txt"
        stderr_path = run_root / "stderr.txt"
        out_abs = str(out_path.resolve()) if out_path is not None else None
        config = {
            "mode": mode,
            "url": url_value,
            "html": html_content,
            "baseURL": base_url_dir,
            "allowedHost": allowed_host,
            "allowedPort": allowed_port,
            "width": width,
            "height": height,
            "waitMs": wait_ms,
            "clickText": click_text,
            "htmlHash": html_hash,
            "outPath": out_abs,
            "evalJs": eval_js,
            "resultPath": str(result_path),
            "timeoutSec": effective_timeout,
        }
        config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")

        cancelled = False
        timed_out = False
        returncode: int | None = None
        with stdout_path.open("w+b") as out_f, stderr_path.open("w+b") as err_f:
            try:
                proc = subprocess.Popen(
                    [str(binary_path), str(config_path)],
                    stdin=subprocess.DEVNULL,
                    stdout=out_f,
                    stderr=err_f,
                )
            except OSError as exc:
                raise _ProbeError("ENGINE_UNAVAILABLE", f"Failed to launch UI probe helper: {exc}") from exc

            proc_deadline = time.monotonic() + effective_timeout + 5.0
            if deadline is not None:
                proc_deadline = min(proc_deadline, deadline + 1.0)
            try:
                while True:
                    rc = proc.poll()
                    if rc is not None:
                        returncode = rc
                        break
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        break
                    now = time.monotonic()
                    if now >= proc_deadline:
                        timed_out = True
                        break
                    slice_sec = min(0.05, max(0.005, proc_deadline - now))
                    if cancel_event is not None:
                        if cancel_event.wait(slice_sec):
                            cancelled = True
                            break
                    else:
                        try:
                            returncode = proc.wait(timeout=slice_sec)
                            break
                        except subprocess.TimeoutExpired:
                            pass
            finally:
                _terminate_and_reap_process(proc)
                if returncode is None:
                    returncode = proc.returncode

        if cancelled:
            raise _ProbeError("PROBE_CANCELLED", "UI probe cancelled")
        if timed_out:
            raise _ProbeError("PROBE_TIMEOUT", f"UI probe process timed out after {effective_timeout:.1f}s")

        if not result_path.is_file():
            err_text = ""
            for log_file in (stderr_path, stdout_path):
                try:
                    raw_log = log_file.read_bytes()[:4096].decode("utf-8", errors="replace").strip()
                except OSError:
                    raw_log = ""
                if raw_log:
                    err_text = raw_log[:400]
                    break
            raise _ProbeError(
                "PROBE_FAILED",
                f"UI probe helper exited {returncode} without writing result: {err_text}",
            )

        try:
            raw_result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise _ProbeError("PROBE_FAILED", f"Failed to parse UI probe result JSON: {exc}") from exc

    if not isinstance(raw_result, dict):
        raise _ProbeError("PROBE_FAILED", "UI probe helper returned non-object JSON")

    if raw_result.get("ok") is not True:
        code = raw_result.get("code")
        if not isinstance(code, str) or not code.strip():
            err = raw_result.get("error")
            code = err.get("code") if isinstance(err, dict) and isinstance(err.get("code"), str) else "PROBE_FAILED"
        msg = ""
        err = raw_result.get("error")
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            msg = err["message"]
        raise _ProbeError(code, msg or "UI probe failed")

    screenshot_resolved: str | None = None
    if out_path is not None:
        resolved_png = out_path.resolve()
        if not resolved_png.is_file():
            raise _ProbeError("CAPTURE_FAILED", f"Screenshot file was not written: {resolved_png}")
        screenshot_resolved = str(resolved_png)

    single_result = {
        "ok": True,
        "engine": str(raw_result.get("engine") or "macos-webkit"),
        "viewport": {"width": width, "height": height},
        "screenshot_path": screenshot_resolved,
        "console_errors": list(raw_result.get("console_errors") or []),
        "page_errors": list(raw_result.get("page_errors") or []),
        "dom_metrics": dict(raw_result.get("dom_metrics") or {}),
        "audit": dict(raw_result.get("audit") or {}),
        "eval_result": raw_result.get("eval_result"),
    }
    if click_text is not None:
        single_result["click_text_matched"] = bool(raw_result.get("click_text_matched") is True)
    return single_result


def run_probe(
    argv: list[str],
    *,
    cancel_event: Event | None = None,
    deadline: float | None = None,
) -> tuple[int, dict]:
    parser = _build_parser()
    args = parser.parse_args(argv)

    has_url = args.url is not None
    has_html = args.html is not None
    if has_url == has_html:
        raise _ProbeError("INPUT_INVALID", "Provide exactly one of --url or --html")
    if has_url and args.html_hash is not None:
        raise _ProbeError("INPUT_INVALID", "--html-hash requires --html")

    multi_viewport = args.viewports is not None
    if multi_viewport:
        viewports = _parse_viewports(args.viewports)
    else:
        viewports = [_parse_viewport(args.viewport)]

    wait_ms = _parse_wait_ms(args.wait_ms)
    timeout = _parse_timeout(args.timeout)
    allowed_origin = _parse_allowed_origin(args.allowed_origin)
    allowed_host = allowed_origin[0] if allowed_origin is not None else None
    allowed_port = allowed_origin[1] if allowed_origin is not None else None
    out_path = _validate_out_path(args.out, allow_dir=multi_viewport) if args.out is not None else None
    eval_js = _load_eval_js(args.eval_js)

    mode: str
    target: str
    url_value: str | None = None
    html_content: str | None = None
    base_url_dir: str | None = None

    if has_url:
        mode = "url"
        url_value = _validate_loopback_url(args.url)
        if allowed_origin is not None:
            parsed_url = urlparse(url_value)
            url_host = (parsed_url.hostname or "").lower()
            url_port = parsed_url.port if parsed_url.port is not None else 80
            if (url_host, url_port) != allowed_origin:
                raise _ProbeError("INPUT_INVALID", "--url origin does not match --allowed-origin")
        target = url_value
    else:
        mode = "html"
        html_path = _validate_html_path(args.html)
        target = str(html_path)
        base_url_dir = str(html_path.parent)
        try:
            raw_html = html_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise _ProbeError("INPUT_INVALID", f"Failed to read HTML file: {exc}") from exc
        if args.inline_assets:
            raw_html = _inline_local_assets(raw_html, html_path.parent)
        html_content = _inject_probe_shim(raw_html)

    if cancel_event is not None and cancel_event.is_set():
        raise _ProbeError("PROBE_CANCELLED", "UI probe cancelled")
    if deadline is not None and time.monotonic() >= deadline:
        raise _ProbeError("PROBE_TIMEOUT", "UI probe overall deadline exceeded")

    binary_path, fallback_cache = _ensure_macos_webkit_binary(
        cancel_event=cancel_event,
        deadline=deadline,
    )
    try:
        if not multi_viewport:
            width, height = viewports[0]
            vp_out = _resolve_viewport_out_path(out_path, width, height, multi=False)
            single = _execute_single_viewport(
                binary_path,
                mode=mode,
                url_value=url_value,
                html_content=html_content,
                base_url_dir=base_url_dir,
                allowed_host=allowed_host,
                allowed_port=allowed_port,
                width=width,
                height=height,
                wait_ms=wait_ms,
                click_text=args.click_text,
                html_hash=args.html_hash,
                out_path=vp_out,
                eval_js=eval_js,
                timeout=timeout,
                cancel_event=cancel_event,
                deadline=deadline,
            )
            payload: dict = {
                "ok": True,
                "engine": single["engine"],
                "target": target,
                "viewport": single["viewport"],
                "screenshot_path": single["screenshot_path"],
                "console_errors": single["console_errors"],
                "page_errors": single["page_errors"],
                "dom_metrics": single["dom_metrics"],
                "eval_result": single["eval_result"],
            }
            if args.click_text is not None:
                payload["click_text_matched"] = bool(single.get("click_text_matched") is True)
            if args.audit or args.strict_ergonomics:
                issues = _compute_audit_issues(single, strict_ergonomics=args.strict_ergonomics)
                payload["audit"] = single["audit"]
                payload["audit_passed"] = bool(single["ok"]) and not issues
                payload["audit_issues"] = issues
            return 0, payload

        viewport_entries: list[dict] = []
        all_issues: list[str] = []
        all_ergonomics_warnings: list[str] = []
        engine_name = "macos-webkit"
        for width, height in viewports:
            vp_out = _resolve_viewport_out_path(out_path, width, height, multi=True)
            res = _execute_single_viewport(
                binary_path,
                mode=mode,
                url_value=url_value,
                html_content=html_content,
                base_url_dir=base_url_dir,
                allowed_host=allowed_host,
                allowed_port=allowed_port,
                width=width,
                height=height,
                wait_ms=wait_ms,
                click_text=args.click_text,
                html_hash=args.html_hash,
                out_path=vp_out,
                eval_js=eval_js,
                timeout=timeout,
                cancel_event=cancel_event,
                deadline=deadline,
            )
            engine_name = res["engine"]
            vp_label = f"{width}x{height}"
            vp_issues = _compute_audit_issues(res, strict_ergonomics=args.strict_ergonomics)
            all_issues.extend(_compute_audit_issues(res, prefix=vp_label, strict_ergonomics=args.strict_ergonomics))
            vp_warnings = (res.get("audit") or {}).get("ergonomics_warnings") or []
            for warn in vp_warnings:
                all_ergonomics_warnings.append(f"[{vp_label}] {warn}")
            entry: dict = {
                "ok": res["ok"],
                "viewport": res["viewport"],
                "screenshot_path": res["screenshot_path"],
                "console_errors": res["console_errors"],
                "page_errors": res["page_errors"],
                "dom_metrics": res["dom_metrics"],
                "eval_result": res["eval_result"],
                "audit": res["audit"],
                "audit_passed": bool(res["ok"]) and not vp_issues,
                "audit_issues": vp_issues,
            }
            if args.click_text is not None:
                entry["click_text_matched"] = bool(res.get("click_text_matched") is True)
            viewport_entries.append(entry)

        all_ok = all(entry.get("ok") is True for entry in viewport_entries)
        multi_payload = {
            "ok": all_ok,
            "engine": engine_name,
            "target": target,
            "viewports": viewport_entries,
            "audit_passed": all_ok and not all_issues,
            "audit_issues": all_issues,
            "ergonomics_warnings": all_ergonomics_warnings,
        }
        if args.click_text is not None:
            multi_payload["click_text_matched"] = bool(viewport_entries) and all(
                entry.get("click_text_matched") is True for entry in viewport_entries
            )
        return 0, multi_payload
    finally:
        if fallback_cache is not None:
            fallback_cache.cleanup()


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        code, payload = run_probe(raw_argv)
    except _ProbeError as exc:
        sys.stdout.write(json.dumps(exc.as_payload(), ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return 2
    except SystemExit as exc:
        # Handle `--help` cleanly without breaking structured error contract.
        return int(exc.code) if isinstance(exc.code, int) else 0
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
