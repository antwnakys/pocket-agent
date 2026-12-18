// pocket-agent app: setup and chat in one page.
//
// Safety rule for this whole file: text from the server (file names,
// answers, settings) is only ever put on the page with textContent or as
// element attributes like `value` — never as HTML. Answers can contain
// anything a document said.
"use strict";

const TOKEN = document.querySelector('meta[name="token"]').content;
const main = document.getElementById("main");
const agentsNav = document.getElementById("agents");

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

// el("div", {className: "x", onclick: f}, "text", otherElement) -> element
function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "dataset") Object.assign(node.dataset, value);
    else node[key] = value;
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

function clear(node) { node.textContent = ""; return node; }
function show(...nodes) { clear(main); nodes.forEach((n) => main.appendChild(n)); }
function gb(value) { return value === null || value === undefined ? "unknown" : `${value} GB`; }

async function api(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Token": TOKEN},
    body: JSON.stringify(body || {}),
  });
  const data = await response.json().catch(() => ({error: "Bad reply from the app."}));
  if (!response.ok) throw new Error(data.error || `Error ${response.status}`);
  return data;
}

// For slow work: the reply is one JSON object per line. onEvent(event) per line.
async function stream(path, body, onEvent) {
  const response = await fetch(path, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Token": TOKEN},
    body: JSON.stringify(body || {}),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || `Error ${response.status}`);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let last = null;
  for (;;) {
    const {value, done} = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, {stream: true});
    let newline;
    while ((newline = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, newline).trim();
      buffer = buffer.slice(newline + 1);
      if (line) { last = JSON.parse(line); onEvent(last); }
    }
  }
  if (last && last.type === "error") throw new Error(last.text);
  return last;
}

function progressBar() {
  const fill = el("div");
  const bar = el("div", {className: "progress"}, fill);
  bar.set = (fraction) => { fill.style.width = `${Math.round(Math.min(1, fraction) * 100)}%`; };
  return bar;
}

function notice(kind, ...children) {
  return el("div", {className: `notice ${kind || ""}`}, ...children);
}

// A very small markdown renderer: paragraphs, lists, headings, **bold**, `code`.
function inline(parent, text) {
  for (const part of text.split(/(\*\*[^*]+\*\*|`[^`]+`)/)) {
    if (/^\*\*[^*]+\*\*$/.test(part)) parent.appendChild(el("strong", {}, part.slice(2, -2)));
    else if (/^`[^`]+`$/.test(part)) parent.appendChild(el("code", {}, part.slice(1, -1)));
    else if (part) parent.appendChild(document.createTextNode(part));
  }
}

function renderMarkdown(target, markdown) {
  clear(target);
  let list = null;
  for (const line of markdown.split("\n")) {
    const item = line.match(/^\s*(?:[-*]|(\d+)\.)\s+(.*)$/);
    if (item) {
      const tag = item[1] ? "ol" : "ul";
      if (!list || list.tagName.toLowerCase() !== tag) list = target.appendChild(el(tag));
      inline(list.appendChild(el("li")), item[2]);
      continue;
    }
    list = null;
    if (!line.trim()) continue;
    const heading = line.match(/^#{1,6}\s+(.*)$/);
    const node = el(heading ? "h3" : "p");
    inline(node, heading ? heading[1] : line);
    target.appendChild(node);
  }
}

// ---------------------------------------------------------------------------
// App state and the sidebar
// ---------------------------------------------------------------------------

const app = {agents: [], current: null, system: null, setup: null};

async function refreshAgents() {
  const state = await api("/api/state");
  app.agents = state.agents;
  clear(agentsNav);
  for (const agent of app.agents) {
    agentsNav.appendChild(el("button", {
      type: "button",
      className: "agent-item" + (agent.name === app.current ? " active" : ""),
      onclick: () => openChat(agent.name),
    }, agent.name, agent.broken ? el("small", {}, "broken settings") : agentDetails(agent)));
  }
  return app.agents;
}

// "~/Documents/manuals · 12 files": a long folder is cut short, the count always shows.
function agentDetails(agent) {
  const count = typeof agent.files === "number"
    ? `${agent.files} ${agent.files === 1 ? "file" : "files"}` : "";
  return el("small", {className: "agent-details", title: agent.folder || ""},
    el("span", {className: "agent-folder"}, agent.folder || ""),
    count && el("span", {className: "agent-files"}, (agent.folder ? " · " : "") + count));
}

document.getElementById("new-agent").addEventListener("click", () => startSetup(false));
document.getElementById("show-system").addEventListener("click", showSystem);

async function boot() {
  try {
    const agents = await refreshAgents();
    if (agents.length) openChat(agents[0].name);
    else startSetup(true);
  } catch (error) {
    show(el("div", {className: "page"}, notice("bad", `Couldn't start: ${error.message}`)));
  }
}

// ---------------------------------------------------------------------------
// Setup: five steps
// ---------------------------------------------------------------------------

const STEPS = ["Your computer", "Model server", "Models", "Your documents", "Reading files"];

function setupPage(stepIndex, ...content) {
  const steps = el("div", {className: "steps"}, STEPS.map((name, i) =>
    el("div", {className: "step" + (i === stepIndex ? " current" : i < stepIndex ? " done" : "")},
       `${i + 1}. ${name}`)));
  show(el("div", {className: "page"}, steps, el("div", {className: "card"}, ...content)));
}

async function startSetup(firstTime) {
  app.current = null;
  refreshAgents();
  app.setup = {provider: "ollama", base_url: "", firstTime};
  setupPage(0, el("p", {className: "muted"}, "Looking at your computer…"));
  try {
    app.system = await api("/api/system");
  } catch (error) {
    setupPage(0, notice("bad", error.message));
    return;
  }
  // Coming back for a second agent with Ollama running: skip to the models.
  if (!firstTime && app.system.ollama.running) stepModels();
  else stepComputer();
}

function stepComputer() {
  const {specs, recommendation, embed_model: embed} = app.system;
  const rec = recommendation.options.find((o) => o.recommended);
  setupPage(0,
    el("h1", {}, app.setup.firstTime ? "Welcome! Let's set up your private AI." : "Your computer"),
    el("p", {}, "Everything runs on this computer: your documents never leave it. ",
       "First, here is what this computer has:"),
    el("table", {className: "specs"},
      el("tr", {}, el("td", {}, "System"), el("td", {}, specs.system_label)),
      el("tr", {}, el("td", {}, "Processor"), el("td", {}, `${specs.cpu} (${specs.cpu_cores} cores)`)),
      el("tr", {}, el("td", {}, "Memory"), el("td", {}, gb(specs.memory_gb))),
      el("tr", {}, el("td", {}, "Graphics"), el("td", {},
        specs.gpu ? specs.gpu + (specs.gpu_memory_gb ? ` (${specs.gpu_memory_gb} GB)` : "") : "none found")),
      el("tr", {}, el("td", {}, "Free disk space"), el("td", {}, gb(specs.disk_free_gb)))),
    el("h2", {}, "Recommended model"),
    notice("", el("strong", {}, rec.name), ` (${rec.size_gb} GB download): ${rec.about}. `,
           recommendation.reason,
           el("div", {className: "small muted"},
              `Plus ${embed.name} (${embed.size_gb} GB), a small model that makes your files searchable.`)),
    recommendation.warnings.map((w) => notice("warn", w)),
    el("div", {className: "actions"}, el("button", {onclick: stepServer}, "Next")));
}

function stepServer() {
  const status = app.system.ollama;
  const install = app.system.install;
  const content = [el("h1", {}, "Model server")];
  if (app.setup.provider === "ollama" && status.running) {
    content.push(
      el("p", {}, el("span", {className: "ok"}, "✓ Ollama is running. "),
         "It runs the AI models on this computer."),
      el("div", {className: "actions"},
         el("button", {className: "secondary", onclick: stepComputer}, "Back"),
         el("button", {onclick: stepModels}, "Next")));
  } else if (app.setup.provider === "ollama") {
    const installed = status.installed;
    content.push(
      el("p", {}, "pocket-agent uses ", el("strong", {}, "Ollama"),
         ", a free program that runs AI models on your computer."),
      installed
        ? notice("warn", "Ollama is installed but not running.")
        : notice("", el("strong", {}, "Install Ollama:"),
            el("ol", {className: "plain"}, install.steps.map((s) => el("li", {}, s))),
            el("p", {}, el("a", {href: install.download, target: "_blank", rel: "noopener noreferrer"},
                           "Open the Ollama download page")),
            el("p", {className: "small muted"}, "Or in a terminal: ", el("code", {}, install.command))),
      el("div", {className: "row"},
         installed ? el("button", {onclick: startOllama}, "Start Ollama") : null,
         el("button", {className: installed ? "secondary" : "", onclick: recheckServer}, "Check again")),
      el("div", {id: "server-status", className: "small muted"}),
      advancedServer(),
      el("div", {className: "actions"},
         el("button", {className: "secondary", onclick: stepComputer}, "Back")));
  } else {
    content.push(advancedServer(true));
  }
  setupPage(1, ...content);
}

// LM Studio / llama.cpp instead of Ollama.
function advancedServer(open) {
  const url = el("input", {className: "grow", value: app.setup.base_url || "http://localhost:1234/v1",
                           ariaLabel: "Server address"});
  const result = el("div", {className: "small"});
  const box = el("details", {open: !!open},
    el("summary", {className: "small"}, "I use LM Studio or llama.cpp instead"),
    el("p", {className: "small muted"},
       "Start the server in LM Studio (Developer tab) or run llama-server, then enter its address."),
    el("div", {className: "row"}, url, el("button", {className: "secondary", onclick: async () => {
      result.textContent = "Connecting…";
      try {
        const status = await api("/api/server", {provider: "openai", base_url: url.value.trim()});
        if (!status.running) { result.textContent = status.message; return; }
        app.setup.provider = "openai";
        app.setup.base_url = url.value.trim();
        app.setup.server = status;
        stepModels();
      } catch (error) { result.textContent = error.message; }
    }}, "Connect")),
    result);
  if (open) {
    box.appendChild(el("div", {className: "actions"}, el("button", {className: "secondary",
      onclick: () => { app.setup.provider = "ollama"; stepServer(); }}, "Use Ollama instead")));
  }
  return box;
}

async function startOllama() {
  const line = document.getElementById("server-status");
  line.textContent = "Starting Ollama…";
  const result = await api("/api/start-ollama");
  if (!result.started) { line.textContent = "Couldn't find Ollama. Install it first."; return; }
  for (let i = 0; i < 20; i++) {            // wait up to ~30 seconds
    await new Promise((r) => setTimeout(r, 1500));
    const status = await api("/api/server", {provider: "ollama"});
    if (status.running) { app.system.ollama = status; stepServer(); return; }
  }
  line.textContent = "Ollama didn't start. Try opening it yourself, then press Check again.";
}

async function recheckServer() {
  const line = document.getElementById("server-status");
  line.textContent = "Checking…";
  app.system.ollama = await api("/api/server", {provider: "ollama"});
  if (app.system.ollama.running) stepServer();
  else line.textContent = "Still not reachable. " + (app.system.ollama.message || "");
}

function stepModels() {
  if (app.setup.provider === "openai") return stepModelsOpenAI();
  const status = app.system.ollama;
  const installed = new Set((status.chat_models || []).concat(status.embed_models || [])
                            .map((m) => m.includes(":") ? m : m + ":latest"));
  const has = (name) => installed.has(name.includes(":") ? name : name + ":latest");
  const options = app.system.recommendation.options;
  app.setup.model = app.setup.model || app.system.recommendation.model;
  const embedName = app.system.embed_model.name;

  // Models already downloaded that aren't in our list can be used too.
  const extra = (status.chat_models || []).filter(
    (m) => !options.some((o) => (o.name.includes(":") ? o.name : o.name + ":latest") ===
                               (m.includes(":") ? m : m + ":latest")));

  const choices = el("div");
  let next = null;  // the "continue" button, made below
  const drawChoices = () => {
    clear(choices);
    const all = options.map((o) => ({...o, installed: has(o.name)}))
      .concat(extra.map((m) => ({name: m, about: "already on this computer", installed: true, fits: true})));
    for (const option of all) {
      const radio = el("input", {type: "radio", name: "model", checked: option.name === app.setup.model});
      choices.appendChild(el("label", {
        className: "choice" + (option.name === app.setup.model ? " selected" : ""),
        onclick: () => { app.setup.model = option.name; drawChoices(); },
      }, radio, el("div", {},
        el("strong", {}, option.name),
        option.recommended ? el("span", {className: "badge rec"}, "recommended") : null,
        option.installed ? el("span", {className: "badge"}, "downloaded") : null,
        !option.fits ? el("span", {className: "badge"}, "may be too big") : null,
        el("div", {className: "small muted"},
           (option.size_gb ? `${option.size_gb} GB · ` : "") + option.about))));
    }
    // The button says whether anything still needs downloading.
    if (next) {
      const missing = [app.setup.model, embedName].some((m) => !has(m));
      next.textContent = missing ? "Download and continue" : "Continue";
    }
  };

  const bar = progressBar();
  bar.hidden = true;
  const line = el("div", {className: "small muted"});
  next = el("button", {onclick: async () => {
    const needed = [app.setup.model, embedName].filter((m) => !has(m));
    next.disabled = true;
    for (const model of needed) {
      bar.hidden = false;
      line.textContent = `Downloading ${model}…`;
      try {
        await stream("/api/pull", {model}, (event) => {
          if (event.type === "progress") {
            if (event.total) {
              bar.set(event.done / event.total);
              line.textContent = `Downloading ${model}: ${(event.done / 1e9).toFixed(2)} of ${(event.total / 1e9).toFixed(2)} GB`;
            } else line.textContent = `${model}: ${event.status}`;
          }
        });
      } catch (error) {
        line.textContent = error.message;
        next.disabled = false;
        return;
      }
    }
    app.setup.embed_model = embedName;
    app.system.ollama = await api("/api/server", {provider: "ollama"});
    stepFolder();
  }}, "Download and continue");
  drawChoices();

  setupPage(2,
    el("h1", {}, "Choose a model"),
    el("p", {}, "The model writes the answers. Bigger models answer better but need more memory."),
    choices,
    el("p", {className: "small muted"}, `${embedName} (search model) is downloaded too, if needed.`),
    bar, line,
    el("div", {className: "actions"},
       el("button", {className: "secondary", onclick: stepServer}, "Back"), next));
}

function stepModelsOpenAI() {
  const server = app.setup.server;
  const chat = el("select", {}, server.chat_models.map((m) => el("option", {value: m}, m)));
  const embed = el("select", {}, server.embed_models.map((m) => el("option", {value: m}, m)));
  const problems = [];
  if (!server.chat_models.length) problems.push("No chat model is loaded in the server. Load one, then connect again.");
  if (!server.embed_models.length) problems.push("No embedding model (a name with 'embed') is loaded. Load one, e.g. nomic-embed-text.");
  setupPage(2,
    el("h1", {}, "Choose models"),
    el("p", {}, "Connected to ", el("code", {}, app.setup.base_url), "."),
    server.remote ? notice("warn", "This server is on another computer: your documents will be sent there.") : null,
    problems.map((p) => notice("bad", p)),
    el("label", {}, "Chat model"), chat,
    el("label", {}, "Search (embedding) model"), embed,
    el("div", {className: "actions"},
       el("button", {className: "secondary", onclick: () => { app.setup.provider = "ollama"; stepServer(); }}, "Back"),
       el("button", {disabled: problems.length > 0, onclick: () => {
         app.setup.model = chat.value;
         app.setup.embed_model = embed.value;
         stepFolder();
       }}, "Next")));
}

function stepFolder() {
  const path = el("input", {className: "grow", placeholder: "/path/to/your/documents", ariaLabel: "Folder"});
  const info = el("div", {className: "small"});
  const name = el("input", {className: "grow", placeholder: "my-documents", ariaLabel: "Agent name"});
  const templates = app.system.templates;
  const template = el("select", {}, Object.entries(templates).map(
    ([key, label]) => el("option", {value: key}, label)));
  const create = el("button", {disabled: true}, "Create agent");
  let checked = null;

  async function check(folder) {
    info.textContent = "Checking…";
    try {
      checked = await api("/api/check-folder", {folder});
    } catch (error) { info.textContent = error.message; return; }
    if (!checked.ok) {
      info.className = "small bad";
      info.textContent = checked.problem;
      create.disabled = true;
      return;
    }
    path.value = checked.folder;
    info.className = "small ok";
    info.textContent = `✓ ${checked.files} readable file${checked.files === 1 ? "" : "s"} found.`;
    if (!name.value) name.value = checked.suggested_name;
    create.disabled = false;
  }

  const pick = el("button", {className: "secondary", onclick: async () => {
    info.className = "small muted";
    info.textContent = "A folder window is open (it may be behind this one)…";
    const result = await api("/api/pick-folder");
    if (result.folder) check(result.folder);
    else info.textContent = result.problem || "No folder chosen.";
  }}, "Choose folder…");

  create.addEventListener("click", () => stepIndex({
    folder: checked.folder, name: name.value.trim(), template: template.value,
    model: app.setup.model, embed_model: app.setup.embed_model,
    provider: app.setup.provider, base_url: app.setup.base_url,
  }));

  setupPage(3,
    el("h1", {}, "Your documents"),
    el("p", {}, "Pick the folder the agent should know about. It can only read this folder, ",
       "and it never changes or deletes your files."),
    el("div", {className: "row"}, pick, el("span", {className: "muted small"}, "or type the path:")),
    el("div", {className: "row"}, path,
       el("button", {className: "secondary", onclick: () => check(path.value)}, "Check")),
    info,
    el("label", {}, "Name"), el("div", {className: "row"}, name),
    el("label", {}, "What is it for?"), template,
    el("div", {className: "actions"},
       el("button", {className: "secondary", onclick: stepModels}, "Back"), create));
}

async function stepIndex(request) {
  const bar = progressBar();
  const line = el("div", {className: "small muted"}, "Starting…");
  const result = el("div");
  const finish = el("button", {hidden: true}, "Start chatting");
  setupPage(4, el("h1", {}, "Reading your files"),
            el("p", {}, "This happens once. Later, only new or changed files are read again."),
            bar, line, result, el("div", {className: "actions"}, finish));
  try {
    const done = await stream("/api/agents/create", request, (event) => {
      if (event.type === "progress") {
        bar.set(event.total ? event.done / event.total : 1);
        line.textContent = `${event.done} of ${event.total}: ${event.file}`;
      }
    });
    bar.set(1);
    line.textContent = "✓ " + done.summary;
    line.className = "small ok";
    for (const file of done.empty || []) result.appendChild(notice("warn", `No text found in ${file}.`));
    for (const [file, error] of Object.entries(done.failed || {})) {
      result.appendChild(notice("bad", `Couldn't read ${file}: ${error}`));
    }
    finish.hidden = false;
    finish.addEventListener("click", async () => { await refreshAgents(); openChat(request.name); });
  } catch (error) {
    line.className = "small bad";
    line.textContent = error.message;
    result.appendChild(el("button", {className: "secondary", onclick: stepFolder}, "Back"));
  }
}

// ---------------------------------------------------------------------------
// Chat
// ---------------------------------------------------------------------------

const conversations = {};  // agent name -> list of message elements (kept while the app is open)

// A small "Copy" under a finished answer: copies the answer as it was written
// (markdown and [1] citations included) and says "Copied" for a second.
function copyButton(text) {
  const button = el("button", {type: "button", className: "copy-answer", onclick: async () => {
    let copied = true;
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      copied = copyWithSelection(text);  // no clipboard access, e.g. in an embedded window
    }
    button.textContent = copied ? "Copied" : "Couldn't copy";
    clearTimeout(button.timer);
    button.timer = setTimeout(() => { button.textContent = "Copy"; }, 1000);
  }}, "Copy");
  return button;
}

function copyWithSelection(text) {
  const box = el("textarea", {value: text, readOnly: true, ariaHidden: "true"});
  box.style.position = "fixed";
  box.style.opacity = "0";
  document.body.appendChild(box);
  box.select();
  let copied = false;
  try { copied = document.execCommand("copy"); } catch { copied = false; }
  box.remove();
  return copied;
}

function openChat(name) {
  app.current = name;
  refreshAgents();
  const info = app.agents.find((a) => a.name === name) || {name};
  const messages = el("div", {id: "messages"});
  const status = el("div", {id: "status"});
  const input = el("textarea", {rows: 2, placeholder: `Ask ${name} about your files…`, ariaLabel: "Question"});
  const send = el("button", {type: "submit"}, "Ask");
  const history = conversations[name] = conversations[name] || [];

  if (!history.length) {
    messages.appendChild(el("div", {className: "empty-chat"},
      el("p", {}, `Ask anything about the files in ${info.folder || "this folder"}.`),
      el("p", {className: "small"}, "Answers say which file they come from, like [1]. ",
         "Click a source to see the exact passage.")));
  }
  history.forEach((node) => messages.appendChild(node));

  async function ask(event) {
    event.preventDefault();
    const question = input.value.trim();
    if (!question) return;
    if (!history.length) clear(messages);
    input.value = "";
    send.disabled = true;
    const user = el("div", {className: "msg user"}, question);
    const answer = el("div", {className: "msg bot thinking"}, "Searching your files…");
    history.push(user, answer);
    messages.append(user, answer);
    answer.scrollIntoView({block: "end"});
    let text = "";
    try {
      await stream(`/api/agents/${encodeURIComponent(name)}/ask`, {question}, (e) => {
        if (e.type === "token") {
          text += e.text;
          answer.classList.remove("thinking");
          renderMarkdown(answer, text);
        } else if (e.type === "tool") {
          const tool = el("div", {className: "msg tool"}, `tool: ${e.text} ${e.ok ? "✓" : "✗ denied"}`);
          messages.insertBefore(tool, answer);
          history.splice(history.indexOf(answer), 0, tool);
        } else if (e.type === "done") {
          answer.appendChild(sourcesList(e.sources, e.passages || []));
          if (text.trim()) answer.appendChild(copyButton(text));
        }
        answer.scrollIntoView({block: "end"});
      });
    } catch (error) {
      answer.classList.remove("thinking");
      answer.classList.add("error");
      answer.textContent = "Error: " + error.message;
    } finally {
      send.disabled = false;
      input.focus();
    }
  }

  const form = el("form", {className: "composer", onsubmit: ask}, input, send);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); }
  });

  const head = el("div", {className: "chat-head"},
    el("div", {className: "title"}, el("strong", {}, name), el("small", {}, info.folder || "")),
    el("button", {className: "secondary", title: "Forget this conversation", onclick: async () => {
      await api(`/api/agents/${encodeURIComponent(name)}/reset`);
      conversations[name] = [];
      openChat(name);
    }}, "New topic"),
    el("button", {className: "secondary", title: "Read new and changed files", onclick: () => reindex(name, status)},
       "Update"),
    el("button", {className: "secondary", onclick: () => openSettings(name)}, "Settings"));

  show(head, status, messages, form);
  input.focus();
}

function sourcesList(sources, passages) {
  if (!sources.length) return el("span");
  return el("div", {className: "sources"}, el("div", {}, "Sources:"),
    sources.map((label, i) => {
      const text = passages.filter((p) => p.label === label).map((p) => p.text).join("\n\n…\n\n");
      return text
        ? el("details", {}, el("summary", {}, `[${i + 1}] ${label}`), el("pre", {}, text))
        : el("div", {}, `[${i + 1}] ${label}`);
    }));
}

async function reindex(name, status) {
  status.textContent = "Reading new and changed files…";
  try {
    const done = await stream(`/api/agents/${encodeURIComponent(name)}/update`, {}, (e) => {
      if (e.type === "progress") status.textContent = `Reading ${e.done} of ${e.total}: ${e.file}`;
    });
    status.textContent = "✓ " + done.summary;
    refreshAgents();
  } catch (error) {
    status.textContent = "Update failed: " + error.message;
  }
}

// ---------------------------------------------------------------------------
// Settings
// ---------------------------------------------------------------------------

async function openSettings(name) {
  const path = `/api/agents/${encodeURIComponent(name)}/settings`;
  let settings;
  try { settings = await api(path); } catch (error) { alert(error.message); return; }
  let models = [settings.model];
  try {
    const server = await api("/api/server", {provider: settings.provider, base_url: settings.base_url});
    if (server.running) {
      // "llama3.2" and "llama3.2:latest" are the same model: list it once.
      const full = (m) => (m.includes(":") ? m : m + ":latest");
      const others = server.chat_models.filter((m) => full(m) !== full(settings.model));
      models = [settings.model, ...others];
    }
  } catch (error) { /* keep the current model only */ }

  const fields = {};
  const select = (key, options) => (fields[key] = el("select", {},
    options.map(([value, label]) => el("option", {value, selected: value === settings[key]}, label))));
  const number = (key, step, min, max) => (fields[key] = el("input",
    {type: "number", value: settings[key], step, min, max}));
  const check = (key, label) => el("label", {className: "inline"},
    (fields[key] = el("input", {type: "checkbox", checked: settings[key]})), label);

  const templateOptions = Object.entries(settings.templates);
  const prompt = el("textarea", {rows: 5, value: settings.system_prompt});
  fields.system_prompt = prompt;
  const message = el("div", {className: "small"});
  const confirmName = el("input", {placeholder: name, ariaLabel: "Type the name to confirm"});

  const overlay = el("div", {className: "overlay", onclick: (e) => { if (e.target === overlay) overlay.remove(); }},
    el("div", {className: "card"},
      el("h1", {}, `Settings: ${name}`),
      el("p", {className: "small muted"}, settings.folder),
      el("div", {className: "grid2"},
        el("div", {}, el("label", {}, "Model"), select("model", models.map((m) => [m, m]))),
        el("div", {}, el("label", {}, "Purpose"), select("template", templateOptions))),
      el("label", {}, "Instructions"), prompt,
      el("p", {className: "small muted"}, "Changing the purpose replaces these with that purpose's instructions."),
      el("h2", {}, "Answers"),
      check("rerank", "Re-sort passages with the model before answering (better, a bit slower)"),
      check("keyword_search", "Also search by exact words (names, codes, numbers)"),
      check("tools", "Let the agent search and open files by itself (tools)"),
      el("div", {className: "grid2"},
        el("div", {}, el("label", {}, "Permission"), select("permission", [
          ["read", "Read only (safest)"], ["write", "May create new notes"],
          ["modify", "May add to files (always refused in this app)"]])),
        el("div", {}, el("label", {}, "Passages per question"), number("top_k", 1, 1, 30)),
        el("div", {}, el("label", {}, "Relevance limit (higher finds more)"), number("max_distance", 0.05, 0, 2)),
        el("div", {}, el("label", {}, "Creativity (temperature)"), number("temperature", 0.1, 0, 2)),
        el("div", {}, el("label", {}, "Context window (tokens)"), number("context_window", 1024, 1024))),
      message,
      el("div", {className: "actions"},
        el("button", {className: "secondary", onclick: () => overlay.remove()}, "Cancel"),
        el("button", {onclick: async () => {
          const changes = {};
          for (const [key, field] of Object.entries(fields)) {
            let value = field.type === "checkbox" ? field.checked
              : field.type === "number" ? Number(field.value) : field.value;
            if (value !== settings[key]) changes[key] = value;
          }
          if (changes.template && !("system_prompt" in changes)) delete changes.system_prompt;
          if ("system_prompt" in changes && !changes.template) changes.template = "custom";
          try {
            await api(path, {changes});
            overlay.remove();
            openChat(name);
          } catch (error) { message.className = "small bad"; message.textContent = error.message; }
        }}, "Save")),
      el("h2", {className: "bad"}, "Delete this agent"),
      el("p", {className: "small"}, "Removes its settings and search index. Your files are not touched. ",
         "Type the name to confirm:"),
      el("div", {className: "row"}, confirmName, el("button", {className: "danger", onclick: async () => {
        try {
          await api(`/api/agents/${encodeURIComponent(name)}/delete`, {confirm: confirmName.value});
          overlay.remove();
          delete conversations[name];
          const agents = await refreshAgents();
          if (agents.length) openChat(agents[0].name); else startSetup(true);
        } catch (error) { message.className = "small bad"; message.textContent = error.message; }
      }}, "Delete"))));
  document.body.appendChild(overlay);
}

// ---------------------------------------------------------------------------
// This computer
// ---------------------------------------------------------------------------

async function showSystem() {
  app.current = null;
  refreshAgents();
  show(el("div", {className: "page"}, el("div", {className: "card"}, el("p", {className: "muted"}, "Checking…"))));
  const system = app.system = await api("/api/system");
  const {specs, recommendation, ollama} = system;
  show(el("div", {className: "page"}, el("div", {className: "card"},
    el("h1", {}, "This computer"),
    el("table", {className: "specs"},
      el("tr", {}, el("td", {}, "System"), el("td", {}, specs.system_label)),
      el("tr", {}, el("td", {}, "Processor"), el("td", {}, `${specs.cpu} (${specs.cpu_cores} cores)`)),
      el("tr", {}, el("td", {}, "Memory"), el("td", {}, gb(specs.memory_gb))),
      el("tr", {}, el("td", {}, "Graphics"), el("td", {}, specs.gpu || "none found")),
      el("tr", {}, el("td", {}, "Free disk space"), el("td", {}, gb(specs.disk_free_gb))),
      el("tr", {}, el("td", {}, "Ollama"), el("td", {className: ollama.running ? "ok" : "bad"},
        ollama.running ? "running" : ollama.installed ? "installed, not running" : "not installed")),
      el("tr", {}, el("td", {}, "Models"), el("td", {},
        ollama.running ? [...ollama.chat_models, ...ollama.embed_models].join(", ") || "none" : "—")),
      el("tr", {}, el("td", {}, "Best model for it"), el("td", {}, recommendation.model))),
    recommendation.warnings.map((w) => notice("warn", w)),
    el("div", {className: "actions"},
       el("button", {className: "secondary", onclick: () => startSetup(true)}, "Run setup again")))));
}

// ---------------------------------------------------------------------------
// Keyboard shortcuts
// ---------------------------------------------------------------------------

// Esc closes the open dialog; Ctrl+K (Cmd+K on a Mac) moves to the question box.
// Every other key is left alone, so typing works as before.
document.addEventListener("keydown", (e) => {
  if (e.isComposing) return;
  const overlays = document.querySelectorAll(".overlay");
  if (e.key === "Escape") {
    if (overlays.length) { e.preventDefault(); overlays[overlays.length - 1].remove(); }
    return;
  }
  const wantsQuestionBox = (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey
    && e.key.toLowerCase() === "k";
  const questionBox = document.querySelector(".composer textarea");
  // Without a chat on screen, or behind a dialog, the browser keeps its own Ctrl+K.
  if (wantsQuestionBox && questionBox && !overlays.length) {
    e.preventDefault();
    questionBox.focus();
  }
});

boot();
