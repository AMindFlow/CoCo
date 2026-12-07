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
    } else if (viewportWidth <= 480 && (rw < 28 || rh < 28)) {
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
      body_contrast_ok: bodyContrastOk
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
    let width: Int
    let height: Int
    let waitMs: Int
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

final class ProbeRunner: NSObject, WebFrameLoadDelegate, WebResourceLoadDelegate {{
    let config: ProbeConfig
    let window: NSWindow
    let webView: WebView
    var finished = false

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

    func webView(_ sender: WebView!, didClearWindowObject windowObject: WebScriptObject!, for frame: WebFrame!) {{
        windowObject?.evaluateWebScript(probeShimJS)
    }}

    func webView(
        _ sender: WebView!,
        resource identifier: Any!,
        willSend request: URLRequest!,
        redirectResponse: URLResponse!,
        from dataSource: WebDataSource!
    ) -> URLRequest! {{
        guard let req = request, let url = req.url else {{ return request }}
        let scheme = (url.scheme ?? "").lowercased()
        if scheme == "http" || scheme == "https" {{
            let host = (url.host ?? "").lowercased()
            let loopback = (host == "127.0.0.1" || host == "localhost" || host == "::1" || host == "[::1]")
            if scheme == "http" && loopback && url.user == nil && url.password == nil {{
                return req
            }}
            return nil
        }}
        return req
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

    func webView(_ sender: WebView!, didFinishLoadFor frame: WebFrame!) {{
        guard frame === sender.mainFrame, !finished else {{ return }}
        let delay = Double(max(0, config.waitMs)) / 1000.0
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) {{ [weak self] in
            self?.collectAndFinish()
        }}
    }}

    func collectAndFinish() {{
        guard !finished else {{ return }}
        finished = true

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

        let payload: [String: Any] = [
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
        writeResult(payload)
        NSApp.terminate(nil)
    }}

    func finishWithError(code: String, message: String) {{
        finished = true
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


def _compute_audit_issues(entry: dict, *, prefix: str = "") -> list[str]:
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
    return issues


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


def _compile_macos_webkit_binary(swiftc: str, target_dir: Path, binary_path: Path) -> Path:
    token = f"{os.getpid()}-{uuid.uuid4().hex[:10]}"
    tmp_swift = target_dir / f".webkit-probe-{token}.swift"
    tmp_bin = target_dir / f".webkit-probe-{token}.bin"
    try:
        tmp_swift.write_text(_SWIFT_SOURCE, encoding="utf-8")
        proc = subprocess.run(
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
            capture_output=True,
            text=True,
            timeout=60.0,
            check=False,
        )
        if proc.returncode != 0 or not tmp_bin.is_file():
            detail = (proc.stderr or proc.stdout or "").strip()[:400]
            raise _ProbeError(
                "ENGINE_UNAVAILABLE",
                f"Failed to compile macOS WebKit probe helper: {detail or f'exit {proc.returncode}'}",
            )
        os.chmod(tmp_bin, 0o700)
        os.replace(tmp_bin, binary_path)
        return binary_path
    except subprocess.TimeoutExpired as exc:
        raise _ProbeError("ENGINE_UNAVAILABLE", "Compiling macOS WebKit probe helper timed out") from exc
    except OSError as exc:
        raise _ProbeError("ENGINE_UNAVAILABLE", f"Failed to prepare macOS WebKit probe cache: {exc}") from exc
    finally:
        for leftover in (tmp_swift, tmp_bin):
            try:
                if leftover.exists() or leftover.is_symlink():
                    leftover.unlink()
            except OSError:
                pass


def _ensure_macos_webkit_binary() -> tuple[Path, tempfile.TemporaryDirectory[str] | None]:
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
            compiled = _compile_macos_webkit_binary(swiftc, cache_dir, binary_path)
            if _is_safe_executable(compiled, uid):
                return compiled, None

    # Untrusted cache directory or binary (e.g. symlink / wrong owner / loose mode):
    # fall back cleanly to an isolated private temporary directory.
    fallback = tempfile.TemporaryDirectory(prefix="coco-ui-probe-priv-")
    try:
        fallback_dir = Path(fallback.name)
        os.chmod(fallback_dir, 0o700)
        compiled = _compile_macos_webkit_binary(
            swiftc, fallback_dir, fallback_dir / f"webkit-probe-{source_hash}"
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
    parser.add_argument("--out", default=None, help="Optional output PNG screenshot path (or directory with --viewports)")
    parser.add_argument("--wait-ms", default="300", help="Post-load settle delay in ms (default: 300)")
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


def _execute_single_viewport(
    binary_path: Path,
    *,
    mode: str,
    url_value: str | None,
    html_content: str | None,
    base_url_dir: str | None,
    width: int,
    height: int,
    wait_ms: int,
    out_path: Path | None,
    eval_js: str | None,
    timeout: float,
) -> dict:
    with tempfile.TemporaryDirectory(prefix="coco-ui-probe-run-") as run_dir:
        run_root = Path(run_dir)
        config_path = run_root / "config.json"
        result_path = run_root / "result.json"
        out_abs = str(out_path.resolve()) if out_path is not None else None
        config = {
            "mode": mode,
            "url": url_value,
            "html": html_content,
            "baseURL": base_url_dir,
            "width": width,
            "height": height,
            "waitMs": wait_ms,
            "outPath": out_abs,
            "evalJs": eval_js,
            "resultPath": str(result_path),
            "timeoutSec": timeout,
        }
        config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")

        try:
            proc = subprocess.run(
                [str(binary_path), str(config_path)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout + 5.0,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise _ProbeError("PROBE_TIMEOUT", f"UI probe process timed out after {timeout}s") from exc
        except OSError as exc:
            raise _ProbeError("ENGINE_UNAVAILABLE", f"Failed to launch UI probe helper: {exc}") from exc

        if not result_path.is_file():
            detail = (proc.stderr or proc.stdout or "").strip()[:400]
            raise _ProbeError(
                "PROBE_FAILED",
                f"UI probe helper exited {proc.returncode} without writing result: {detail}",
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

    return {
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


def run_probe(argv: list[str]) -> tuple[int, dict]:
    parser = _build_parser()
    args = parser.parse_args(argv)

    has_url = args.url is not None
    has_html = args.html is not None
    if has_url == has_html:
        raise _ProbeError("INPUT_INVALID", "Provide exactly one of --url or --html")

    multi_viewport = args.viewports is not None
    if multi_viewport:
        viewports = _parse_viewports(args.viewports)
    else:
        viewports = [_parse_viewport(args.viewport)]

    wait_ms = _parse_wait_ms(args.wait_ms)
    timeout = _parse_timeout(args.timeout)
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

    binary_path, fallback_cache = _ensure_macos_webkit_binary()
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
                width=width,
                height=height,
                wait_ms=wait_ms,
                out_path=vp_out,
                eval_js=eval_js,
                timeout=timeout,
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
            if args.audit:
                issues = _compute_audit_issues(single)
                payload["audit"] = single["audit"]
                payload["audit_passed"] = bool(single["ok"]) and not issues
                payload["audit_issues"] = issues
            return 0, payload

        viewport_entries: list[dict] = []
        all_issues: list[str] = []
        engine_name = "macos-webkit"
        for width, height in viewports:
            vp_out = _resolve_viewport_out_path(out_path, width, height, multi=True)
            res = _execute_single_viewport(
                binary_path,
                mode=mode,
                url_value=url_value,
                html_content=html_content,
                base_url_dir=base_url_dir,
                width=width,
                height=height,
                wait_ms=wait_ms,
                out_path=vp_out,
                eval_js=eval_js,
                timeout=timeout,
            )
            engine_name = res["engine"]
            vp_label = f"{width}x{height}"
            vp_issues = _compute_audit_issues(res)
            all_issues.extend(_compute_audit_issues(res, prefix=vp_label))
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
            viewport_entries.append(entry)

        all_ok = all(entry.get("ok") is True for entry in viewport_entries)
        multi_payload = {
            "ok": all_ok,
            "engine": engine_name,
            "target": target,
            "viewports": viewport_entries,
            "audit_passed": all_ok and not all_issues,
            "audit_issues": all_issues,
        }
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
