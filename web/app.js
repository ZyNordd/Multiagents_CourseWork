"use strict";
const byId = id => document.getElementById(id);
const modes = [...document.querySelectorAll('input[name="mode"]')];
let config;
let session = null;
let busy = false;
let liveDraft = null;
const mode = () => modes.find(input => input.checked).value;

function status(message, error = false) {
  byId("status").textContent = message;
  byId("status").classList.toggle("error", error);
}

function switchMode() {
  const demo = mode() === "demo";
  byId("settings").hidden = demo;
  byId("source").value = demo ? config.sample : liveDraft?.source ?? config.live_sample;
  byId("context").value = demo ? config.context : liveDraft?.context ?? config.live_context;
  byId("source").readOnly = byId("context").readOnly = demo;
  byId("mode-note").textContent = demo
    ? "Пример find_setting работает локально, без ключа и подключения к модели."
    : "Автор передаёт функцию и пояснения выбранной модели.";
  status("");
}

function controls() {
  byId("inputs").disabled = busy;
  modes.forEach(input => input.disabled = busy || !!session);
  byId("run").disabled = busy || !!session;
  byId("source").readOnly = byId("context").readOnly = !!session || mode() === "demo";
  byId("model").readOnly = !!session;
  byId("reply-form").querySelectorAll("button,input").forEach(el => el.disabled = busy);
  byId("reset").disabled = busy;
}

function extraDetails(details, label, content) {
  const summary = document.createElement("summary");
  summary.textContent = label;
  const pre = document.createElement("pre");
  pre.textContent = content;
  details.append(summary, pre);
}

function render() {
  const events = session?.events || [];
  byId("event-count").textContent = String(events.length);
  byId("empty").hidden = !!events.length;
  byId("events").replaceChildren(...events.map(event => {
    const row = document.createElement("li");
    const route = document.createElement("strong");
    route.textContent = event.sender + " → " + event.recipient;
    const message = document.createElement("p");
    message.textContent = event.message;
    row.append(route, message);
    const data = Object.entries(event).filter(([k]) => !["sender", "recipient", "message"].includes(k));
    if (data.length) {
      const labels = {source: "Исходник", context: "Контекст", code: "Черновик", model: "Автор", checks: "Проверки"};
      const details = document.createElement("details");
      const content = data.map(([k,v]) => labels[k] + "\n" + (typeof v === "string" ? v :
        Object.entries(v).map(([name, ok]) => (ok ? "✓ " : "× ") + name).join("\n"))).join("\n\n");
      extraDetails(details, event.checks ? "Результат инструмента" : "Подробности", content);
      row.append(details);
    }
    return row;
  }));
  byId("download").hidden = byId("reset").hidden = !session;
  byId("result").hidden = session?.state !== "done";
  byId("continuation").hidden = session?.state !== "waiting";
  byId("question").textContent = session?.question || "";
  byId("code-out").textContent = session?.result || "";
  byId("suggestions").hidden = mode() !== "demo";
  byId("copy").textContent = "Скопировать";
}

async function submit(data) {
  if (busy) return;
  busy = true;
  controls();
  status(mode() === "demo" ? "Выполняется разбор…" : "Ожидаем ответ модели…");
  try {
    if (mode() === "live" && byId("key").value) data.key = byId("key").value;
    const response = await fetch("/api/run", {method:"POST", redirect:"error",
      headers:{"Content-Type":"application/json"}, body:JSON.stringify(data)});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Запрос не выполнен.");
    session = result;
    byId("reply").value = "";
    render();
    status(session.state === "rejected" ? session.events.at(-1).message : "", session.state === "rejected");
  } catch (error) {
    status(error.message, true);
  } finally {
    busy = false;
    controls();
    if (session?.state === "waiting") byId("reply").focus();
    if (session?.state === "done") byId("result").scrollIntoView({block:"nearest"});
  }
}

modes.forEach(input => input.addEventListener("change", () => {
  if (mode() === "demo") liveDraft = {source:byId("source").value, context:byId("context").value};
  switchMode();
}));
byId("input-form").addEventListener("submit", event => {
  event.preventDefault();
  submit({mode:mode(), source:byId("source").value, context:byId("context").value, model:byId("model").value});
});
byId("reply-form").addEventListener("submit", event => {
  event.preventDefault();
  submit({session_id:session.session_id, turn:session.answers.length, reply:byId("reply").value});
});
for (const value of ["Строки", "Целые числа", "Логические значения"]) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = value;
  button.addEventListener("click", () => { byId("reply").value = value; byId("reply-form").requestSubmit(); });
  byId("suggestions").append(button);
}
byId("reset").addEventListener("click", () => {
  session = null;
  byId("reply").value = "";
  render(); controls(); status("");
  byId("source").focus();
});
byId("copy").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(session.result);
    byId("copy").textContent = "Скопировано";
  } catch {
    const range = document.createRange();
    range.selectNodeContents(byId("code-out"));
    getSelection().removeAllRanges(); getSelection().addRange(range);
    status("Код выделен. Нажмите Ctrl+C для копирования.");
  }
});
byId("download").addEventListener("click", () => {
  const {session_id, ...log} = session;
  const url = URL.createObjectURL(new Blob([JSON.stringify(log, null, 2)], {type:"application/json"}));
  const link = document.createElement("a");
  link.href = url; link.download = "session.json"; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
async function init() {
  try {
    const response = await fetch("/api/config");
    if (!response.ok) throw new Error();
    config = await response.json();
    byId("model").value = config.model;
    byId("key-note").hidden = !config.has_key;
    if (config.has_key) modes.find(input => input.value === "live").checked = true;
    switchMode(); render(); controls();
  } catch {
    status("Не удалось подключиться к локальному серверу. Проверьте запуск и обновите страницу.", true);
  }
}
const keyHelp = byId("key-help");
const keyTip = byId("key-tip");
keyHelp.addEventListener("pointerenter", () => { keyTip.hidden = false; });
keyHelp.parentElement.addEventListener("pointerleave", () => {
  if (document.activeElement !== keyHelp) keyTip.hidden = true;
});
keyHelp.addEventListener("focus", () => { keyTip.hidden = false; });
keyHelp.addEventListener("click", () => { keyTip.hidden = false; });
keyHelp.addEventListener("blur", () => { keyTip.hidden = true; });
document.addEventListener("keydown", event => {
  if (event.key === "Escape") keyTip.hidden = true;
});
function clearKey() {
  byId("key").value = "";
  byId("forget-key").disabled = true;
}
byId("key").addEventListener("input", () => {
  byId("forget-key").disabled = !byId("key").value;
});
byId("forget-key").addEventListener("click", () => {
  clearKey();
  byId("key").focus();
});
window.addEventListener("pagehide", clearKey);
init();
