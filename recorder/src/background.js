// background.js (recorder) - Keeps the recording and saves it as JSON.
//
// The file has the layout of a TabTab Go "Free recording" session (sessionManager.js, exportToJSON):
// mode 'record', one 'free_recording' task with no targets, and every click in its interactions. So
// analysis/ and training/ read these files like the ones TabTab Go saves.
//
// Storage (chrome.storage.local):
//   recordingActive  true while recording (the content scripts read only this)
//   recording        {participantId, sessionId, startTs, lastClickTs, clickCount}
//   click:<n>        the n-th click (one key per click: a click's context lists every label on screen)
//   lastExport       {filename, json} of the last saved recording, to download it again
//   participantId    this browser's participant ID, made the first time the recorder is opened
//   sessionCounts    sessions recorded so far, per participant ID

const MODE = "record";
const DETECTION = "gmail-rules";
const TASK_ID = "free_recording";
const GMAIL_TABS = "https://mail.google.com/*";

// One storage change at a time: clicks can arrive faster than a get + set takes
let queue = Promise.resolve();
function serialized(fn) {
    const run = queue.then(fn);
    queue = run.catch(() => {});
    return run;
}

const clickKey = (n) => `click:${n}`;

async function getRecording() {
    const { recording } = await chrome.storage.local.get("recording");
    return recording ?? null;
}

async function showBadge(active) {
    await chrome.action.setBadgeText({ text: active ? "REC" : "" });
    if (active) await chrome.action.setBadgeBackgroundColor({ color: "#dc2626" });
}

// Tell the open Gmail tabs to start or stop logging
async function broadcast(active) {
    const tabs = await chrome.tabs.query({ url: GMAIL_TABS });
    await Promise.all(tabs.map((tab) =>
        chrome.tabs.sendMessage(tab.id, { action: "recordingChanged", recording: active }).catch(() => {})
    ));
}

// "P" and 6 random digits (P482913). Still matches .gitignore's P[0-9]*_S[0-9]*_*.json, which keeps
// recordings out of git, and can't be mistaken for the pilots' P1, P2
function newParticipantId() {
    const [n] = crypto.getRandomValues(new Uint32Array(1));
    return `P${100000 + (n % 900000)}`;
}

// This browser's participant ID: the same for every recording made here, unless the recorder is
// removed (which clears its storage). A recorder that had a typed participant number (before 1.0.3)
// keeps it, so that participant's ID doesn't change halfway
async function getParticipantId() {
    const { participantId, participantNumber } =
        await chrome.storage.local.get(["participantId", "participantNumber"]);
    if (participantId) return participantId;
    const id = participantNumber ? `P${Number(participantNumber)}` : newParticipantId();
    await chrome.storage.local.set({ participantId: id });
    return id;
}

async function startRecording() {
    if (await getRecording()) throw new Error("A recording is already running.");

    const participantId = await getParticipantId();
    const { sessionCounts = {} } = await chrome.storage.local.get("sessionCounts");
    const sessionNumber = (sessionCounts[participantId] ?? 0) + 1;
    const now = Date.now();

    const recording = {
        participantId,
        sessionId: `${participantId}_S${sessionNumber}`,
        startTs: now,
        lastClickTs: now,
        clickCount: 0
    };
    await chrome.storage.local.set({
        recording,
        recordingActive: true,
        sessionCounts: { ...sessionCounts, [participantId]: sessionNumber }
    });
    await showBadge(true);
    await broadcast(true);
    return recording;
}

// A click from a content script, stored the way sessionManager.analyzeClickSequence() stores a
// free-recording click
async function logClick(data) {
    const recording = await getRecording();
    if (!recording) return;

    const now = Date.now();
    const click = {
        timestamp: data.timestamp,
        tabsRequired: null,
        entersRequired: null,
        elementText: data.elementText,
        TabTabGoClick: false,
        manualClick: true,
        cursorTraveledDistancePx: data.cursorTraveledDistancePx || 0,
        timeSinceLastInteractionMs: now - recording.lastClickTs,
        jev: null,
        region: null,
        context: data.context ?? null,
        expectedTarget: null,
        isError: false,
        errorReason: null
    };

    await chrome.storage.local.set({
        [clickKey(recording.clickCount)]: click,
        recording: { ...recording, lastClickTs: now, clickCount: recording.clickCount + 1 }
    });
}

function buildExport(recording, clicks, endTs) {
    const duration = endTs - recording.startTs;
    return {
        participantId: recording.participantId,
        mode: MODE,
        detection: DETECTION,
        sessionId: recording.sessionId,
        sessionStartTs: recording.startTs,
        sessionEndTs: endTs,
        sessionDuration: duration,
        sessionDate: new Date(recording.startTs).toISOString().split("T")[0],
        totalInteractions: clicks.length,
        totalManualClicks: clicks.length,
        totalTabTabGoClicks: 0,
        totalTasks: 1,
        syncData: null,
        tasks: [{
            taskId: TASK_ID,
            targets: [],
            startTs: recording.startTs,
            endTs: endTs,
            taskDuration: duration,
            endState: "ended_wrong", // what TabTab Go records when the session is ended from the popup
            finalTargetReached: true, // no targets
            mistakesMade: false,
            totalTabsRequired: 0,
            totalEntersRequired: 0,
            interactions: clicks
        }],
        recorder: { name: "TabTab Go Recorder", version: chrome.runtime.getManifest().version }
    };
}

// Same name as TabTab Go's files (P7_S1_record_2026-12-08_14-03-22.json), which .gitignore keeps out of git
function exportFilename(recording) {
    const date = new Date();
    const dateStr = date.toISOString().split("T")[0];
    const timeStr = date.toTimeString().split(" ")[0].replace(/:/g, "-");
    return `${recording.sessionId}_${MODE}_${dateStr}_${timeStr}.json`;
}

async function download({ filename, json }) {
    const url = "data:application/json;base64," + btoa(unescape(encodeURIComponent(json)));
    await chrome.downloads.download({ url, filename, saveAs: false });
}

// The recording's clicks, in the order they were logged
async function readClicks(recording) {
    const stored = await chrome.storage.local.get(clickKeys(recording));
    return clickKeys(recording).map((key) => stored[key]).filter(Boolean);
}

const clickKeys = (recording) => Array.from({ length: recording.clickCount }, (_, n) => clickKey(n));

async function clearRecording(recording) {
    await chrome.storage.local.remove(["recording", ...clickKeys(recording)]);
    await chrome.storage.local.set({ recordingActive: false });
    await showBadge(false);
    await broadcast(false);
}

async function stopRecording() {
    const recording = await getRecording();
    if (!recording) throw new Error("Nothing is being recorded.");

    // The file is kept before the clicks are removed, so a failed download loses nothing
    const clicks = await readClicks(recording);
    const lastExport = {
        filename: exportFilename(recording),
        json: JSON.stringify(buildExport(recording, clicks, Date.now()), null, 2),
        clickCount: clicks.length
    };
    await chrome.storage.local.set({ lastExport });
    await clearRecording(recording);
    await download(lastExport);
    return { filename: lastExport.filename, clickCount: lastExport.clickCount };
}

async function discardRecording() {
    const recording = await getRecording();
    if (!recording) throw new Error("Nothing is being recorded.");
    await clearRecording(recording);
}

async function downloadAgain() {
    const { lastExport } = await chrome.storage.local.get("lastExport");
    if (!lastExport) throw new Error("There is no saved recording.");
    await download(lastExport);
    return { filename: lastExport.filename };
}

async function getStatus() {
    const { recording, lastExport } = await chrome.storage.local.get(["recording", "lastExport"]);
    return {
        recording: recording ?? null,
        lastExport: lastExport ? { filename: lastExport.filename, clickCount: lastExport.clickCount } : null,
        participantId: await getParticipantId()
    };
}

const HANDLERS = {
    start: () => startRecording(),
    stop: () => stopRecording(),
    discard: () => discardRecording(),
    downloadAgain: () => downloadAgain(),
    status: () => getStatus(),
    logClick: (request) => logClick(request.data)
};

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
    const handler = HANDLERS[request.action];
    if (!handler) return false;

    serialized(() => handler(request))
        .then((data) => sendResponse({ success: true, data }))
        .catch((error) => {
            console.error(`Recorder: ${request.action} failed:`, error);
            sendResponse({ success: false, error: error.message });
        });
    return true; // the response is sent asynchronously
});

// The badge doesn't survive a browser restart; a recording does (it is in storage)
async function restoreBadge() {
    await showBadge(Boolean(await getRecording()));
}
chrome.runtime.onStartup.addListener(restoreBadge);
chrome.runtime.onInstalled.addListener(restoreBadge);
