// content.js (recorder) - Logs mouse clicks in Gmail with the context TabTab Go's record mode logs.
//
// The click capture (mousedown / mouseup / click) and the click context (page state, candidate labels,
// which one was clicked) are copied from src/content.js, so recordings from both extensions are read
// by analysis/ and training/ in the same way. Keep them in step with that file. The candidates come
// from the same extractor TabTab Go uses (imported, not copied).
import {
  extractCandidates,
  extractOnScreenCandidates,
} from "../../src/tabtabgologic/expandedCandidateExtractor.js";
import { isVisible, roleOf } from "../../src/tabtabgologic/pageReader.js";

(function () {
  "use strict";

  const CLICK_NEAR_MAX_DEPTH = 3; // how far up from a click that missed every candidate to look for one
  const LABEL_MAX_CHARS = 80; // JEV_LABEL_MAX_CHARS in src/content.js
  const MOUSEDOWN_VALID_MS = 500; // a click this soon after a mousedown uses the mousedown's data
  const CLICK_WAIT_MS = 100; // after a mouseup, how long to wait for a click before logging the mouseup

  // Participants record in their own accounts, so their name and address are kept out of the file.
  // Gmail's account button is labelled "Google Account: Jane Doe (jane@example.com)"; TabTab Go's
  // cleanLabel() (pageActions.js) and click_tables.py already reduce that label to "Google Account",
  // so the recorded label gives the same action. Any other email address becomes "[email]".
  const ACCOUNT_BUTTON = 'a[href*="accounts.google.com/SignOutOptions"]';
  const ACCOUNT_LABEL = /^\s*Google Account:/;
  const EMAIL_ADDRESS = /[\p{L}\p{N}._%+-]+@[\p{L}\p{N}-]+(?:\.[\p{L}\p{N}-]+)*/gu;

  function redact(text, element = null) {
    if (ACCOUNT_LABEL.test(text) || element?.closest?.(ACCOUNT_BUTTON)) return "Google Account";
    return text.replace(EMAIL_ADDRESS, "[email]");
  }

  let recording = false;

  /* ========= CLICK CONTEXT (as in src/content.js) ========= */

  let pageState = null; // page the user is on now
  let prevPageState = null; // last page that was different from pageState

  /**
   * Simplified page state, e.g. {site: 'gmail', folder: 'inbox', emailOpen: true, composeOpen: false}.
   * Search queries and message ids are left out on purpose.
   */
  function getPageState() {
    if (window.location.hostname !== "mail.google.com") {
      return {
        site: window.location.hostname,
        path: window.location.pathname,
        dialogOpen: isDialogOpen(),
      };
    }

    const hash = window.location.hash || "#inbox";
    const parts = hash.slice(1).split("?")[0].split("/");
    const base = parts[0] || "inbox";
    // These keep a name in the next segment (#label/Work, #settings/general), so the email id comes one later
    const named = ["label", "category", "settings"].includes(base);
    const nested = named || ["search", "advanced-search"].includes(base);

    return {
      site: "gmail",
      folder: named && parts[1] ? `${base}/${parts[1]}` : base,
      emailOpen: parts.length > (nested ? 2 : 1),
      // A reply written inside an open email doesn't change the URL, but its editor is visible
      composeOpen:
        window.location.search.includes("compose=") ||
        hash.includes("compose=") ||
        isEditorOpen(),
      dialogOpen: isDialogOpen(),
    };
  }

  function isEditorOpen() {
    return Array.from(
      document.querySelectorAll('[contenteditable="true"], [contenteditable=""]'),
    ).some(isVisible);
  }

  function isDialogOpen() {
    return Array.from(
      document.querySelectorAll('[role="dialog"], [role="alertdialog"], dialog[open]'),
    ).some(isVisible);
  }

  /**
   * Whether two labels name the same thing: compared on letters and digits only, one starts
   * with the other ("Inbox351" ~ "Inbox 351 unread", but "Older" !~ "Show more messages")
   */
  function labelsResemble(a, b) {
    const simplify = (text) => (text || "").toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
    const x = simplify(a);
    const y = simplify(b);
    return x.length > 0 && y.length > 0 && (x.startsWith(y) || y.startsWith(x));
  }

  function refreshPageState() {
    const now = getPageState();
    if (JSON.stringify(now) !== JSON.stringify(pageState)) {
      prevPageState = pageState;
      pageState = now;
    }
  }

  /**
   * Clickable elements on the page. On Gmail these are TabTab Go's "Gmail rules" candidates, which is
   * what the recording's `detection: 'gmail-rules'` says.
   */
  function extractPageCandidates() {
    return window.location.hostname === "mail.google.com"
      ? extractCandidates()
      : extractOnScreenCandidates();
  }

  /**
   * What the user saw when they clicked: page state, previous page state,
   * the clickable labels on offer, and which of them was clicked.
   */
  function buildClickContext(candidates, clickedElement, clickedText = null) {
    refreshPageState();

    const real = candidates.filter((c) => c.element);

    // Innermost candidate containing the clicked element (an email row contains its star button)
    let clickedIndex = -1;
    let clickMatch = null;
    real.forEach((c, i) => {
      if (
        c.element.contains(clickedElement) &&
        (clickedIndex < 0 || real[clickedIndex].element.contains(c.element))
      ) {
        clickedIndex = i;
        clickMatch = "on";
      }
    });

    // Clicked beside a candidate rather than on it: use the nearest ancestor that contains
    // candidates, but only if it contains exactly one and its label resembles what was clicked
    let el = clickedElement;
    for (
      let depth = 0;
      clickedIndex < 0 && el && depth <= CLICK_NEAR_MAX_DEPTH;
      depth++, el = el.parentElement
    ) {
      const inside = real.flatMap((c, i) => (el.contains(c.element) ? [i] : []));
      if (
        inside.length === 1 &&
        (clickedText === null || labelsResemble(clickedText, candidateLabel(real[inside[0]])))
      ) {
        clickedIndex = inside[0];
        clickMatch = "near";
      }
      if (inside.length > 0) break;
    }

    const labels = real.map(candidateLabel);
    return {
      pageState: pageState,
      prevPageState: prevPageState,
      candidates: labels,
      clickedCandidateIndex: clickedIndex,
      clickedLabel: clickedIndex >= 0 ? labels[clickedIndex] : null,
      clickedRole: clickedIndex >= 0 ? roleOf(real[clickedIndex].element) : null,
      clickMatch: clickMatch, // 'on' the candidate, 'near' it, or null (no candidate)
    };
  }

  function candidateLabel(button) {
    const f = button.features || {};
    // Redacted before it is shortened, so a cut can't leave part of an address behind
    return redact(f.name || f.ariaLabel || f.tooltip || f.text || f.title || f.tagName || "", button.element)
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, LABEL_MAX_CHARS);
  }

  /* ========= CURSOR TRACKING (as in src/content.js) ========= */

  let lastCursorPosition = { x: 0, y: 0 };
  let totalCursorDistance = 0;

  function trackCursorMovement(e) {
    if (!recording) return;
    const dx = e.clientX - lastCursorPosition.x;
    const dy = e.clientY - lastCursorPosition.y;
    totalCursorDistance += Math.sqrt(dx * dx + dy * dy);
    lastCursorPosition.x = e.clientX;
    lastCursorPosition.y = e.clientY;
  }

  function resetCursorTracking() {
    totalCursorDistance = 0;
  }

  /* ========= CLICK CAPTURE ========= */

  /**
   * The interactive element a click landed in, and its text
   */
  function describeTarget(clickedElement) {
    let targetElement = clickedElement;
    const interactiveTags = ["BUTTON", "A", "INPUT", "SELECT", "TEXTAREA", "IMG"];
    if (!interactiveTags.includes(clickedElement.tagName)) {
      const interactive = clickedElement.closest(
        'button, a, img, [role="button"], [role="link"], [onclick], [tabindex]',
      );
      if (interactive) targetElement = interactive;
    }

    const elementText = redact(
      targetElement.getAttribute("aria-label") ||
        targetElement.getAttribute("data-tooltip") ||
        targetElement.title ||
        targetElement.textContent?.trim() ||
        targetElement.alt ||
        targetElement.value ||
        targetElement.tagName.toLowerCase(),
      targetElement,
    ).slice(0, 100);

    return { targetElement, elementText };
  }

  function logClick(elementText, context) {
    const data = {
      timestamp: Date.now(),
      elementText: elementText.substring(0, 100),
      cursorTraveledDistancePx: totalCursorDistance,
      context: context,
    };
    resetCursorTracking();
    chrome.runtime.sendMessage({ action: "logClick", data }).catch((error) => {
      // The extension was reloaded or removed: this page's script can no longer reach it
      console.warn("Recorder: could not log a click:", error.message);
    });
  }

  // Gmail prevents the click event on some controls (e.g. a draft's Close button), so a mousedown is
  // remembered and logged on mouseup when no click follows
  let lastMouseDown = null;
  let mouseDownLogged = false;

  function onMouseDown(event) {
    if (!recording) return;
    const { elementText } = describeTarget(event.target);
    // Context is captured now, before the click changes the page
    lastMouseDown = {
      timestamp: Date.now(),
      elementText: elementText,
      context: buildClickContext(extractPageCandidates(), event.target, elementText),
    };
    mouseDownLogged = false;
  }

  async function onMouseUp() {
    if (!recording || !lastMouseDown || mouseDownLogged) return;
    const pending = lastMouseDown;
    await new Promise((resolve) => setTimeout(resolve, CLICK_WAIT_MS));
    if (mouseDownLogged || lastMouseDown !== pending) return; // the click event logged it
    mouseDownLogged = true;
    lastMouseDown = null;
    logClick(pending.elementText, pending.context);
  }

  function onClick(event) {
    if (!recording) return;

    let elementText;
    let context;
    if (lastMouseDown && Date.now() - lastMouseDown.timestamp < MOUSEDOWN_VALID_MS) {
      ({ elementText, context } = lastMouseDown);
    } else {
      ({ elementText } = describeTarget(event.target));
      context = buildClickContext(extractPageCandidates(), event.target, elementText);
    }

    mouseDownLogged = true;
    lastMouseDown = null;
    logClick(elementText, context);
  }

  /* ========= SETUP ========= */

  function setRecording(active) {
    recording = active;
    resetCursorTracking();
    lastMouseDown = null;
  }

  chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
    if (request.action === "ping") {
      sendResponse({ ok: true });
    } else if (request.action === "recordingChanged") {
      setRecording(request.recording);
      sendResponse({ ok: true });
    }
    return false;
  });

  async function init() {
    document.addEventListener("mousemove", trackCursorMovement);
    document.addEventListener("mousedown", onMouseDown, true);
    document.addEventListener("mouseup", onMouseUp, true);
    document.addEventListener("click", onClick, true);

    // Gmail is a single-page app: folder / open email / compose changes show up as hash changes
    refreshPageState();
    window.addEventListener("hashchange", refreshPageState);
    window.addEventListener("popstate", refreshPageState);

    try {
      const { recordingActive } = await chrome.storage.local.get("recordingActive");
      setRecording(Boolean(recordingActive));
    } catch (error) {
      console.warn("Recorder: could not read the recording state:", error.message);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
