// redaction.js - Keeps the contents of people's emails out of what is logged and ranked: the labels of
// the clickable elements (click context, Jev's and the local model's options) and the text of a click.
// Used by TabTab Go (src/content.js) and the recorder (recorder/src/content.js), so both log the same.
//
// What a click does stays readable: Gmail's own buttons, folders and labels keep their names. What is
// written by or about people becomes a fixed label:
//   - an email row in the list, and the subject link inside it -> EMAIL_ROW_LABEL (pageActions.js and
//     click_tables.py turn every row into "open-email" anyway)
//   - a link or button in a message's body -> EMAIL_LINK_LABEL, other text of the body -> EMAIL_TEXT_LABEL
//   - an open conversation's subject -> EMAIL_TEXT_LABEL; a person's name (sender, recipients) -> PERSON_LABEL
//   - attachment file names are dropped ("Preview attachment report.pdf" -> "Preview attachment")
//   - Gmail's suggested replies, written from the email, lose their text ("Suggested reply, Good and
//     you?" -> "Suggested reply")
//   - the account button's name and address -> "Google Account"; any other email address -> "[email]"
//   - a click on no candidate, logged with the page's text under it -> PAGE_TEXT_LABEL (redactUnmatchedClick)
import { roleOf } from "./pageReader.js";

// Must stay longer than ROW_LABEL_MIN_CHARS (20) in pageActions.js / click_tables.py: a "Starred" next
// to a label that long is a row's star button, next to short ones it is the Starred folder
export const EMAIL_ROW_LABEL = "Email row (sender, subject, snippet)";
export const EMAIL_LINK_LABEL = "Link in email";
export const EMAIL_TEXT_LABEL = "Email text";
export const PERSON_LABEL = "Person";
export const PAGE_TEXT_LABEL = "Page text";

// Gmail's account button is labelled "Google Account: Jane Doe (jane@example.com)"; cleanLabel()
// (pageActions.js) and click_tables.py reduce that label to "Google Account" too
const ACCOUNT_BUTTON = 'a[href*="accounts.google.com/SignOutOptions"]';
const ACCOUNT_LABEL = /^\s*Google Account:/;
const EMAIL_ADDRESS = /[\p{L}\p{N}._%+-]+@[\p{L}\p{N}-]+(?:\.[\p{L}\p{N}-]+)*/gu;

const EMAIL_ROW = 'tr.zA, tr[role="row"]'; // the rows the candidate extractor takes
const ROW_CONTROL_ROLES = new Set(["button", "checkbox"]); // a row's star, Unsubscribe: fixed labels, kept
const MESSAGE_BODY = ".a3s, .ii.gt"; // what the sender wrote, in an open conversation
const BODY_CONTROLS = ".ajR"; // Gmail's own button inside the body ("Show trimmed content"), kept
const BODY_LINK = 'a[href], button, [role="link"], [role="button"]';
const SUBJECT = "h2.hP";
const PERSON = "[email], [data-hovercard-id]"; // Gmail marks a person's name with their address
// Attachment names are as personal as subjects; the scripts keep only what the click does anyway
const ATTACHMENT = /^\s*(Preview attachment|Download attachment|Add attachment to Drive)\b.*$/is;
// Gmail writes these from the email it answers, so they hint at what it said
const SUGGESTED_REPLY = /^\s*(Suggested reply)\b.*$/is;

/**
 * The text to log for an element: its label, or the text of a click on it. Only on Gmail: on other
 * websites (TabTab Go's Dynamic detection, the Mind2Web training data) labels stay as they are.
 * @param {string} text - the element's label, or the clicked text
 * @param {Element|null} element - the candidate, or the element the click landed in
 */
export function redact(text, element = null) {
  if (globalThis.location?.hostname !== "mail.google.com") return text;
  const inside = (selector) => Boolean(element?.closest?.(selector));

  if (ACCOUNT_LABEL.test(text) || inside(ACCOUNT_BUTTON)) return "Google Account";
  if (inside(EMAIL_ROW) && !ROW_CONTROL_ROLES.has(roleOf(element))) return EMAIL_ROW_LABEL;
  if (inside(MESSAGE_BODY) && !inside(BODY_CONTROLS)) {
    const link = element.closest(BODY_LINK);
    return link && link.closest(MESSAGE_BODY) ? EMAIL_LINK_LABEL : EMAIL_TEXT_LABEL;
  }
  if (inside(SUBJECT)) return EMAIL_TEXT_LABEL;
  if (inside(PERSON)) return PERSON_LABEL;
  return text
    .replace(ATTACHMENT, "$1")
    .replace(SUGGESTED_REPLY, "$1")
    .replace(EMAIL_ADDRESS, "[email]");
}

/**
 * The text logged for a click, once it is known whether it landed on a candidate. A click on none of
 * them whose text was read from the page (not a name: aria-label, tooltip, title) logs whatever was
 * under the cursor, e.g. a collapsed message of a conversation ("Fyi. Begin forwarded message: ..."),
 * so it becomes PAGE_TEXT_LABEL. The scripts get no action from such a click's text on Gmail anyway.
 * @param {string} text - the clicked text, already redact()ed
 * @param {boolean} fromPage - whether it is the element's text content
 * @param {number} clickedIndex - the click context's clickedCandidateIndex (-1: no candidate)
 */
export function redactUnmatchedClick(text, fromPage, clickedIndex) {
  if (globalThis.location?.hostname !== "mail.google.com") return text;
  return fromPage && clickedIndex < 0 ? PAGE_TEXT_LABEL : text;
}
