const TOKEN_KEY = "nuncio_token";
const NO_CONTEXT_TEXT = "O corpus indexado não traz base suficiente para responder a essa pergunta.";

const state = {
  token: localStorage.getItem(TOKEN_KEY) || "",
  authMode: "login",
  chatId: null,
  chats: [],
  busy: false,
  corpus: null,
  selectedCorpusKey: null,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(text) {
  return String(text)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function formatInline(text) {
  return escapeHtml(text).replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
}

function renderMarkdown(raw) {
  const lines = String(raw || "").replace(/\r\n/g, "\n").split("\n");
  const html = [];
  let listType = null;
  let para = [];

  const flushPara = () => {
    if (!para.length) return;
    html.push(`<p>${para.map(formatInline).join("<br />")}</p>`);
    para = [];
  };

  const closeList = () => {
    if (!listType) return;
    html.push(`</${listType}>`);
    listType = null;
  };

  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed) {
      flushPara();
      closeList();
      continue;
    }

    const ulMatch = trimmed.match(/^[-*]\s+(.+)$/);
    const olMatch = trimmed.match(/^\d+\.\s+(.+)$/);

    if (ulMatch) {
      flushPara();
      if (listType !== "ul") {
        closeList();
        listType = "ul";
        html.push("<ul>");
      }
      html.push(`<li>${formatInline(ulMatch[1])}</li>`);
      continue;
    }

    if (olMatch) {
      flushPara();
      if (listType !== "ol") {
        closeList();
        listType = "ol";
        html.push("<ol>");
      }
      html.push(`<li>${formatInline(olMatch[1])}</li>`);
      continue;
    }

    closeList();
    para.push(trimmed);
  }

  flushPara();
  closeList();
  return html.join("");
}

function setToken(token) {
  state.token = token || "";
  if (state.token) {
    localStorage.setItem(TOKEN_KEY, state.token);
  } else {
    localStorage.removeItem(TOKEN_KEY);
  }
}

async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (state.token) {
    headers.Authorization = `Bearer ${state.token}`;
  }
  const res = await fetch(path, { ...options, headers });
  if (res.status === 401 && state.token) {
    logout();
    throw new Error("Sessão expirada. Entra novamente.");
  }
  return res;
}

function showAuthError(msg) {
  const box = $("auth-error");
  if (!msg) {
    box.textContent = "";
    box.classList.add("hidden");
    return;
  }
  box.textContent = msg;
  box.classList.remove("hidden");
}

function setAuthMode(mode) {
  state.authMode = mode;
  document.querySelectorAll(".auth-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.mode === mode);
  });
  $("auth-password").autocomplete = mode === "login" ? "current-password" : "new-password";
  $("auth-submit").textContent = mode === "login" ? "Entrar" : "Criar conta";
  showAuthError("");
}

function currentRoute() {
  const hash = location.hash.replace(/^#\/?/, "").trim();
  if (hash === "corpus" || hash === "chat" || hash === "login") return hash;
  return state.token ? "chat" : "login";
}

function navigate(route) {
  const target = `#/${route}`;
  if (location.hash !== target) {
    location.hash = target;
    return;
  }
  syncRoute();
}

function syncRoute() {
  let route = currentRoute();
  if (!state.token && route !== "login") {
    navigate("login");
    return;
  }
  if (state.token && route === "login") {
    navigate("chat");
    return;
  }

  const isLogin = route === "login";
  $("view-login").classList.toggle("hidden", !isLogin);
  $("app-shell").classList.toggle("hidden", isLogin);

  if (isLogin) return;

  $("view-chat").classList.toggle("hidden", route !== "chat");
  $("view-corpus").classList.toggle("hidden", route !== "corpus");

  document.querySelectorAll(".nav-link").forEach((link) => {
    link.classList.toggle("active", link.dataset.route === route);
  });

  if (route === "corpus" && !state.corpus) {
    loadCorpus(false);
  }
}

function logout() {
  setToken("");
  state.chatId = null;
  state.chats = [];
  state.corpus = null;
  state.selectedCorpusKey = null;
  $("chat-list").innerHTML = "";
  resetChatLog();
  navigate("login");
}

function resetChatLog() {
  const log = $("log");
  log.innerHTML = '<div class="empty-state">Faz uma pergunta para pesquisar nos documentos indexados.</div>';
}

function openExcerpt(source) {
  $("excerpt-title").textContent = source.title || source.file || "Excerto";
  const score = typeof source.score === "number" ? source.score.toFixed(4) : "-";
  $("excerpt-meta").textContent = `${source.category || ""} · ${source.file || ""} · score ${score}`;
  $("excerpt-body").textContent = source.text || "Excerto indisponível para esta conversa antiga.";
  $("excerpt-modal").classList.remove("hidden");
}

function closeExcerpt() {
  $("excerpt-modal").classList.add("hidden");
}

function appendSources(article, sources) {
  const old = article.querySelector(".sources-wrap");
  if (old) old.remove();
  if (!Array.isArray(sources) || !sources.length) return;

  const wrap = document.createElement("div");
  wrap.className = "sources-wrap";
  for (const s of sources) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "source-chip";
    const score = typeof s.score === "number" ? ` · ${s.score.toFixed(3)}` : "";
    chip.textContent = `${s.title || s.file} (${s.category}${score})`;
    chip.addEventListener("click", () => openExcerpt(s));
    wrap.appendChild(chip);
  }
  article.appendChild(wrap);
}

function appendMessage(role, content, sources = []) {
  const log = $("log");
  const empty = log.querySelector(".empty-state");
  if (empty) empty.remove();

  const article = document.createElement("article");
  article.className = `msg ${role}`;

  if (role === "user") {
    article.textContent = content;
  } else {
    const body = document.createElement("div");
    body.className = "msg-body";
    body.innerHTML = renderMarkdown(content);
    article.appendChild(body);
    if (content.trim() === NO_CONTEXT_TEXT) {
      article.classList.add("no-context");
    }
    appendSources(article, sources);
  }

  log.appendChild(article);
  log.scrollTop = log.scrollHeight;
  return article;
}

function renderChatList() {
  const list = $("chat-list");
  list.innerHTML = "";
  for (const c of state.chats) {
    const row = document.createElement("div");
    row.className = `chat-row${c.id === state.chatId ? " active" : ""}`;

    const openBtn = document.createElement("button");
    openBtn.type = "button";
    openBtn.className = "chat-open";
    openBtn.textContent = c.title || "Conversa";
    openBtn.title = c.title || "Conversa";
    openBtn.addEventListener("click", () => openChat(c.id));

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "chat-del";
    delBtn.textContent = "×";
    delBtn.title = "Apagar conversa";
    delBtn.setAttribute("aria-label", `Apagar ${c.title || "conversa"}`);
    delBtn.addEventListener("click", () => deleteChat(c.id));

    row.append(openBtn, delBtn);
    list.appendChild(row);
  }
}

async function loadChats() {
  const res = await apiFetch("api/chats");
  if (!res.ok) return;
  state.chats = await res.json();
  renderChatList();
}

async function openChat(chatId) {
  const res = await apiFetch(`api/chats/${encodeURIComponent(chatId)}`);
  if (!res.ok) return;
  const chat = await res.json();
  state.chatId = chat.id;
  $("log").innerHTML = "";
  for (const m of chat.messages || []) {
    appendMessage(m.role, m.content, m.sources || []);
  }
  if (!(chat.messages || []).length) {
    resetChatLog();
  }
  renderChatList();
  navigate("chat");
}

async function deleteChat(chatId) {
  const res = await apiFetch(`api/chats/${encodeURIComponent(chatId)}`, { method: "DELETE" });
  if (!res.ok) return;
  state.chats = state.chats.filter((c) => c.id !== chatId);
  if (state.chatId === chatId) {
    state.chatId = null;
    resetChatLog();
  }
  renderChatList();
}

async function clearHistory() {
  if (!confirm("Apagar todas as tuas conversas guardadas?")) return;
  const res = await apiFetch("api/chats", { method: "DELETE" });
  if (!res.ok) return;
  state.chats = [];
  state.chatId = null;
  resetChatLog();
  renderChatList();
}

async function sendMessage(text) {
  if (state.busy || !text) return;
  state.busy = true;
  $("send-btn").disabled = true;

  appendMessage("user", text);
  const assistantEl = appendMessage("assistant", "");
  const bodyEl = assistantEl.querySelector(".msg-body");
  let acc = "";

  try {
    const res = await apiFetch("api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: state.chatId, message: text }),
    });
    if (!res.ok || !res.body) {
      throw new Error(`Erro HTTP ${res.status}`);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });

      const frames = buf.split("\n\n");
      buf = frames.pop() || "";

      for (const frame of frames) {
        const dataLine = frame.split("\n").find((ln) => ln.startsWith("data:"));
        if (!dataLine) continue;
        const ev = JSON.parse(dataLine.slice(5).trim());

        if (ev.type === "meta") {
          state.chatId = ev.chat_id;
          appendSources(assistantEl, ev.sources || []);
        } else if (ev.type === "token") {
          acc += ev.text;
          bodyEl.innerHTML = renderMarkdown(acc);
          assistantEl.classList.toggle("no-context", acc.trim() === NO_CONTEXT_TEXT);
          $("log").scrollTop = $("log").scrollHeight;
        }
      }
    }

    await loadChats();
  } catch (err) {
    bodyEl.innerHTML = renderMarkdown(err.message || "Falha ao obter resposta.");
  } finally {
    state.busy = false;
    $("send-btn").disabled = false;
  }
}

function renderCorpusDetail(item) {
  const detail = $("corpus-detail");
  if (!item) {
    detail.innerHTML = '<p class="muted">Seleciona um documento para ver metadados e amostra.</p>';
    return;
  }

  const previews = (item.preview || [])
    .map((p) => `<p class="preview-block">${escapeHtml(p)}</p>`)
    .join("");

  const sourceLink = item.source_url
    ? `<a href="${escapeHtml(item.source_url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.source_url)}</a>`
    : "-";

  detail.innerHTML = `
    <h3>${escapeHtml(item.title)}</h3>
    <dl class="kv-list">
      <dt>Categoria</dt><dd>${escapeHtml(item.category)}</dd>
      <dt>Ficheiro</dt><dd>${escapeHtml(item.file)}</dd>
      <dt>Autor</dt><dd>${escapeHtml(item.author || "-")}</dd>
      <dt>Ano</dt><dd>${item.year ?? "-"}</dd>
      <dt>Idioma</dt><dd>${escapeHtml(item.language || "-")}</dd>
      <dt>Parágrafos</dt><dd>${item.paragraphs}</dd>
      <dt>Chars / média</dt><dd>${item.chars_total} (${item.avg_chars})</dd>
      <dt>Origem</dt><dd>${sourceLink}</dd>
    </dl>
    ${previews || '<p class="muted">Sem amostra de texto.</p>'}
  `;
}

function renderCorpus() {
  const items = state.corpus?.items || [];
  const q = $("corpus-search").value.trim().toLowerCase();
  const cat = $("corpus-category").value;
  const onlyIssues = $("corpus-only-issues").checked;

  const filtered = items.filter((item) => {
    if (cat && item.category !== cat) return false;
    if (onlyIssues && item.healthy) return false;
    if (!q) return true;
    const hay = `${item.title} ${item.author} ${item.file} ${item.category}`.toLowerCase();
    return hay.includes(q);
  });

  const issuesCount = items.filter((i) => !i.healthy).length;
  $("corpus-summary").textContent =
    `${filtered.length} de ${items.length} documentos · ${issuesCount} alerta(s)`;

  const list = $("corpus-items");
  list.innerHTML = "";
  let selectedItem = null;

  for (const item of filtered) {
    const key = `${item.category}/${item.file}`;
    if (key === state.selectedCorpusKey) selectedItem = item;

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `corpus-row${key === state.selectedCorpusKey ? " active" : ""}`;
    btn.innerHTML = `
      <div class="corpus-row-top">
        <span class="corpus-row-title">${escapeHtml(item.title)}</span>
        <span class="pill ${item.healthy ? "pill-ok" : "pill-warn"}">${item.healthy ? "ok" : "alerta"}</span>
      </div>
      <div class="corpus-row-meta">${escapeHtml(item.category)} · ${item.paragraphs} parágrafos · média ${item.avg_chars} chars</div>
    `;
    btn.addEventListener("click", () => {
      state.selectedCorpusKey = key;
      renderCorpus();
    });
    list.appendChild(btn);
  }

  renderCorpusDetail(selectedItem || filtered[0] || null);
}

async function loadCorpus(refresh) {
  $("corpus-summary").textContent = "A carregar…";
  const res = await apiFetch(`api/corpus?refresh=${refresh ? "true" : "false"}`);
  if (!res.ok) {
    $("corpus-summary").textContent = "Erro ao carregar corpus.";
    return;
  }
  state.corpus = await res.json();

  const cats = [...new Set((state.corpus.items || []).map((i) => i.category))].sort();
  const select = $("corpus-category");
  const prev = select.value;
  select.innerHTML = '<option value="">Todas as categorias</option>';
  for (const c of cats) {
    const opt = document.createElement("option");
    opt.value = c;
    opt.textContent = c;
    select.appendChild(opt);
  }
  select.value = cats.includes(prev) ? prev : "";
  renderCorpus();
}

document.querySelectorAll(".auth-tab").forEach((btn) => {
  btn.addEventListener("click", () => setAuthMode(btn.dataset.mode));
});

$("auth-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  showAuthError("");
  const email = $("auth-email").value.trim();
  const password = $("auth-password").value;
  const endpoint = state.authMode === "login" ? "api/auth/login" : "api/auth/register";

  $("auth-submit").disabled = true;
  try {
    const res = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.token) {
      throw new Error(data.detail || "Credenciais inválidas.");
    }
    setToken(data.token);
    $("auth-password").value = "";
    resetChatLog();
    await loadChats();
    navigate("chat");
  } catch (err) {
    showAuthError(err.message || "Falha na autenticação.");
  } finally {
    $("auth-submit").disabled = false;
  }
});

$("new-chat").addEventListener("click", () => {
  state.chatId = null;
  resetChatLog();
  renderChatList();
  navigate("chat");
  $("prompt").focus();
});

$("clear-history").addEventListener("click", clearHistory);
$("logout").addEventListener("click", logout);

$("chat-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = $("prompt");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  sendMessage(text);
});

$("prompt").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("chat-form").requestSubmit();
  }
});

$("corpus-refresh").addEventListener("click", () => loadCorpus(true));
$("corpus-search").addEventListener("input", renderCorpus);
$("corpus-category").addEventListener("change", renderCorpus);
$("corpus-only-issues").addEventListener("change", renderCorpus);

$("excerpt-close").addEventListener("click", closeExcerpt);
$("excerpt-modal").addEventListener("click", (e) => {
  if (e.target === $("excerpt-modal")) closeExcerpt();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeExcerpt();
});

window.addEventListener("hashchange", syncRoute);

(async function init() {
  resetChatLog();
  syncRoute();
  if (state.token) {
    await loadChats();
  }
})();