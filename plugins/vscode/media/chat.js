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
      document.querySelectorAll(".approval button").forEach(button => button.disabled = true);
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
        showApproval(msg.id, "执行计划", [msg.route, msg.description, ...msg.tasks.map(t =>
          t.id + " · " + t.desc + (t.deps?.length ? "（依赖 " + t.deps.join(", ") + "）" : "")
        )].filter(Boolean).join("\n"), true);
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
        costText.textContent = `估算 ¥${msg.cost.toFixed(6)}`;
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

    let taskEl = Array.from(taskProgressEl.children).find(el => el.dataset.task === taskId);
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
    taskEl.querySelector(".detail").textContent = detail || status;
    scrollToBottom();
  }

  function showApproval(id, tool, args, plan = false) {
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
