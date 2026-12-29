const chat = document.querySelector('#chat');
const form = document.querySelector('#form');
const input = document.querySelector('#input');
const sendButton = document.querySelector('#send');
const resetButton = document.querySelector('#reset');
const fileInput = document.querySelector('#file');
const attachmentButton = document.querySelector('.attachment-button');
const comparisonToggle = document.querySelector('#cmp');
const comparisonResult = document.querySelector('#plain');
const engineStatus = document.querySelector('#engine-status');
const engineMode = document.querySelector('#engine-mode');
const traceStatus = document.querySelector('#trace-status');
const traceHint = document.querySelector('#trace-hint');
const traceSummary = document.querySelector('#trace-summary');
const traceVotes = document.querySelector('#trace-votes');
const traceAgreement = document.querySelector('#trace-agreement');
const tracePanel = document.querySelector('#decision-engine');
const traceToggle = document.querySelector('#trace-toggle');
const traceToggleLabel = document.querySelector('#trace-toggle-label');
const workspace = document.querySelector('#workspace-content');
const consultationLink = document.querySelector('.nav-link[href="#consultation"]');
const traceLink = document.querySelector('.nav-link[href="#decision-engine"]');
const notesLink = document.querySelector('.nav-link[href="#research-note"]');
const researchNotes = document.querySelector('#research-note');
const connectionButton = document.querySelector('#connection-button');
const connectionStatus = document.querySelector('#connection-status');
const connectionDialog = document.querySelector('#connection-dialog');
const connectionForm = document.querySelector('#connection-form');
const keyInput = document.querySelector('#api-key');
const rememberKey = document.querySelector('#remember-key');
const rememberKeyOption = document.querySelector('#remember-key-option');
const modelInput = document.querySelector('#model-name');
const connectSubmit = document.querySelector('#connect-submit');
const connectionError = document.querySelector('#connection-error');

const initialChat = chat.innerHTML;
const steps = [...document.querySelectorAll('.engine-step')];
const initialDescriptions = steps.map(step => step.querySelector('.step-description').textContent);
const levelNames = { home: 'Home care', doctor: 'See a doctor', emergency: 'Emergency care' };
let session = null;
let sessionPromise = null;
let activeRequest = null;
let queuedAction = null;
let lastBaseline = null;
let lastBaselineError = null;
let hasInitialAnswer = false;
let generation = 0;
let resetting = false;

function initializeIcons() {
    if (window.lucide) {
        window.lucide.createIcons();
    }
}

function selectNavigation(link) {
    for (const item of [consultationLink, traceLink]) {
        const selected = item === link;
        item.classList.toggle('active', selected);
        if (selected) {
            item.setAttribute('aria-current', 'location');
        } else {
            item.removeAttribute('aria-current');
        }
    }
}

function setTraceVisibility(visible) {
    tracePanel.hidden = !visible;
    workspace.classList.toggle('trace-hidden', !visible);
    traceToggle.setAttribute('aria-expanded', String(visible));
    traceToggleLabel.textContent = visible ? 'Hide trace' : 'Show trace';
    if (!visible) {
        selectNavigation(consultationLink);
        workspace.scrollTop = 0;
    }
}

traceToggle.addEventListener('click', function() {
    const showTrace = tracePanel.hidden;
    setTraceVisibility(showTrace);
    if (showTrace && window.matchMedia('(max-width: 1000px)').matches) {
        tracePanel.scrollIntoView({ block: 'start' });
    }
});

consultationLink.addEventListener('click', function(event) {
    event.preventDefault();
    selectNavigation(consultationLink);
    workspace.scrollTop = 0;
    input.focus({ preventScroll: true });
});

traceLink.addEventListener('click', function(event) {
    event.preventDefault();
    setTraceVisibility(true);
    selectNavigation(traceLink);
    tracePanel.scrollIntoView({ block: 'nearest' });
    tracePanel.focus({ preventScroll: true });
});

notesLink.addEventListener('click', function(event) {
    event.preventDefault();
    researchNotes.showModal();
});

researchNotes.addEventListener('close', function() {
    notesLink.focus({ preventScroll: true });
});

async function apiRequest(path, data, signal) {
    const response = await fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
        signal
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
        const error = new Error(result.error || 'The local SureCare backend is unavailable.');
        error.code = result.code;
        throw error;
    }
    return result;
}

function setConnectionStatus() {
    connectionButton.disabled = Boolean(session?.hosted);
    connectionButton.title = session?.hosted ? 'The demo server manages the engine connection' : 'Open local engine connection settings';
    if (!session) {
        connectionButton.dataset.state = 'offline';
        connectionStatus.textContent = 'Backend offline';
        engineMode.textContent = 'Local backend unavailable';
        return;
    }
    if (!session.configured) {
        connectionButton.dataset.state = 'pending';
        connectionStatus.textContent = 'Connect engine';
        engineMode.textContent = 'Gemini key required';
    } else {
        connectionButton.dataset.state = 'ready';
        connectionStatus.textContent = session.verified ? 'Live engine' : 'Engine ready';
        engineMode.textContent = session.model + (session.hosted ? ' · Hosted demo' : ' · Local API');
    }
}

function storedSession() {
    try { return sessionStorage.getItem('surecare-local-session'); }
    catch { return null; }
}

function rememberSession(id) {
    try { sessionStorage.setItem('surecare-local-session', id); }
    catch { /* Session storage is optional. */ }
}

async function initializeSession() {
    try {
        session = await apiRequest('/api/session', { previous_session_id: storedSession() });
        rememberSession(session.session_id);
        modelInput.value = session.model;
    } catch {
        session = null;
    }
    setConnectionStatus();
    return session;
}

async function ensureSession() {
    if (session) return session;
    if (!sessionPromise) sessionPromise = initializeSession();
    const result = await sessionPromise;
    sessionPromise = null;
    return result;
}

async function openConnection() {
    await ensureSession();
    keyInput.value = '';
    keyInput.placeholder = session?.configured ? 'Leave blank to use the current key' : 'Enter your Gemini key';
    rememberKey.checked = false;
    rememberKeyOption.hidden = !session?.can_save_key;
    if (session) modelInput.value = session.model;
    connectionError.hidden = Boolean(session);
    connectionError.textContent = session ? '' : 'The local backend is unavailable. Start the SureCare local server first.';
    if (!connectionDialog.open) connectionDialog.showModal();
}

connectionButton.addEventListener('click', openConnection);
document.querySelector('#close-connection').addEventListener('click', () => connectionDialog.close());
connectionDialog.addEventListener('close', function() {
    keyInput.value = '';
    queuedAction = null;
    connectionButton.focus({ preventScroll: true });
});

connectionForm.addEventListener('submit', async function(event) {
    event.preventDefault();
    connectSubmit.disabled = true;
    connectSubmit.textContent = 'Checking connection…';
    connectionError.hidden = true;
    try {
        if (!await ensureSession()) throw new Error('The local backend is unavailable.');
        const previousGeneration = ++generation;
        activeRequest?.abort();
        activeRequest = null;
        setBusy(false);
        const result = await apiRequest('/api/connect', {
            session_id: session.session_id,
            api_key: keyInput.value,
            remember_key: !rememberKeyOption.hidden && rememberKey.checked,
            model: modelInput.value
        });
        if (generation !== previousGeneration) return;
        session = result;
        rememberSession(session.session_id);
        setConnectionStatus();
        const next = queuedAction;
        queuedAction = null;
        resetInterface();
        connectionDialog.close();
        if (next) await next();
    } catch (error) {
        connectionError.textContent = error.message;
        connectionError.hidden = false;
    } finally {
        connectSubmit.disabled = false;
        connectSubmit.textContent = 'Connect engine';
    }
});

async function requireConnection(action) {
    const current = await ensureSession();
    if (current?.configured) return true;
    queuedAction = action;
    await openConnection();
    return false;
}

function setTraceState(index, state, detail) {
    const step = steps[index];
    if (!step) return;
    step.classList.remove('pending', 'active', 'complete', 'skipped', 'error');
    step.classList.add(state);
    step.querySelector('.step-state').textContent = {
        pending: 'Pending', active: 'In progress', complete: 'Completed', skipped: 'Skipped', error: 'Failed'
    }[state];
    step.querySelector('.step-description').textContent = detail || initialDescriptions[index];
    if (state === 'active') step.setAttribute('aria-current', 'step');
    else step.removeAttribute('aria-current');
}

function setEngineStatus(text, state) {
    engineStatus.textContent = text;
    traceStatus.dataset.state = state;
}

function createLevelBadge(level) {
    if (!levelNames[level]) return null;
    const badge = document.createElement('span');
    badge.className = 'level-badge level-' + level;
    badge.textContent = levelNames[level];
    return badge;
}

function updateComparison() {
    comparisonResult.replaceChildren();
    comparisonResult.hidden = !comparisonToggle.checked;
    if (!comparisonToggle.checked) return;
    if (lastBaseline) {
        const badge = createLevelBadge(lastBaseline.level);
        if (badge) comparisonResult.appendChild(badge);
        const reply = document.createElement('p');
        reply.textContent = lastBaseline.reply;
        comparisonResult.appendChild(reply);
    } else {
        comparisonResult.textContent = lastBaselineError || 'The plain-chatbot comparison runs on the next follow-up when enabled.';
    }
}

function resetTrace() {
    steps.forEach((_, index) => setTraceState(index, 'pending'));
    traceSummary.hidden = true;
    traceVotes.replaceChildren();
    traceAgreement.textContent = '';
    traceHint.hidden = true;
    setEngineStatus('Awaiting scenario', 'pending');
}

function renderTrace(result) {
    if (result.kind === 'initial') {
        resetTrace();
        setEngineStatus('Initial assessment complete', 'complete');
        traceHint.textContent = 'Send a follow-up to activate the decision engine.';
        traceHint.hidden = false;
        return;
    }
    const trace = result.trace;
    setEngineStatus('Decision trace complete', 'complete');
    traceHint.hidden = true;
    traceVotes.replaceChildren();
    for (const vote of trace.votes || []) {
        const badge = createLevelBadge(vote);
        if (badge) traceVotes.appendChild(badge);
    }
    traceSummary.hidden = !trace.votes?.length;
    traceAgreement.textContent = typeof trace.agreement === 'number'
        ? `${Math.round(trace.agreement * 100)}% agreement among ${trace.votes.length} valid re-checks`
        : '';
}

function removeWelcome() {
    document.querySelector('#welcome')?.remove();
    chat.classList.add('has-messages');
}

function addMessage(role, text, level) {
    const message = document.createElement('div');
    message.className = 'message ' + role;
    const label = document.createElement('span');
    label.className = 'message-role';
    label.textContent = role === 'user' ? 'You' : role === 'assistant' ? 'SureCare · Research response' : 'Local workspace';
    const content = document.createElement('p');
    content.textContent = text;
    message.append(label, content);
    const badge = createLevelBadge(level);
    if (badge) message.appendChild(badge);
    chat.appendChild(message);
    chat.scrollTop = chat.scrollHeight;
    return message;
}

function addFollowupOptions(suggestions = []) {
    document.querySelector('.followup-actions')?.remove();
    if (!suggestions.length) return;
    const row = document.createElement('div');
    row.className = 'followup-actions';
    row.setAttribute('aria-label', 'Try a fictional follow-up');
    for (const suggestion of suggestions) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'followup-action';
        button.textContent = suggestion.label;
        button.dataset.followup = suggestion.text;
        button.title = suggestion.text;
        row.appendChild(button);
    }
    chat.appendChild(row);
    chat.scrollTop = chat.scrollHeight;
}

function setBusy(busy) {
    sendButton.disabled = busy;
    fileInput.disabled = busy || hasInitialAnswer;
    attachmentButton.classList.toggle('unavailable', fileInput.disabled);
    attachmentButton.title = hasInitialAnswer ? 'Start a new chat to attach a fictional report' : 'Read a fictional lab report using Gemini';
    chat.querySelectorAll('.followup-action, .sample-card').forEach(button => { button.disabled = busy; });
}

function resizeInput() {
    input.style.height = 'auto';
    const maxHeight = parseFloat(getComputedStyle(input).maxHeight);
    input.style.height = Math.min(input.scrollHeight, maxHeight) + 'px';
}

function resetInterface() {
    chat.innerHTML = initialChat;
    chat.classList.remove('has-messages');
    chat.scrollTop = 0;
    input.value = '';
    resizeInput();
    hasInitialAnswer = false;
    lastBaseline = null;
    lastBaselineError = null;
    resetTrace();
    updateComparison();
    initializeIcons();
    setBusy(false);
    selectNavigation(consultationLink);
    workspace.scrollTop = 0;
}

function applyEvent(event) {
    if (event.type === 'status') {
        setEngineStatus(event.text, 'active');
    } else if (event.type === 'step') {
        setTraceState(event.index, event.state, event.detail);
    } else if (event.type === 'result') {
        session.verified = true;
        setConnectionStatus();
        hasInitialAnswer = true;
        addMessage('assistant', event.reply, event.level);
        renderTrace(event);
        lastBaseline = event.baseline;
        lastBaselineError = event.baseline_error;
        updateComparison();
        addFollowupOptions(event.suggestions);
    } else if (event.type === 'error') {
        throw new Error(event.message);
    }
}

function waitForProgress(signal) {
    return new Promise((resolve, reject) => {
        if (signal.aborted) {
            reject(new DOMException('Request cancelled', 'AbortError'));
            return;
        }
        const timer = window.setTimeout(() => {
            signal.removeEventListener('abort', cancel);
            resolve();
        }, 350);
        function cancel() {
            window.clearTimeout(timer);
            signal.removeEventListener('abort', cancel);
            reject(new DOMException('Request cancelled', 'AbortError'));
        }
        signal.addEventListener('abort', cancel, { once: true });
    });
}

async function readChatJob(payload, controller, currentGeneration) {
    const { job_id: jobId } = await apiRequest('/api/chat', payload, controller.signal);
    let cursor = 0;
    let finished = false;
    while (generation === currentGeneration) {
        const batch = await apiRequest('/api/chat-status', {
            session_id: payload.session_id,
            job_id: jobId,
            cursor
        }, controller.signal);
        if (generation !== currentGeneration) return;
        for (const event of batch.events) {
            applyEvent(event);
            if (event.type === 'result') finished = true;
        }
        cursor = batch.cursor;
        if (batch.done) {
            if (!finished) throw new Error('The engine request ended before a response was returned.');
            return;
        }
        await waitForProgress(controller.signal);
    }
}

async function reportRequestError(error, retryAction = null) {
    if (error.code === 'session_expired') {
        session = null;
        activeRequest = null;
        resetInterface();
        const replacement = await ensureSession();
        if (replacement?.configured) {
            if (retryAction) await retryAction();
            else setEngineStatus('Previous chat expired. Start a new scenario.', 'pending');
            return;
        }
        queuedAction = retryAction;
        await openConnection();
        connectionError.textContent = retryAction
            ? 'The local server restarted. Reconnect to retry your request.'
            : 'The previous chat has expired. Reconnect and start a new scenario.';
        connectionError.hidden = false;
        return;
    }
    setEngineStatus('Engine request failed', 'error');
    steps.forEach((step, index) => {
        if (step.classList.contains('active')) setTraceState(index, 'error', 'This step did not finish.');
    });
    const safeMessage = error instanceof TypeError ? 'The local connection was interrupted. Please try again.' : error.message;
    const notice = addMessage('notice', safeMessage || 'The local engine could not complete the request.');
    notice.classList.add('error');
}

async function sendMessage(text, sampleId = null) {
    if (!text.trim() || activeRequest || resetting) return false;
    if (!await requireConnection(() => sendMessage(text, sampleId))) return false;
    if (activeRequest || resetting) return false;
    removeWelcome();
    document.querySelector('.followup-actions')?.remove();
    addMessage('user', text.trim());
    resetTrace();
    setEngineStatus(hasInitialAnswer ? 'Reviewing follow-up…' : 'Checking guidelines…', 'active');
    lastBaseline = null;
    lastBaselineError = null;
    updateComparison();
    const currentGeneration = generation;
    const isInitialRequest = !hasInitialAnswer;
    const controller = new AbortController();
    activeRequest = controller;
    setBusy(true);
    input.value = '';
    resizeInput();
    try {
        await readChatJob({ session_id: session.session_id, message: text.trim(), sample_id: sampleId, compare: comparisonToggle.checked }, controller, currentGeneration);
    } catch (error) {
        if (generation === currentGeneration && error.name !== 'AbortError') {
            await reportRequestError(error, isInitialRequest ? () => sendMessage(text, sampleId) : null);
        }
    } finally {
        if (generation === currentGeneration) {
            activeRequest = null;
            setBusy(false);
        }
    }
    return true;
}

form.addEventListener('submit', async function(event) {
    event.preventDefault();
    const sent = await sendMessage(input.value);
    if (sent && !connectionDialog.open) input.focus({ preventScroll: true });
});

chat.addEventListener('click', async function(event) {
    const followup = event.target.closest('.followup-action');
    if (followup) {
        await sendMessage(followup.dataset.followup);
        return;
    }
    const card = event.target.closest('.sample-card');
    if (!card || activeRequest || resetting) return;
    const current = await ensureSession();
    const sample = current?.samples?.[card.dataset.case];
    if (sample) await sendMessage(sample.text, card.dataset.case);
    else await openConnection();
});

resetButton.addEventListener('click', async function() {
    const currentGeneration = ++generation;
    activeRequest?.abort();
    activeRequest = null;
    resetting = true;
    resetInterface();
    setBusy(true);
    try {
        if (session) {
            const result = await apiRequest('/api/reset', { session_id: session.session_id });
            if (generation === currentGeneration) session = result;
        }
    } catch {
        session = null;
        await ensureSession();
    } finally {
        if (generation === currentGeneration) {
            resetting = false;
            setBusy(false);
            input.focus({ preventScroll: true });
        }
    }
});

function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(',')[1]);
        reader.onerror = () => reject(new Error('The selected image could not be read.'));
        reader.readAsDataURL(file);
    });
}

async function uploadReport(file) {
    if (activeRequest || resetting || hasInitialAnswer) return;
    if (file.size > 5 * 1024 * 1024 || !['image/png', 'image/jpeg'].includes(file.type)) {
        removeWelcome();
        addMessage('notice', 'Select a fictional PNG or JPEG report smaller than 5 MB.').classList.add('error');
        return;
    }
    if (!await requireConnection(() => uploadReport(file))) return;
    if (activeRequest || resetting || hasInitialAnswer) return;
    removeWelcome();
    addMessage('user', 'Selected fictional report: ' + file.name);
    setEngineStatus('Reading fictional report…', 'active');
    const currentGeneration = generation;
    const controller = new AbortController();
    activeRequest = controller;
    setBusy(true);
    try {
        const image = await readFileAsBase64(file);
        const result = await apiRequest('/api/report', { session_id: session.session_id, image }, controller.signal);
        if (generation !== currentGeneration) return;
        session.verified = result.verified;
        setConnectionStatus();
        addMessage('assistant', 'Values found in the fictional report:\n\n' + result.report);
        addMessage('notice', 'Describe the fictional situation next to include these values in the initial assessment.');
        setEngineStatus('Report values recorded', 'complete');
    } catch (error) {
        if (generation === currentGeneration && error.name !== 'AbortError') await reportRequestError(error, () => uploadReport(file));
    } finally {
        if (generation === currentGeneration) {
            activeRequest = null;
            setBusy(false);
        }
    }
}

fileInput.addEventListener('change', async function() {
    const file = fileInput.files[0];
    fileInput.value = '';
    if (file) await uploadReport(file);
});
comparisonToggle.addEventListener('change', updateComparison);
input.addEventListener('input', resizeInput);
input.addEventListener('keydown', function(event) {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        form.requestSubmit();
    }
});

initializeIcons();
resetTrace();
resizeInput();
sessionPromise = initializeSession().finally(() => { sessionPromise = null; });
