const login = document.getElementById("login");
const loginStatus = document.getElementById("login-status");
const password = document.getElementById("password");
const operator = document.getElementById("operator");
const result = document.getElementById("result");
const list = document.getElementById("operator-providers");
const routingMode = document.getElementById("routing-mode");
const routingHelp = document.getElementById("routing-help");
let token = "";
const accessOptions = [
  ["owner", "Только мой ARGUS", "Вызовы принимает доверенный ARGUS."],
  ["hub", "Сервисы моего хаба", "Доступ у ARGUS и разрешённых сервисов хаба. ARGUS получает приоритет."],
  ["public", "Публичный каталог", "Разрешены платные вызовы через ModelMarket. Для ARGUS действует доверенный доступ."],
];

function node(tag, value, className) {
  const element = document.createElement(tag);
  if (value) element.textContent = value;
  if (className) element.className = className;
  return element;
}

async function api(url, method = "GET", data) {
  const headers = { Authorization: "Bearer " + token, Accept: "application/json" };
  if (data) headers["Content-Type"] = "application/json";
  const response = await fetch(url, {
    method, headers, body: data ? JSON.stringify(data) : undefined, cache: "no-store",
    redirect: "error", signal: AbortSignal.timeout(8000),
  });
  if (response.status === 401) throw new Error("Проверьте пароль.");
  if (!response.ok) throw new Error("Операция сейчас недоступна.");
  return response.json();
}

function render(providers, mode) {
  routingMode.value = mode;
  routingHelp.textContent = mode === "manual"
    ? "Приоритет 1 — пробовать первым. Без номера — после устройств с приоритетом."
    : "ARGUS выбирает из доверенных GPU по пригодности модели, скорости и истории ответов.";
  list.replaceChildren();
  for (const provider of providers) {
    const card = node("article", "", "card trust");
    const header = node("div", "", "card-head");
    const name = node("div");
    name.append(node("h3", provider.gpu || provider.name), node("div", provider.id, "sub"));
    const online = provider.status !== "offline";
    const available = provider.status === "serving" || provider.status === "idle" || provider.status === "online";
    header.append(name, node("span", online ? (available ? "В сети" : "На паузе") : "Не в сети",
      "pill " + (available ? "serving" : (online ? "paused" : "idle"))));
    const details = node("div", "", "kv");
    details.append(node("div", "Система"), node("div", provider.os || "—"),
      node("div", "Доверие"), node("div", provider.trusted ? "Доверенный GPU" : "Требуется подтверждение"));
    const models = node("div", "", "models");
    for (const model of provider.models) models.append(node("span", model.id, model.loaded ? "m on" : "m"));
    const actions = node("div", "", "action-row");
    const access = node("div", "", "gpu-access");
    const select = node("select");
    select.id = "access-" + provider.id;
    const label = node("label", "Кто может использовать");
    label.htmlFor = select.id;
    const note = node("p", "", "note");
    note.id = "access-help-" + provider.id;
    select.setAttribute("aria-describedby", note.id);
    for (const [value, text] of accessOptions) {
      const option = node("option", text);
      option.value = value;
      select.append(option);
    }
    select.value = provider.access;
    note.textContent = accessOptions.find(([value]) => value === provider.access)?.[2] ?? "";
    select.addEventListener("change", async () => {
      select.disabled = true;
      try {
        await api("/v1/operator/providers/" + encodeURIComponent(provider.id) + "/access", "PUT",
          { access: select.value });
        await refresh();
        result.textContent = "Доступ к GPU обновлён.";
      } catch (error) {
        select.value = provider.access;
        result.textContent = error.message;
      } finally { select.disabled = false; }
    });
    access.append(label, select, note);
    const toggle = node("button", provider.trusted ? "Отозвать доверие" : "Доверять этому GPU", "small-action");
    toggle.type = "button";
    toggle.addEventListener("click", async () => {
      toggle.disabled = true;
      try {
        await api("/v1/operator/providers/" + encodeURIComponent(provider.id) + "/trust", "PUT",
          { trusted: !provider.trusted });
        await refresh();
        result.textContent = provider.trusted ? "Доверие отозвано." : "Поставщик добавлен в доверенные.";
      } catch (error) {
        result.textContent = error.message;
      } finally { toggle.disabled = false; }
    });
    actions.append(toggle);
    if (provider.trusted && mode === "manual") {
      const priority = node("form", "", "priority");
      const input = node("input");
      input.type = "number";
      input.min = "1";
      input.max = "999";
      input.placeholder = "—";
      input.id = "priority-" + provider.id;
      input.value = provider.priority ?? "";
      const label = node("label", "Приоритет");
      label.htmlFor = input.id;
      const save = node("button", "Сохранить", "small-action");
      save.type = "submit";
      priority.append(label, input, save);
      priority.addEventListener("submit", async (event) => {
        event.preventDefault();
        save.disabled = true;
        try {
          await api("/v1/operator/providers/" + encodeURIComponent(provider.id) + "/priority", "PUT",
            { priority: input.value ? input.valueAsNumber : null });
          await refresh();
          result.textContent = "Приоритет сохранён.";
        } catch (error) {
          result.textContent = error.message;
        } finally { save.disabled = false; }
      });
      actions.append(priority);
    }
    card.append(header, details, models, access, actions);
    list.append(card);
  }
  if (!providers.length) list.append(node("div", "Подключённых поставщиков пока нет.", "empty"));
}

async function refresh() {
  const { providers, mode } = await api("/v1/operator/providers");
  render(providers, mode);
}

routingMode.addEventListener("change", async () => {
  routingMode.disabled = true;
  try {
    await api("/v1/operator/routing", "PUT", { mode: routingMode.value });
    await refresh();
    result.textContent = "Режим выбора сохранён.";
  } catch (error) {
    result.textContent = error.message;
    await refresh().catch(() => undefined);
  } finally { routingMode.disabled = false; }
});

login.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = login.querySelector("button");
  button.disabled = true;
  token = password.value;
  password.value = "";
  loginStatus.textContent = "";
  try {
    await refresh();
    login.hidden = true;
    operator.hidden = false;
    document.dispatchEvent(new Event("dynamis:login"));
  } catch (error) {
    token = "";
    loginStatus.textContent = error.message;
  } finally { button.disabled = false; }
});

document.getElementById("refresh").addEventListener("click", async () => {
  result.textContent = "";
  try { await refresh(); } catch (error) { result.textContent = error.message; }
});
