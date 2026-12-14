// Models in our store: inspect a Hugging Face repository, approve files, watch the download, place and withdraw.
// Shares `token` and `node` with admin.js (classic scripts share one global scope); shown after the operator logs in.
const modelsSection = document.getElementById("models");
const modelsResult = document.getElementById("models-result");
const storeScope = document.getElementById("store-scope");
const inspectForm = document.getElementById("inspect-form");
const candidateBox = document.getElementById("candidate");
const storeModels = document.getElementById("store-models");
const placementList = document.getElementById("placements");
let overview = null;

async function storeApi(url, method = "GET", data, timeout = 15000) {
  const headers = { Authorization: "Bearer " + token, Accept: "application/json" };
  if (data) headers["Content-Type"] = "application/json";
  const response = await fetch(url, {
    method, headers, body: data ? JSON.stringify(data) : undefined, cache: "no-store",
    redirect: "error", signal: AbortSignal.timeout(timeout),
  });
  const body = await response.json().catch(() => ({}));
  if (response.status === 401) throw new Error("Проверьте пароль.");
  if (!response.ok) {
    const detail = typeof body.detail === "string" ? body.detail.replace(/^store: /, "") : "";
    throw new Error(detail ? "Хранилище ответило: " + detail : "Операция сейчас недоступна.");
  }
  return body;
}

const gb = (bytes) => bytes >= 1e9 ? (bytes / 1e9).toFixed(1) + " ГБ"
  : bytes >= 1e6 ? Math.round(bytes / 1e6) + " МБ" : bytes > 0 ? Math.max(1, Math.round(bytes / 1e3)) + " КБ" : "0 МБ";
const mbps = (bytesPerSec) => (bytesPerSec / 1e6).toFixed(bytesPerSec >= 1e7 ? 0 : 1) + " МБ/с";
const left = (seconds) => seconds >= 3600 ? `~${Math.floor(seconds / 3600)} ч ${Math.round(seconds % 3600 / 60)} мин`
  : seconds >= 60 ? `~${Math.round(seconds / 60)} мин` : "меньше минуты";
const short = (text, n = 12) => (text || "").slice(0, n);
const when = (seconds) => new Date(seconds * 1000).toLocaleString("ru-RU", { dateStyle: "short", timeStyle: "short" });
const statusText = {
  sent: "Отправлено", downloading: "Скачивает", verifying: "Проверяет", loading: "Загружает в движок",
  ready: "Готово", failed: "Ошибка", removed: "Снято",
};

const verdictText = { allowed: "Продавать можно", not_allowed: "Продавать нельзя", unclear: "Неясно" };
const verdictPill = { allowed: "serving", not_allowed: "paused", unclear: "idle" };
const decisionText = { sell: "Продавать на рынке", internal: "Только внутри хаба", blocked: "Не размещать" };

function decisionSelect(value, label) {
  const select = node("select");
  select.setAttribute("aria-label", label);
  for (const [v, text] of Object.entries(decisionText)) {
    const o = node("option", text);
    o.value = v;
    select.append(o);
  }
  select.value = value;
  return select;
}

function renderReview(box, review) {
  box.replaceChildren();
  const head = node("div", "", "review-head");
  head.append(node("span", verdictText[review.verdict] || review.verdict, "pill " + (verdictPill[review.verdict] || "idle")));
  const a = review.analysis;
  head.append(node("span", a ? `Вывод: ${a.model} (${a.baseUrl.replace(/^https:\/\//, "")}), ${a.seconds} с. Это совет, решаете вы.`
    : "Вывод по правилам: анализатор выключен или не ответил.", "sub"));
  box.append(head);
  const list = node("ul", "", "reasons");
  for (const r of [...(review.rules?.reasons || []).map((x) => "Правила: " + x), ...(a?.reasons || [])]) list.append(node("li", r));
  box.append(list);
  for (const q of a?.quotes || []) box.append(node("blockquote", q));
  if (a?.conditions?.length) box.append(node("p", "Условия: " + a.conditions.join("; "), "note"));
  if (review.analysisError) box.append(node("p", "Анализатор: " + review.analysisError, "note"));
  if (!review.licence?.id || review.licence.id === "unknown") box.append(node("p", "В карточке модели лицензия не указана.", "note"));
}

function eligible(providers) {
  return providers.filter((p) => (overview.scope === "open" || p.inEcosystem) && p.acceptsPlacements && p.isolation);
}

function renderScope() {
  const s = overview.store;
  const inside = overview.providers.filter((p) => p.inEcosystem).length;
  storeScope.replaceChildren(
    node("span", `Занято ${s.usedGb ?? "—"} из ${s.quotaGb ?? "—"} ГБ · свободно на диске ${s.freeGb ?? "—"} ГБ. `),
    node("span", overview.scope === "open"
      ? "Размещения открыты для всех поставщиков, разрешивших их."
      : `Размещения — только внутри экосистемы хаба: доверенные GPU этого релея (сейчас в сети: ${inside}).`));
}

function renderModels() {
  storeModels.replaceChildren();
  const targets = eligible(overview.providers);
  for (const model of overview.models) {
    const card = node("article", "", "card");
    const head = node("div", "", "card-head");
    const title = node("div");
    title.append(node("h3", model.id), node("div", model.contentDigest, "sub"));
    head.append(title, node("span", model.kind === "embed" ? "Эмбеддинги" : "Чат", "pill serving"));
    const kv = node("div", "", "kv");
    const source = node("a", `${model.source.repo} @ ${short(model.source.commit)}`);
    source.href = `https://huggingface.co/${model.source.repo}/tree/${model.source.commit}`;
    source.rel = "noreferrer";
    const sourceCell = node("div");
    sourceCell.append(source);
    kv.append(node("div", "Размер"), node("div", gb(model.size)), node("div", "Лицензия"),
      node("div", model.license.id), node("div", "Источник"), sourceCell,
      node("div", "Одобрено"), node("div", model.approval ? model.approval.approvedAt.replace("T", " ").replace("Z", " UTC") : "до одобрений"),
      node("div", "Структура"), node("div", model.structure === false ? "не проверялась (до проверок)" : "GGUF проверен"),
      node("div", "Подпись владельца"), node("div", model.status === "signed"
        ? "есть (" + model.ownerSignature.keyId + ", " + String(model.ownerSignature.signedAt || "").replace("T", " ").replace("Z", " UTC") + ")"
        : "ждёт подписи: размещений нет, пока владелец не выполнит dynamis-store sign на своём компьютере"));
    const pol = model.policy || {};
    const policyRow = node("div", "", "policy-row");
    const polSelect = decisionSelect(pol.decision || "blocked", "Решение о продаже " + model.id);
    polSelect.addEventListener("change", async () => {
      polSelect.disabled = true;
      try {
        await storeApi(`/v1/operator/store/models/${encodeURIComponent(model.id)}/policy`, "PUT", { decision: polSelect.value });
        modelsResult.textContent = `${model.id}: ${decisionText[polSelect.value]}.`;
        await refreshModels();
      } catch (error) { modelsResult.textContent = error.message; polSelect.value = pol.decision; }
      finally { polSelect.disabled = false; }
    });
    policyRow.append(node("span", `Лицензия: ${verdictText[pol.verdict] || "—"}`, "pill " + (verdictPill[pol.verdict] || "idle")),
      polSelect, node("span", pol.decidedBy ? `${pol.decidedBy}, ${String(pol.decidedAt || "").replace("T", " ").replace("Z", " UTC")}` : "", "sub"));
    const actions = node("div", "", "action-row");
    const select = node("select");
    select.setAttribute("aria-label", "GPU для размещения " + model.id);
    for (const p of targets) {
      const option = node("option", `${p.gpu || p.name} · свободно ${p.vramFreeGb.toFixed(1)} ГБ`);
      option.value = p.id;
      select.append(option);
    }
    const place = node("button", "Разместить", "small-action");
    place.type = "button";
    place.disabled = !targets.length;
    if (!targets.length) select.append(node("option", "Нет подходящих GPU"));
    place.addEventListener("click", async () => {
      place.disabled = true;
      try {
        await storeApi("/v1/placements", "POST", { model: model.id, provider: select.value });
        modelsResult.textContent = `Модель ${model.id} отправлена на размещение.`;
        await refreshModels();
      } catch (error) {
        modelsResult.textContent = error.message;
      } finally { place.disabled = false; }
    });
    const remove = node("button", "Удалить из хранилища", "small-action danger");
    remove.type = "button";
    remove.addEventListener("click", async () => {
      if (!confirm(`Удалить ${model.id} из хранилища? Уже размещённые копии у поставщиков останутся, пока вы их не снимете.`)) return;
      remove.disabled = true;
      try {
        await storeApi("/v1/operator/store/models/" + encodeURIComponent(model.id), "DELETE");
        modelsResult.textContent = `Модель ${model.id} удалена из хранилища.`;
        await refreshModels();
      } catch (error) {
        modelsResult.textContent = error.message;
        remove.disabled = false;
      }
    });
    actions.append(select, place, remove);
    if (pol.decision === "blocked") { place.disabled = true; select.disabled = true; }
    card.append(head, kv, policyRow, actions);
    storeModels.append(card);
  }
  if (!overview.models.length) storeModels.append(node("div", "В хранилище пока нет моделей.", "empty"));
}

function renderPlacements() {
  placementList.replaceChildren();
  const names = Object.fromEntries(overview.providers.map((p) => [p.id, p.gpu || p.name]));
  for (const pl of overview.placements.filter((p) => p.status !== "removed")) {
    const row = node("div", "", "placement");
    const what = node("div");
    what.append(node("strong", pl.model), node("div", `${names[pl.provider] || pl.provider} · ${when(pl.createdAt)}`, "sub"));
    if (pl.status === "downloading" && typeof pl.progress === "number") {
      const bar = node("progress");
      bar.max = pl.size || 1;
      bar.value = Math.min(pl.progress, bar.max);
      bar.setAttribute("aria-label", "Скачано");
      const parts = [pl.size ? `${gb(pl.progress)} из ${gb(pl.size)}` : gb(pl.progress)];
      if (typeof pl.bytesPerSec === "number") parts.push(pl.bytesPerSec > 0 ? `${mbps(pl.bytesPerSec)}` : "стоит");
      if (typeof pl.etaSec === "number") parts.push("осталось " + left(pl.etaSec));
      what.append(bar, node("div", parts.join(" · "), "sub"));
    } else if (pl.status === "failed" && pl.error) {
      what.append(node("div", pl.error, "sub"));
    }
    const pill = node("span", statusText[pl.status] || pl.status,
      "pill " + (pl.status === "ready" ? "serving" : pl.status === "failed" ? "paused" : "idle"));
    const withdraw = node("button", "Снять", "small-action");
    withdraw.type = "button";
    withdraw.addEventListener("click", async () => {
      withdraw.disabled = true;
      try {
        await storeApi("/v1/placements/" + encodeURIComponent(pl.id), "DELETE");
        await refreshModels();
      } catch (error) {
        modelsResult.textContent = error.message;
        withdraw.disabled = false;
      }
    });
    row.append(what, pill, withdraw);
    placementList.append(row);
  }
  if (!placementList.children.length) placementList.append(node("div", "Размещений нет.", "empty"));
}

function renderCandidate(cand) {
  candidateBox.replaceChildren();
  const card = node("article", "", "card candidate");
  const head = node("div", "", "card-head");
  const title = node("div");
  const link = node("a", `${cand.repo} @ ${short(cand.commit)}`);
  link.href = cand.url;
  link.rel = "noreferrer";
  const h = node("h3");
  h.append(link);
  title.append(h, node("div", `Проверено ${when(cand.inspectedAt)}. Скачается ровно этот коммит.`, "sub"));
  const pills = node("div", "", "pills");
  pills.append(node("span", "Лицензия: " + cand.license.id, "pill idle"));
  if (cand.gated) pills.append(node("span", "Закрытая модель", "pill paused"));
  head.append(title, pills);
  const reviewBox = node("div", "", "review");
  reviewBox.append(node("p", "Проверяю лицензию: правила и анализатор…", "note"));

  const form = node("form", "", "approve");
  const weights = cand.files.filter((f) => f.role === "weights");
  const extras = cand.files.filter((f) => f.role === "extra");
  const refused = cand.files.filter((f) => f.role === "refused");
  const inside = cand.providers.filter((p) => cand.scope === "open" || p.inEcosystem);
  const wset = node("fieldset", "", "files");
  wset.append(node("legend", "Веса — выберите один файл"));
  weights.forEach((f, i) => {
    const fits = inside.filter((p) => p.vramFreeGb >= f.needGb).length;
    const label = node("label", "", "file");
    const input = node("input");
    input.type = "radio";
    input.name = "weights";
    input.value = f.path;
    input.required = true;
    if (i === 0 && weights.length === 1) input.checked = true;
    const text = node("span");
    const fit = inside.length ? `помещается на ${fits} из ${inside.length} GPU экосистемы в сети`
      : "GPU экосистемы сейчас не в сети";
    text.append(node("span", f.path, "path"),
      node("span", `${gb(f.size)} · нужно ~${f.needGb} ГБ видеопамяти · ${fit}`, "sub"));
    label.append(input, text);
    wset.append(label);
  });
  if (!weights.length) wset.append(node("p", "В репозитории нет файлов GGUF или safetensors: такую модель хранилище не примет.", "note"));
  form.append(wset);
  if (extras.length) {
    const eset = node("fieldset", "", "files");
    eset.append(node("legend", "Дополнительные файлы"));
    for (const f of extras) {
      const label = node("label", "", "file");
      const input = node("input");
      input.type = "checkbox";
      input.name = "extra";
      input.value = f.path;
      input.checked = /^(LICENSE|NOTICE)/.test(f.path);
      const text = node("span");
      text.append(node("span", f.path, "path"), node("span", gb(f.size), "sub"));
      label.append(input, text);
      eset.append(label);
    }
    form.append(eset);
  }
  if (refused.length) {
    form.append(node("p", `Не храним (pickle исполняет код при загрузке): ${refused.map((f) => f.path).join(", ")}.`, "note"));
  }
  const fields = node("div", "", "fields");
  const nameLabel = node("label", "Имя в хранилище");
  const name = node("input");
  name.id = "model-name";
  name.required = true;
  name.pattern = "[a-z0-9][a-z0-9._-]{0,63}";
  name.title = "строчные латинские буквы, цифры, точка, дефис и подчёркивание";
  nameLabel.htmlFor = name.id;
  const kindLabel = node("label", "Назначение");
  const kind = node("select");
  kind.id = "model-kind";
  kindLabel.htmlFor = kind.id;
  for (const [value, text] of [["chat", "Чат"], ["embed", "Эмбеддинги"]]) {
    const o = node("option", text);
    o.value = value;
    kind.append(o);
  }
  const decisionLabel = node("label", "Продажа ответов");
  const decision = decisionSelect("blocked", "Решение о продаже");
  decision.id = "model-decision";
  decisionLabel.htmlFor = decision.id;
  fields.append(nameLabel, name, kindLabel, kind, decisionLabel, decision);
  form.append(fields);
  const suggest = () => {
    const chosen = form.querySelector("input[name=weights]:checked");
    if (chosen && !name.dataset.touched) name.value = chosen.value.split("/").pop().replace(/\.(gguf|safetensors)$/i, "").toLowerCase().replace(/[^a-z0-9._-]/g, "-").slice(0, 64);
  };
  form.addEventListener("change", (e) => { if (e.target.name === "weights") suggest(); });
  name.addEventListener("input", () => { name.dataset.touched = "1"; });
  suggest();

  const consent = node("label", "", "consent");
  const agree = node("input");
  agree.type = "checkbox";
  agree.required = true;
  const consentText = node("span", `Я прочитал лицензию «${cand.license.name || cand.license.id}» и принимаю её. `);
  if (cand.license.link) {
    const l = node("a", "Текст лицензии");
    l.href = cand.license.link;
    l.rel = "noreferrer";
    consentText.append(l);
  }
  consent.append(agree, consentText);
  form.append(consent);
  if (cand.gated) form.append(node("p", "Закрытую модель хранилище скачает, только если у его аккаунта Hugging Face приняты условия и задан токен.", "note"));
  const approve = node("button", "Одобрить и скачать", "cta primary");
  approve.type = "submit";
  approve.disabled = !weights.length;
  const progress = node("div", "", "progress-box");
  form.append(approve, progress);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const chosen = form.querySelector("input[name=weights]:checked");
    const files = [chosen.value, ...[...form.querySelectorAll("input[name=extra]:checked")].map((i) => i.value)];
    approve.disabled = true;
    try {
      const job = await storeApi(`/v1/operator/store/candidates/${encodeURIComponent(cand.id)}/approve`, "POST",
        { files, name: name.value, kind: kind.value, accept_license: cand.license.id, decision: decision.value });
      await watch(job.job, progress);
    } catch (error) {
      progress.replaceChildren(node("p", error.message, "status-text"));
      approve.disabled = false;
    }
  });
  card.append(head, reviewBox, form);
  candidateBox.append(card);
  storeApi(`/v1/operator/store/candidates/${encodeURIComponent(cand.id)}/licence`, "POST", undefined, 90000)
    .then((review) => { renderReview(reviewBox, review); decision.value = review.verdict === "allowed" ? "sell" : "blocked"; })
    .catch((error) => reviewBox.replaceChildren(node("p", "Проверка лицензии не удалась: " + error.message, "status-text")));
}

async function watch(job, box) {
  const bar = node("progress");
  bar.max = 1;
  bar.value = 0;
  const label = node("p", "В очереди…", "note");
  box.replaceChildren(bar, label);
  for (;;) {
    const state = await storeApi("/v1/operator/store/pulls/" + encodeURIComponent(job));
    if (state.total) { bar.max = state.total; bar.value = state.done || 0; }
    if (state.status === "ready") {
      label.textContent = `Готово: ${state.model} в хранилище, файлы сверены с Hugging Face и подписаны.`;
      await refreshModels();
      return;
    }
    if (state.status === "failed") { label.textContent = "Не принято: " + state.error; return; }
    label.textContent = state.status === "downloading" ? `Скачивание: ${gb(state.done || 0)} из ${gb(state.total || 0)}`
      : state.status === "checking" ? "Проверяю структуру GGUF…" : "Читаю карточку модели…";
    await new Promise((resolve) => setTimeout(resolve, 1500));
  }
}

let placementTimer = 0;

async function refreshModels() {
  overview = await storeApi("/v1/operator/store");
  renderScope();
  renderModels();
  renderPlacements();
  // While a placement is on its way, its progress refreshes by itself.
  clearTimeout(placementTimer);
  if (overview.placements.some((p) => ["sent", "downloading", "verifying", "loading"].includes(p.status))) {
    placementTimer = setTimeout(() => refreshModels().catch(() => {}), 5000);
  }
}

inspectForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = inspectForm.querySelector("button");
  button.disabled = true;
  modelsResult.textContent = "";
  candidateBox.replaceChildren(node("p", "Читаю карточку и список файлов на Hugging Face…", "note"));
  try {
    const repo = document.getElementById("repo").value.trim().replace(/^https:\/\/huggingface\.co\//, "").replace(/\/(tree|blob)\/.*$/, "");
    const cand = await storeApi("/v1/operator/store/inspect", "POST",
      { repo, revision: document.getElementById("revision").value.trim() || "main" }, 70000);
    renderCandidate(cand);
  } catch (error) {
    candidateBox.replaceChildren(node("p", error.message, "status-text"));
  } finally { button.disabled = false; }
});

document.getElementById("models-refresh").addEventListener("click", async () => {
  modelsResult.textContent = "";
  try { await refreshModels(); } catch (error) { modelsResult.textContent = error.message; }
});

document.addEventListener("dynamis:login", async () => {
  modelsSection.hidden = false;
  try { await refreshModels(); } catch (error) { modelsResult.textContent = error.message; }
});

// ── settings and audit ──
const govSection = document.getElementById("governance");
const govResult = document.getElementById("gov-result");

async function refreshGovernance() {
  const g = await storeApi("/v1/operator/governance");
  const s = g.licenceAnalyser;
  document.getElementById("la-enabled").checked = s.enabled;
  document.getElementById("la-preset").value = s.preset;
  document.getElementById("la-base").value = s.baseUrl;
  document.getElementById("la-model").value = s.model;
  const key = document.getElementById("la-key");
  key.value = "";
  key.placeholder = s.key ? `задан (${s.key}); введите новый, чтобы заменить` : "не задан";
  document.getElementById("net-list").value = g.adminNetworks.join("\n");
  document.getElementById("net-me").textContent = `Ваш адрес сейчас: ${g.yourAddress}. Пустой список — вход с любого адреса.`;
  const log = document.getElementById("audit");
  log.replaceChildren();
  for (const e of g.audit) {
    const { at, ip, action, ...rest } = e;
    const row = node("li");
    row.append(node("span", at.replace("T", " ").replace("Z", ""), "sub"), node("strong", " " + action + " "),
      node("span", Object.entries(rest).map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : v}`).join(" · ")),
      node("span", " · " + ip, "sub"));
    log.append(row);
  }
  if (!g.audit.length) log.append(node("li", "Записей пока нет.", "note"));
  govSection.dataset.presets = JSON.stringify(s.presets);
}

document.getElementById("la-preset").addEventListener("change", (e) => {
  const presets = JSON.parse(govSection.dataset.presets || "{}");
  const p = presets[e.target.value];
  if (p && p.baseUrl) {
    document.getElementById("la-base").value = p.baseUrl;
    document.getElementById("la-model").value = p.model;
  }
});

function analyserForm() {
  const body = { enabled: document.getElementById("la-enabled").checked, preset: document.getElementById("la-preset").value,
    baseUrl: document.getElementById("la-base").value.trim(), model: document.getElementById("la-model").value.trim() };
  const key = document.getElementById("la-key").value.trim();
  if (key) body.apiKey = key;
  return body;
}

document.getElementById("la-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await storeApi("/v1/operator/settings/licence", "PUT", analyserForm());
    govResult.textContent = "Настройки анализатора сохранены.";
    await refreshGovernance();
  } catch (error) { govResult.textContent = error.message; }
});

document.getElementById("la-test").addEventListener("click", async (event) => {
  const button = event.target;
  button.disabled = true;
  govResult.textContent = "Пробный вызов…";
  try {
    const { enabled, ...probe } = analyserForm();
    const out = await storeApi("/v1/operator/settings/licence/test", "POST", probe, 60000);
    govResult.textContent = `Ответил ${out.model} (${out.baseUrl.replace(/^https:\/\//, "")}) за ${out.seconds} с: на пробной лицензии MIT — «${verdictText[out.verdict]}».`;
  } catch (error) { govResult.textContent = error.message; }
  finally { button.disabled = false; }
});

document.getElementById("net-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const networks = document.getElementById("net-list").value.split(/[\s,]+/).filter(Boolean);
  try {
    const out = await storeApi("/v1/operator/settings/admin-networks", "PUT", { networks });
    govResult.textContent = out.adminNetworks.length ? "Список сохранён; ваш адрес в нём." : "Список пуст: вход с любого адреса.";
    await refreshGovernance();
  } catch (error) { govResult.textContent = error.message; }
});

document.addEventListener("dynamis:login", async () => {
  govSection.hidden = false;
  try { await refreshGovernance(); } catch (error) { govResult.textContent = error.message; }
});
