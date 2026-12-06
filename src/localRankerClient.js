// localRankerClient.js - Asks the locally trained ranking model (training/serve_ranker.py) to score actions
// Runs in the background service worker, like jevClient.js. Used by the "TabTabGo + local model" mode.

// training/serve_ranker.py listens here (only on this computer)
export const LOCAL_RANKER_URL = 'http://127.0.0.1:8765';

// The same limit as Jev: if the model doesn't answer in time, navigation falls back to page order
const LOCAL_RANKER_TIMEOUT_MS = 1200;

async function call(path, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), LOCAL_RANKER_TIMEOUT_MS);
    try {
        const response = await fetch(LOCAL_RANKER_URL + path, { ...options, signal: controller.signal });
        const json = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(`Local model error ${response.status}: ${json.error ?? 'unknown'}`);
        }
        return json;
    } catch (error) {
        if (error.name === 'AbortError') {
            throw new Error(`Local model timed out after ${LOCAL_RANKER_TIMEOUT_MS}ms`);
        }
        if (error instanceof TypeError) {
            throw new Error('Local model server not running (start training/serve_ranker.py)');
        }
        throw error;
    } finally {
        clearTimeout(timeout);
    }
}

/**
 * Score every action on the page. The server builds the model's text from these fields itself,
 * with the same code the model was trained and evaluated with.
 * @param {Object|null} page - pageState (site, folder, emailOpen, ...)
 * @param {{action: string, page: string}[]} history - the session's last actions, oldest first
 * @param {string[]} options - the page's distinct actions (action ids), page order
 * @returns {Promise<{model, scores, latencyMs, serverMs}>} one score per option, higher = more likely
 */
export async function rankLocal(page, history, options) {
    const startTs = performance.now();
    const json = await call('/rank', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ page, history, options })
    });
    if (!Array.isArray(json.scores) || json.scores.length !== options.length) {
        throw new Error('Local model response has no score for every option');
    }
    return {
        model: json.model,
        scores: json.scores,
        serverMs: json.latencyMs,
        latencyMs: Math.round(performance.now() - startTs)
    };
}

/**
 * Which model the server is running, or throws if it isn't (checked before a session starts)
 */
export async function localRankerHealth() {
    return (await call('/health')).model;
}
