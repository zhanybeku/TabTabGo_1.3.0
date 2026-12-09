// popup.js (recorder) - Start, stop and save a recording
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  let timer = null;

  async function send(action, extra = {}) {
    const response = await chrome.runtime.sendMessage({ action, ...extra });
    if (!response?.success) throw new Error(response?.error || "The recorder did not answer.");
    return response.data;
  }

  function showError(message) {
    $("error").textContent = message;
    $("error").hidden = !message;
  }

  function formatTime(ms) {
    const total = Math.floor(ms / 1000);
    const h = Math.floor(total / 3600);
    const m = String(Math.floor((total % 3600) / 60)).padStart(2, "0");
    const s = String(total % 60).padStart(2, "0");
    return h > 0 ? `${h}:${m}:${s}` : `${m}:${s}`;
  }

  async function refresh() {
    const status = await send("status");
    const recording = status.recording;

    $("setup").hidden = Boolean(recording);
    $("active").hidden = !recording;

    if (recording) {
      $("session-id").textContent = recording.sessionId;
      $("clicks").textContent = recording.clickCount;
      $("elapsed").textContent = formatTime(Date.now() - recording.startTs);
    } else {
      if (!$("participant").value) $("participant").value = status.participantNumber;
      const last = status.lastExport;
      $("saved").hidden = !last;
      $("download-again").hidden = !last;
      if (last) {
        $("saved").textContent =
          `Saved ${last.clickCount} clicks to your Downloads folder as ${last.filename}. ` +
          "Please send this file to the researcher.";
      }
    }
  }

  // The recorder only sees Gmail tabs opened (or reloaded) after it was installed
  async function checkTab() {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    let warning = "";
    if (!tab?.url?.startsWith("https://mail.google.com/")) {
      warning = "Open Gmail in this tab. Clicks on other websites are not recorded.";
    } else {
      try {
        await chrome.tabs.sendMessage(tab.id, { action: "ping" });
      } catch {
        warning = "Reload this Gmail tab first (the recorder can't see it yet).";
      }
    }
    $("tab-warning").textContent = warning;
    $("tab-warning").hidden = !warning;
  }

  async function run(action, extra) {
    showError("");
    try {
      const data = await send(action, extra);
      await refresh();
      return data;
    } catch (error) {
      showError(error.message);
      return null;
    }
  }

  $("start").addEventListener("click", () => run("start", { participantNumber: $("participant").value }));
  $("participant").addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("start").click();
  });
  $("stop").addEventListener("click", () => run("stop"));
  $("download-again").addEventListener("click", () => run("downloadAgain"));
  $("discard").addEventListener("click", () => {
    if (confirm("Delete this recording without saving it?")) run("discard");
  });

  refresh().catch((error) => showError(error.message));
  checkTab().catch(() => {});
  timer = setInterval(() => refresh().catch(() => {}), 1000);
  window.addEventListener("unload", () => clearInterval(timer));
})();
