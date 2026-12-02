/* Repo-Ranger Pro Frontend Controller (PostgreSQL-backed State & SSE Streaming) */

let sessions = [];
let activeSessionId = localStorage.getItem("rr_active_session_id") || null;
let currentArtifacts = [];
let isPipelineRunning = false;
let isChatSending = false;
let hasRepository = false;

function escapeHtml(raw) {
    if (raw === null || raw === undefined) return "";
    return String(raw)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

window.addEventListener("DOMContentLoaded", async () => {
    const repoInput = document.getElementById("repoPath");
    if (repoInput) {
        repoInput.addEventListener("input", syncActionButtonsState);
    }
    syncActionButtonsState();
    await refreshHealth();
    await refreshSessions();
    if (activeSessionId && sessions.some((s) => s.id === activeSessionId)) {
        await loadSession(activeSessionId);
    } else if (sessions.length > 0) {
        await loadSession(sessions[0].id);
    } else {
        await createNewSession();
    }
});

async function refreshHealth() {
    const el = document.getElementById("dbHealthIndicator");
    const sub = document.getElementById("modelSubtitle");
    try {
        const res = await fetch("/api/health");
        const data = await res.json();
        const ok = data.database === "connected";
        el.innerHTML = ok
            ? `<span class="w-2 h-2 rounded-full bg-emerald-400"></span><span class="text-emerald-300">PostgreSQL Connected</span>`
            : `<span class="w-2 h-2 rounded-full bg-amber-400"></span><span class="text-amber-300" title="${escapeHtml(data.database)}">DB Offline</span>`;
        if (sub && data.llm_model) {
            sub.innerText = `${data.llm_provider} · ${data.llm_model}`;
            sub.title = `${data.llm_provider} · ${data.llm_model}`;
        }
    } catch (err) {
        el.innerHTML = `<span class="w-2 h-2 rounded-full bg-rose-500"></span><span class="text-rose-400">API Unreachable</span>`;
    }
}

async function refreshSessions() {
    try {
        const res = await fetch("/api/sessions");
        sessions = await res.json();
        renderSidebar();
    } catch (err) {
        console.error("Failed to fetch sessions:", err);
    }
}

function renderSidebar() {
    const list = document.getElementById("sessionList");
    list.innerHTML = "";
    sessions.forEach((sess) => {
        const isActive = sess.id === activeSessionId;
        const row = document.createElement("div");
        row.className = `group flex items-center justify-between gap-2 px-3 py-2.5 rounded-lg cursor-pointer text-xs font-medium transition ${
            isActive
                ? "bg-slate-800/90 text-white border-l-2 border-blue-500"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
        }`;
        row.onclick = () => loadSession(sess.id);

        const dotColor =
            sess.status === "completed"
                ? "bg-emerald-400"
                : sess.status === "failed"
                ? "bg-rose-400"
                : sess.status === "idle"
                ? "bg-slate-500"
                : "bg-blue-400";

        row.innerHTML = `
            <div class="flex items-center gap-2 min-w-0">
                <span class="w-2 h-2 rounded-full flex-shrink-0 ${dotColor}"></span>
                <span class="truncate">${escapeHtml(sess.title)}</span>
            </div>
            <button class="opacity-0 group-hover:opacity-100 text-slate-500 hover:text-rose-400 px-1 transition"
                title="Delete session" onclick="event.stopPropagation(); deleteSession('${escapeHtml(sess.id)}')">
                <i class="fa-solid fa-xmark"></i>
            </button>
        `;
        list.appendChild(row);
    });
}

async function createNewSession() {
    if (isPipelineRunning) return;
    const res = await fetch("/api/sessions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: `Audit Session ${sessions.length + 1}` }),
    });
    const created = await res.json();
    await refreshSessions();
    await loadSession(created.id);
}

async function deleteSession(sessionId) {
    if (isPipelineRunning) return;
    await fetch(`/api/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE" });
    await refreshSessions();
    if (activeSessionId === sessionId) {
        if (sessions.length > 0) {
            await loadSession(sessions[0].id);
        } else {
            await createNewSession();
        }
    }
}

async function clearAllSessions() {
    if (isPipelineRunning) return;
    if (!confirm("Delete all persisted audit sessions from PostgreSQL?")) return;
    await fetch("/api/sessions", { method: "DELETE" });
    localStorage.removeItem("rr_active_session_id");
    sessions = [];
    await createNewSession();
}

async function loadSession(sessionId) {
    if (isPipelineRunning) return;
    activeSessionId = sessionId;
    localStorage.setItem("rr_active_session_id", sessionId);
    renderSidebar();
    resetStepper();

    const res = await fetch(`/api/history/${encodeURIComponent(sessionId)}`);
    if (!res.ok) return;
    const data = await res.json();
    hydrateUI(data);
}

function hydrateUI(data) {
    const sess = data.session;
    document.getElementById("headerTitle").innerText = sess.title;
    setStatusBadge(sess.status);
    document.getElementById("repoPath").value = sess.source_url || "";

    // Sync pipeline stepper from status
    if (sess.status === "ingested") {
        setStage("ingestor", "done");
    } else if (sess.status === "analyzed") {
        setStage("ingestor", "done");
        setStage("analyst", "done");
    } else if (sess.status === "completed") {
        ["ingestor", "analyst", "developer", "reviewer"].forEach((s) => setStage(s, "done"));
    }

    // Repository Metrics & Leaderboard
    const repo = data.repository;
    hasRepository = Boolean(repo);
    if (repo) {
        document.getElementById("kpiFiles").innerText = repo.file_count;
        document.getElementById("kpiLines").innerText = repo.total_lines.toLocaleString();
        document.getElementById("kpiDebt").innerText = `${repo.avg_debt_score}/100`;
        document.getElementById("repoMetaText").innerText =
            `${repo.branch_name || "main"} @ ${repo.commit_hash || "local"}`;
        renderFileTable(repo.files || []);
    } else {
        document.getElementById("kpiFiles").innerText = "--";
        document.getElementById("kpiLines").innerText = "--";
        document.getElementById("kpiDebt").innerText = "--";
        document.getElementById("repoMetaText").innerText = "";
        document.getElementById("fileMetricsBody").innerHTML =
            `<tr><td colspan="7" class="py-6 text-center text-slate-500">Ingest a repository to inspect AST metrics.</td></tr>`;
    }
    syncActionButtonsState();

    // Analysis Report
    const analysis = data.analysis;
    if (analysis) {
        document.getElementById("kpiHealth").innerText = `${analysis.health_score}/100`;
        document.getElementById("analystOutput").innerHTML = marked.parse(analysis.summary_markdown || "");
        renderIssues(analysis.issues_json || []);
    } else {
        document.getElementById("kpiHealth").innerText = "--";
        document.getElementById("analystOutput").innerText = "Waiting for repository analysis...";
        document.getElementById("issuesContainer").innerHTML = "";
    }

    // Artifacts & Diffs
    currentArtifacts = data.artifacts || [];
    renderArtifactDropdown();

    // Agent Traces
    renderTraces(data.traces || []);

    // Chat Messages
    const chatBox = document.getElementById("chatHistory");
    chatBox.innerHTML = "";
    if (data.history && data.history.length > 0) {
        data.history.forEach((msg) => {
            if (msg.role === "user") addUserMessage(msg.content);
            else addBotMessage(msg.content, msg.retrieved_chunks_json);
        });
    } else {
        addBotMessage("Ready! Enter a GitHub URL or local path on the left and click **Run Pipeline**.");
    }
}

function renderFileTable(files) {
    const body = document.getElementById("fileMetricsBody");
    if (!files.length) {
        body.innerHTML = `<tr><td colspan="7" class="py-4 text-center text-slate-500">No files indexed.</td></tr>`;
        return;
    }
    body.innerHTML = files
        .map((f) => {
            const debtColor =
                f.debt_score >= 60
                    ? "text-rose-400 font-semibold"
                    : f.debt_score >= 35
                    ? "text-amber-400"
                    : "text-emerald-400";
            return `
            <tr class="hover:bg-slate-800/40">
                <td class="py-2 px-3 font-mono text-[11px] truncate max-w-[190px]" title="${escapeHtml(f.relative_path)}">${escapeHtml(f.relative_path)}</td>
                <td class="py-2 px-2 text-slate-400">${escapeHtml(f.language)}</td>
                <td class="py-2 px-2 text-right font-mono">${f.line_count}</td>
                <td class="py-2 px-2 text-right font-mono">${f.complexity_score}</td>
                <td class="py-2 px-2 text-right font-mono">${f.docstring_coverage}%</td>
                <td class="py-2 px-2 text-right font-mono ${debtColor}">${f.debt_score}</td>
                <td class="py-2 px-3 text-right">
                    <button onclick="runRefactorTarget('${escapeHtml(f.relative_path)}')"
                        class="refactor-row-btn text-[11px] bg-blue-600/20 hover:bg-blue-600 text-blue-300 hover:text-white border border-blue-500/40 px-2 py-0.5 rounded transition disabled:opacity-40 disabled:cursor-not-allowed">
                        Refactor
                    </button>
                </td>
            </tr>`;
        })
        .join("");
}

function renderIssues(issues) {
    const container = document.getElementById("issuesContainer");
    if (!issues.length) {
        container.innerHTML = "";
        return;
    }
    container.innerHTML = issues
        .map((iss) => {
            const sev = (iss.severity || "medium").toLowerCase();
            const badgeCls =
                sev === "critical" || sev === "high"
                    ? "bg-rose-950 text-rose-300 border-rose-700/50"
                    : sev === "medium"
                    ? "bg-amber-950 text-amber-300 border-amber-700/50"
                    : "bg-slate-800 text-slate-300 border-slate-700";
            return `
            <div class="p-3 rounded-lg bg-slate-950/70 border border-slate-800 text-xs space-y-1">
                <div class="flex items-center justify-between gap-2">
                    <span class="font-semibold text-slate-200">${escapeHtml(iss.title)}</span>
                    <span class="px-2 py-0.5 text-[10px] uppercase rounded border ${badgeCls}">${escapeHtml(sev)}</span>
                </div>
                <div class="text-[11px] font-mono text-slate-500">${escapeHtml(iss.file_path)}:${iss.line_number || 1} · ${escapeHtml(iss.category)}</div>
                <p class="text-slate-400">${escapeHtml(iss.description)}</p>
                <p class="text-emerald-400/90"><i class="fa-solid fa-wrench mr-1"></i>${escapeHtml(iss.recommendation)}</p>
            </div>`;
        })
        .join("");
}

function renderArtifactDropdown() {
    const sel = document.getElementById("artifactVersionSelect");
    const dlBtn = document.getElementById("downloadBtn");
    if (!currentArtifacts.length) {
        sel.innerHTML = `<option value="">No artifacts yet</option>`;
        document.getElementById("diffViewer").innerText = "No diff generated yet.";
        document.getElementById("diffStatsBadge").innerText = "";
        document.getElementById("artifactNotes").innerText = "Run pipeline to generate refactored code & unified diff.";
        document.getElementById("reviewBadge").innerText = "Pending";
        dlBtn.classList.add("hidden");
        return;
    }

    sel.innerHTML = currentArtifacts
        .map(
            (art, idx) =>
                `<option value="${idx}">v${art.version} · ${escapeHtml(art.output_filename)} (${escapeHtml(art.target_file_path)})</option>`
        )
        .join("");
    sel.value = "0";
    renderSelectedArtifact();
}

function renderSelectedArtifact() {
    const idx = parseInt(document.getElementById("artifactVersionSelect").value, 10);
    const art = currentArtifacts[idx];
    if (!art) return;

    const badge = document.getElementById("reviewBadge");
    if (art.verification_passed) {
        badge.className = "text-[11px] px-2 py-0.5 rounded bg-emerald-950 text-emerald-300 border border-emerald-700/50";
        badge.innerText = `Verified (${art.review_score ?? "--"}/100)`;
    } else {
        badge.className = "text-[11px] px-2 py-0.5 rounded bg-rose-950 text-rose-300 border border-rose-700/50";
        badge.innerText = `Review Flagged (${art.review_score ?? "--"}/100)`;
    }

    document.getElementById("artifactNotes").innerText = art.verification_notes || "";
    document.getElementById("diffStatsBadge").innerHTML =
        `<span class="text-emerald-400">+${art.lines_added}</span> / <span class="text-rose-400">-${art.lines_removed}</span>`;
    document.getElementById("diffFilenameHeader").innerText = `${art.target_file_path} → ${art.output_filename}`;

    const dlBtn = document.getElementById("downloadBtn");
    dlBtn.href = `/api/artifacts/${encodeURIComponent(art.id)}/download`;
    dlBtn.classList.remove("hidden");

    renderColoredDiff(art.unified_diff || "No changes vs original file.");
}

function renderColoredDiff(diffText) {
    const viewer = document.getElementById("diffViewer");
    const lines = diffText.split("\n");
    viewer.innerHTML = lines
        .map((line) => {
            const escaped = escapeHtml(line);
            if (line.startsWith("+") && !line.startsWith("+++")) {
                return `<span class="diff-line diff-add">${escaped}</span>`;
            }
            if (line.startsWith("-") && !line.startsWith("---")) {
                return `<span class="diff-line diff-del">${escaped}</span>`;
            }
            if (line.startsWith("@@")) {
                return `<span class="diff-line diff-hunk">${escaped}</span>`;
            }
            return `<span class="diff-line">${escaped}</span>`;
        })
        .join("");
}

function renderTraces(traces) {
    const body = document.getElementById("tracesBody");
    if (!traces.length) {
        body.innerHTML = `<tr><td colspan="7" class="py-6 text-center text-slate-500">No agent traces recorded yet.</td></tr>`;
        return;
    }
    body.innerHTML = traces
        .map(
            (t) => `
        <tr class="hover:bg-slate-800/40">
            <td class="py-2 px-3 font-semibold text-blue-300">${escapeHtml(t.agent_name)}</td>
            <td class="py-2 px-2 font-mono text-[11px]">${escapeHtml(t.step_name)}</td>
            <td class="py-2 px-2"><span class="px-1.5 py-0.5 rounded bg-slate-800 text-[10px]">${escapeHtml(t.status)}</span></td>
            <td class="py-2 px-2 text-slate-400">${escapeHtml(t.model_name || "-")}</td>
            <td class="py-2 px-2 text-right font-mono">${t.tokens_used}</td>
            <td class="py-2 px-2 text-right font-mono">${t.latency_ms}ms</td>
            <td class="py-2 px-3 text-slate-400 truncate max-w-[220px]" title="${escapeHtml(t.output_summary)}">${escapeHtml(t.output_summary)}</td>
        </tr>`
        )
        .join("");
}

function switchTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
        p.classList.toggle("hidden", p.id !== `tab-${tabName}`);
    });
}

function setStatusBadge(status) {
    const badge = document.getElementById("statusBadge");
    badge.innerText = status;
    badge.className = "text-[11px] font-medium px-2.5 py-0.5 rounded-full uppercase tracking-wide ";
    if (status === "completed") badge.className += "bg-emerald-950 text-emerald-300 border border-emerald-700/50";
    else if (status === "failed") badge.className += "bg-rose-950 text-rose-300 border border-rose-700/50";
    else if (status === "idle") badge.className += "bg-slate-800 text-slate-400";
    else badge.className += "bg-blue-950 text-blue-300 border border-blue-700/50";
}

function resetStepper() {
    document.querySelectorAll(".step-pill").forEach((el) => {
        el.classList.remove("running", "done", "error");
    });
}

function setStage(stage, state) {
    const pill = document.querySelector(`.step-pill[data-stage="${stage}"]`);
    if (!pill) return;
    pill.classList.remove("running", "done", "error");
    if (state) pill.classList.add(state);
}

function syncActionButtonsState() {
    const repoInput = document.getElementById("repoPath");
    const runBtn = document.getElementById("runPipelineBtn");
    const ingestBtn = document.getElementById("ingestOnlyBtn");
    const reRunBtn = document.getElementById("reRunAnalystBtn");
    const newSessBtn = document.getElementById("newSessionBtn");
    const clearBtn = document.getElementById("clearAllBtn");
    const chatInput = document.getElementById("chatInput");
    const sendBtn = document.getElementById("sendChatBtn");
    const sessionList = document.getElementById("sessionList");

    const hasSourceText = Boolean(repoInput && repoInput.value.trim());

    if (repoInput) repoInput.disabled = isPipelineRunning;
    if (runBtn) {
        runBtn.disabled = isPipelineRunning || !hasSourceText;
        runBtn.innerHTML = isPipelineRunning
            ? `<i class="fa-solid fa-spinner fa-spin"></i> Running...`
            : `<i class="fa-solid fa-play"></i> Run Pipeline`;
    }
    if (ingestBtn) {
        ingestBtn.disabled = isPipelineRunning || !hasSourceText;
    }
    if (reRunBtn) {
        reRunBtn.disabled = isPipelineRunning || !hasRepository;
    }
    if (newSessBtn) newSessBtn.disabled = isPipelineRunning;
    if (clearBtn) clearBtn.disabled = isPipelineRunning;
    if (chatInput) chatInput.disabled = isPipelineRunning;
    if (sendBtn) sendBtn.disabled = isPipelineRunning || isChatSending;

    document.querySelectorAll(".refactor-row-btn").forEach((btn) => {
        btn.disabled = isPipelineRunning;
    });

    if (sessionList) {
        sessionList.classList.toggle("pointer-events-none", isPipelineRunning);
        sessionList.classList.toggle("opacity-60", isPipelineRunning);
    }
}

function toggleLock(locked, msg = "Multi-agent pipeline running...") {
    isPipelineRunning = locked;
    const lock = document.getElementById("chatLock");
    document.getElementById("chatLockMessage").innerText = msg;
    lock.classList.toggle("hidden", !locked);
    syncActionButtonsState();
}

async function ingestOnly() {
    if (isPipelineRunning) return;
    const source = document.getElementById("repoPath").value.trim();
    if (!source) return alert("Enter a GitHub URL or local repository path.");

    toggleLock(true, "Cloning & indexing repository into PostgreSQL...");
    setStage("ingestor", "running");
    try {
        const res = await fetch("/api/ingest", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ session_id: activeSessionId, data: source }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Ingestion failed");
        setStage("ingestor", "done");
        toggleLock(false);
        await refreshSessions();
        await loadSession(activeSessionId);
    } catch (err) {
        setStage("ingestor", "error");
        toggleLock(false);
        alert(err.message);
    }
}

async function runAnalyzeOnly() {
    if (isPipelineRunning || !hasRepository) return;
    toggleLock(true, "Analyst Agent auditing repository...");
    setStage("analyst", "running");
    try {
        const res = await fetch("/api/analyze", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ session_id: activeSessionId }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Analysis failed");
        setStage("analyst", "done");
        toggleLock(false);
        await refreshSessions();
        await loadSession(activeSessionId);
    } catch (err) {
        setStage("analyst", "error");
        toggleLock(false);
        alert(err.message);
    }
}

async function runRefactorTarget(targetFile) {
    if (isPipelineRunning) return;
    toggleLock(true, `Developer & Reviewer Agents refactoring ${targetFile}...`);
    setStage("developer", "running");
    try {
        const res = await fetch("/api/refactor", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ session_id: activeSessionId, target_file: targetFile }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Refactor failed");
        setStage("developer", "done");
        setStage("reviewer", "done");
        toggleLock(false);
        await refreshSessions();
        await loadSession(activeSessionId);
        switchTab("diff");
    } catch (err) {
        setStage("developer", "error");
        toggleLock(false);
        alert(err.message);
    }
}

async function runFullPipelineStream() {
    if (isPipelineRunning) return;
    const source = document.getElementById("repoPath").value.trim();
    if (!source) return alert("Enter a GitHub URL or local repository path.");

    resetStepper();
    const logBanner = document.getElementById("liveStreamLog");
    const logMsg = document.getElementById("liveStreamMessage");
    logBanner.classList.remove("hidden");
    logMsg.innerText = "Connecting to LangGraph streaming pipeline...";
    toggleLock(true, "Running LangGraph Multi-Agent Pipeline...");

    try {
        const response = await fetch("/api/pipeline/stream", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ session_id: activeSessionId, data: source }),
        });
        if (!response.ok || !response.body) {
            const errJson = await response.json().catch(() => ({}));
            throw new Error(errJson.detail || "Pipeline stream failed to start");
        }

        const reader = response.body.getReader();
        const decoder = new TextDecoder("utf-8");
        let buffer = "";

        while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const parts = buffer.split("\n\n");
            buffer = parts.pop() || "";

            for (const chunk of parts) {
                const line = chunk.trim();
                if (!line.startsWith("data:")) continue;
                const evt = JSON.parse(line.slice(5).trim());
                handlePipelineEvent(evt, logMsg);
            }
        }
        toggleLock(false);
        await refreshSessions();
        await loadSession(activeSessionId);
    } catch (err) {
        toggleLock(false);
        alert("Pipeline error: " + err.message);
    } finally {
        logBanner.classList.add("hidden");
        if (isPipelineRunning) toggleLock(false);
    }
}

function handlePipelineEvent(evt, logMsgEl) {
    if (evt.message) {
        logMsgEl.innerText = evt.message;
        document.getElementById("chatLockMessage").innerText = evt.message;
    }
    if (evt.event === "step" && evt.agent) {
        setStage(evt.agent, "running");
    } else if (evt.event === "ingest_complete") {
        setStage("ingestor", "done");
        logMsgEl.innerText = `Indexed ${evt.file_count} files (${evt.total_lines} lines).`;
    } else if (evt.event === "analyst_complete") {
        setStage("analyst", "done");
        logMsgEl.innerText = `Audit complete (Health ${evt.health_score}/100). Target: ${evt.target_file_path}`;
    } else if (evt.event === "reviewer_complete") {
        setStage("developer", "done");
        setStage("reviewer", evt.approved ? "done" : "running");
        logMsgEl.innerText = `Reviewer score: ${evt.review_score}/100 (${evt.approved ? "Approved" : "Retrying Developer"})`;
    } else if (evt.event === "refactor_complete") {
        setStage("developer", "done");
        setStage("reviewer", "done");
    } else if (evt.event === "error") {
        alert("Pipeline Error: " + evt.message);
    }
}

async function searchDbChunks() {
    const q = document.getElementById("ftsQueryInput").value.trim();
    const container = document.getElementById("ftsResults");
    container.innerHTML = `<div class="text-slate-500">Searching PostgreSQL chunks...</div>`;

    const res = await fetch(
        `/api/search/${encodeURIComponent(activeSessionId)}?q=${encodeURIComponent(q)}`
    );
    const data = await res.json();
    if (!data.results || !data.results.length) {
        container.innerHTML = `<div class="text-slate-500">No matching code chunks found.</div>`;
        return;
    }

    container.innerHTML = data.results
        .map(
            (r) => `
        <div class="p-3 rounded-lg bg-slate-950 border border-slate-800 space-y-1.5">
            <div class="flex items-center justify-between text-[11px] font-mono">
                <span class="text-blue-300">${escapeHtml(r.relative_path)}:${r.start_line}-${r.end_line}</span>
                <span class="text-slate-500">${escapeHtml(r.symbol_name || "module")}</span>
            </div>
            <pre class="text-[11px] text-slate-300 overflow-x-auto max-h-36">${escapeHtml(r.content)}</pre>
        </div>`
        )
        .join("");
}

function addUserMessage(msg) {
    const div = document.createElement("div");
    div.className = "flex gap-3 flex-row-reverse fade-in";
    div.innerHTML = `
        <div class="w-7 h-7 rounded-full bg-slate-700 flex items-center justify-center shrink-0 text-[11px] font-bold">U</div>
        <div class="bg-blue-600 px-3.5 py-2.5 rounded-2xl rounded-tr-none max-w-lg text-xs text-white shadow">${escapeHtml(msg)}</div>
    `;
    const box = document.getElementById("chatHistory");
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
}

function addBotMessage(msg, citations = null) {
    const div = document.createElement("div");
    div.className = "flex gap-3 fade-in";
    const parsedHtml = marked.parse(msg || "");
    let citationHtml = "";
    if (citations && citations.length > 0) {
        const pills = citations
            .map(
                (c) =>
                    `<span class="px-1.5 py-0.5 rounded bg-slate-900 border border-slate-700 text-[10px] font-mono text-blue-300">${escapeHtml(c.file)}:${escapeHtml(c.lines)}</span>`
            )
            .join(" ");
        citationHtml = `<div class="mt-2 pt-2 border-t border-slate-700/50 flex flex-wrap gap-1 items-center"><span class="text-[10px] text-slate-500 mr-1">DB Context:</span>${pills}</div>`;
    }

    div.innerHTML = `
        <div class="w-7 h-7 rounded-full bg-gradient-to-br from-blue-500 to-purple-600 flex items-center justify-center shrink-0 text-[11px] text-white shadow">
            <i class="fa-solid fa-robot"></i>
        </div>
        <div class="bg-slate-800/80 px-4 py-3 rounded-2xl rounded-tl-none max-w-xl text-xs text-slate-200 border border-slate-700/60 prose prose-invert">
            ${parsedHtml}
            ${citationHtml}
        </div>
    `;
    const box = document.getElementById("chatHistory");
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
}

async function sendChat() {
    if (isPipelineRunning || isChatSending) return;
    const input = document.getElementById("chatInput");
    const msg = input.value.trim();
    if (!msg) return;

    isChatSending = true;
    syncActionButtonsState();
    addUserMessage(msg);
    input.value = "";

    const typingId = "typing-" + Date.now();
    const typingEl = document.createElement("div");
    typingEl.id = typingId;
    typingEl.innerHTML = `<div class="text-slate-500 italic text-xs ml-10 animate-pulse">Querying PostgreSQL context & LLM...</div>`;
    const box = document.getElementById("chatHistory");
    box.appendChild(typingEl);
    box.scrollTop = box.scrollHeight;

    try {
        const res = await fetch("/api/chat", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ session_id: activeSessionId, data: msg }),
        });
        const data = await res.json();
        document.getElementById(typingId)?.remove();
        if (!res.ok) throw new Error(data.detail || "Chat error");
        addBotMessage(data.reply, data.retrieved_chunks);
        if (data.generated_file) {
            await loadSession(activeSessionId);
        }
    } catch (err) {
        document.getElementById(typingId)?.remove();
        addBotMessage("Error: " + err.message);
    } finally {
        isChatSending = false;
        syncActionButtonsState();
    }
}
