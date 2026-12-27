// @ts-nocheck
(function () {
  const vscode = acquireVsCodeApi();
  const messagesEl = document.getElementById("messages");
  const inputEl = document.getElementById("input");
  const sendBtn = document.getElementById("send-btn");
  const cancelBtn = document.getElementById("cancel-btn");
  const statusText = document.getElementById("status-text");
  const costText = document.getElementById("cost-text");

  let streaming = false;
  let currentAssistantEl = null;
  let planningEl = null;
  let taskProgressEl = null;

  // --- Send message ---
  function sendMessage() {
    const text = inputEl.value.trim();
    if (!text || streaming) return;

    if (text.startsWith("/")) {
      vscode.postMessage({ type: "command", command: text });
    } else {
      vscode.postMessage({ type: "chat", message: text });
    }

    appendUserMessage(text);
    inputEl.value = "";
    setStreaming(true);
    showPlanning("等待响应…");
  }

  for (const button of document.querySelectorAll("[data-command]")) {
    button.addEventListener("click", () => {
      if (streaming) return;
      vscode.postMessage({type: "command", command: button.dataset.command});
      setStreaming(true);
    });
  }

  sendBtn.addEventListener("click", sendMessage);
  inputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      sendMessage();
    }
  });

  cancelBtn.addEventListener("click", () => {
    vscode.postMessage({ type: "cancel" });
  });

  function setStreaming(v) {
    streaming = v;
    if (!v) {
      document.querySelectorAll(".approval .actions button").forEach(button => button.disabled = true);
    }
    sendBtn.style.display = v ? "none" : "";
    cancelBtn.style.display = v ? "" : "none";
  }

  // --- Render messages ---
  function appendUserMessage(text) {
    const el = document.createElement("div");
    el.className = "message user";
    el.innerHTML = `<div class="role">我</div><div class="content">${escapeHtml(text)}</div>`;
    messagesEl.appendChild(el);
    scrollToBottom();
  }

  function getOrCreateAssistant() {
    if (!currentAssistantEl) {
      currentAssistantEl = document.createElement("div");
      currentAssistantEl.className = "message assistant";
      currentAssistantEl.innerHTML = `<div class="role">Deep Coder</div><div class="content"></div>`;
      messagesEl.appendChild(currentAssistantEl);
    }
    return currentAssistantEl.querySelector(".content");
  }

  function finishAssistant(plain = false) {
    if (currentAssistantEl) {
      const content = currentAssistantEl.querySelector(".content");
      if (content && !plain) {
        content.innerHTML = renderMarkdown(content.textContent || "");
      }
    }
    planningEl?.remove();
    currentAssistantEl = null;
    planningEl = null;
    taskProgressEl = null;
  }

  // --- Handle server messages ---
  window.addEventListener("message", (event) => {
    const msg = event.data;
    if (msg.route || msg.mode) {
      statusText.textContent = "已连接 · " + (msg.route || msg.mode);
      statusText.title = msg.route || msg.mode;
    }
    switch (msg.type) {
      case "connection":
        statusText.title = "";
        if (msg.status === "connected") {
          statusText.textContent = "已连接";
          statusText.className = "connected";
        } else {
          statusText.textContent = "未连接";
          finishAssistant();
          setStreaming(false);
          statusText.className = "";
        }
        break;

      case "planning":
        showPlanning(msg.reasoning);
        break;

      case "token":
        appendToken(msg.content);
        break;

      case "task_progress":
        updateTaskProgress(msg.task_id, msg.status, msg.detail);
        break;

      case "plan_approval":
        showApproval(msg.id, "执行计划", [msg.route, msg.description].filter(Boolean).join("\n"),
          true, msg.tasks);
        break;
      case "busy":
        appendError(msg.message);
        break;
      case "approval":
        showApproval(msg.id, msg.tool, msg.arguments);
        break;

      case "diff":
        showDiff(msg.file, msg.patch);
        break;

      case "cost":
        costText.textContent = "估算 ¥" + msg.cost.toFixed(6);
        costText.title = "";
        if (msg.budget > 0 && Number.isFinite(msg.remaining)) {
          costText.textContent += " · 可用 ¥" + msg.remaining.toFixed(4);
          costText.title = "会话软预算 ¥" + msg.budget.toFixed(6);
        }
        break;

      case "done":
        if (msg.content) {
          const content = getOrCreateAssistant();
          if (!content.textContent) {
            content.textContent = msg.content;
          }
        }
        if (msg.plain && currentAssistantEl) {
          currentAssistantEl.querySelector(".content").style.whiteSpace = "pre-wrap";
        }
        finishAssistant(msg.plain === true);
        setStreaming(false);
        scrollToBottom();
        break;

      case "error":
        finishAssistant();
        appendError(msg.message);
        setStreaming(false);
        break;
    }
  });

  function showPlanning(reasoning) {
    if (!planningEl) {
      planningEl = document.createElement("div");
      planningEl.className = "planning";
      planningEl.innerHTML = `<div class="label">Deep Coder</div><div class="reasoning"></div>`;
      messagesEl.appendChild(planningEl);
    }
    const r = planningEl.querySelector(".reasoning");
    const text = r.textContent + reasoning;
    r.textContent = text.length > 300 ? "..." + text.slice(-300) : text;
    scrollToBottom();
  }

  function appendToken(token) {
    // Remove planning indicator when tokens start
    if (planningEl) {
      planningEl.remove();
      planningEl = null;
    }
    const content = getOrCreateAssistant();
    content.textContent += token;
    scrollToBottom();
  }

  function updateTaskProgress(taskId, status, detail) {
    if (!taskProgressEl) {
      taskProgressEl = document.createElement("div");
      taskProgressEl.className = "task-progress";
      messagesEl.appendChild(taskProgressEl);
    }

    let taskEl = Array.from(taskProgressEl.querySelectorAll(".task-item")).find(el => el.dataset.task === taskId);
    if (!taskEl) {
      taskEl = document.createElement("div");
      taskEl.className = "task-item pending";
      taskEl.setAttribute("data-task", taskId);
      taskEl.innerHTML = `<span class="icon">○</span><span class="task-id">${escapeHtml(taskId)}</span><span class="detail">等待执行</span>`;
      taskProgressEl.appendChild(taskEl);
    }

    const icons = { running: "⟳", completed: "✓", failed: "✗", pending: "○" };
    taskEl.className = `task-item ${status}`;
    taskEl.querySelector(".icon").textContent = icons[status] || "○";
    const labels = {pending:"待执行", running:"执行中", completed:"已完成", failed:"失败"};
    taskEl.querySelector(".detail").textContent = detail === "Blocked by failed dependency"
      ? "依赖失败，已阻塞" : (!detail || detail === "done" ? labels[status] || status : detail);
    const summary = taskProgressEl.querySelector(".graph-summary");
    if (summary) {
      const count = taskProgressEl.querySelectorAll(".completed").length;
      const total = taskProgressEl.querySelectorAll(".task-item").length;
      summary.textContent = "任务依赖 · 已完成 " + count + "/" + total;
    }
    scrollToBottom();
  }

  function buildGraph(tasks, parent) {
    taskProgressEl = document.createElement("div");
    taskProgressEl.className = "task-progress graph";
    parent.appendChild(taskProgressEl);
    const summary = document.createElement("strong");
    summary.className = "graph-summary";
    summary.setAttribute("aria-live", "polite");
    taskProgressEl.appendChild(summary);
    const remaining = new Map(tasks.map(t => [t.id, t]));
    let level = 0;
    while (remaining.size) {
      const pending = Array.from(remaining.values());
      const ready = pending.filter(t => !(t.deps || []).some(id => remaining.has(id)));
      const group = ready.length ? ready : pending;
      const heading = document.createElement("div");
      heading.className = "stage";
      heading.textContent = (level ? "↓ " : "") + "第 " + (++level) + " 层" +
        (group.length > 1 ? " · 可并行" : "");
      taskProgressEl.appendChild(heading);
      const layer = document.createElement("div");
      layer.className = "layer";
      taskProgressEl.appendChild(layer);
      for (const task of group) {
        remaining.delete(task.id);
        const card = document.createElement("div");
        card.dataset.task = task.id;
        card.className = "task-item";
        card.innerHTML = '<span class="icon"></span><strong class="task-id"></strong>' +
          '<span class="detail"></span><div class="desc"></div><div class="edges"></div>';
        card.querySelector(".task-id").textContent = task.id;
        card.querySelector(".desc").textContent = task.desc;
        for (const id of task.deps || []) {
          const edge = document.createElement("button");
          edge.textContent = "↑ 依赖 " + id;
          edge.addEventListener("click", () => {
            const graph = card.closest(".graph");
            const target = Array.from(graph.querySelectorAll(".task-item"))
              .find(el => el.dataset.task === id);
            if (target) {
              target.tabIndex = -1;
              target.focus();
              target.scrollIntoView?.({block:"nearest"});
            }
          });
          card.querySelector(".edges").appendChild(edge);
        }
        layer.appendChild(card);
        updateTaskProgress(task.id, task.status || "pending", "");
      }
    }
  }

  function showApproval(id, tool, args, plan = false, tasks = []) {
    setStreaming(true);
    planningEl?.remove();
    planningEl = null;
    const el = document.createElement("div");
    el.className = "approval";
    el.innerHTML = '<div class="tool-name"></div><div class="args"></div><div class="actions"></div>';
    el.querySelector(".tool-name").textContent = "请确认 · " + tool;
    let text = args;
    if (!plan) {
      try { text = JSON.stringify(JSON.parse(args), null, 2); } catch {}
    }
    el.querySelector(".args").textContent = text;
    if (plan) buildGraph(tasks, el.querySelector(".args"));
    const actions = el.querySelector(".actions");
    for (const approved of [true, false]) {
      const button = document.createElement("button");
      button.className = approved ? "approve-btn" : "deny-btn";
      button.textContent = approved ? "同意" : "拒绝";
      button.addEventListener("click", () => {
        vscode.postMessage(plan
          ? {type:"plan_approval_response", id, decision:approved ? "yes" : "no"}
          : {type:"approval_response", id, approved});
        actions.textContent = approved ? "已同意" : "已拒绝";
      });
      actions.appendChild(button);
    }
    messagesEl.appendChild(el);
    scrollToBottom();
  }

  function showDiff(file, patch) {
    const el = document.createElement("div");
    el.className = "diff-block";
    const header = document.createElement("div");
    header.className = "diff-header";
    header.textContent = file;
    el.appendChild(header);
    for (const line of (patch || "内容无变化").split("\n")) {
      const row = document.createElement("div");
      row.className = "diff-line";
      if (line.startsWith("-")) row.classList.add("removed");
      if (line.startsWith("+")) row.classList.add("added");
      row.textContent = line;
      el.appendChild(row);
    }
    messagesEl.appendChild(el);
    scrollToBottom();
  }

  function appendError(message) {
    const el = document.createElement("div");
    el.className = "message assistant";
    el.innerHTML = `<div class="role" style="color:var(--vscode-terminal-ansiRed)">错误</div><div class="content">${escapeHtml(message)}</div>`;
    messagesEl.appendChild(el);
    scrollToBottom();
  }

  // --- Helpers ---
  function scrollToBottom() {
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str;
    return div.innerHTML;
  }

  function renderMarkdown(text) {
    // Simple markdown: code blocks, inline code, bold, lists
    return escapeHtml(text)
      .replace(/```(\w*)\n([\s\S]*?)```/g, '<pre><code>$2</code></pre>')
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/^- (.+)$/gm, "<li>$1</li>")
      .replace(/\n/g, "<br>");
  }
  vscode.postMessage({type:"ready"});
})();
