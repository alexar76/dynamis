const button = document.querySelector("#try-example");
const answer = document.querySelector("#answer");
const fields = document.querySelector("#paid-fields");
const apiKey = document.querySelector("#api-key");
const model = document.querySelector("#model-id");
let mode = "";
let idempotencyKey;

for (const input of [apiKey, model]) {
  input.addEventListener("input", () => { idempotencyKey = undefined; });
}

async function loadMode() {
  try {
    const response = await fetch("/v1/terms", {cache: "no-store", signal: AbortSignal.timeout(6000)});
    if (!response.ok) return;
    const terms = await response.json();
    mode = terms.pilot ? "pilot" : terms.payments === "modelmarket_credits" ? "paid" : "";
    fields.hidden = mode !== "paid";
    button.disabled = !mode;
  } catch {
    answer.hidden = false;
    answer.textContent = button.dataset.error;
  }
}

button.addEventListener("click", async () => {
  answer.hidden = false;
  const key = apiKey.value.trim();
  const modelId = model.value.trim();
  const headers = {"Content-Type": "application/json"};
  const body = {
    messages: [{role: "user", content: "Say hello in one sentence."}],
    max_tokens: 32, stream: false,
  };
  if (mode === "paid") {
    if (!key.startsWith("aimk_") || !modelId) {
      answer.textContent = button.dataset.credentials;
      return;
    }
    idempotencyKey ??= crypto.randomUUID();
    headers.Authorization = "Bearer " + key;
    headers["Idempotency-Key"] = idempotencyKey;
    headers["X-Max-Charge-Usd"] = "0.00005";
    body.model = modelId;
  }
  button.disabled = true;
  answer.textContent = button.dataset.wait;
  try {
    const response = await fetch("/market/v1/chat/completions", {
      method: "POST", headers, body: JSON.stringify(body), signal: AbortSignal.timeout(120000),
    });
    if (!response.ok) {
      if (response.status === 402) idempotencyKey = undefined;
      answer.textContent = (response.status === 402 ? button.dataset.balance : button.dataset.error)
        + ` (HTTP ${response.status})`;
      return;
    }
    const value = await response.json();
    idempotencyKey = undefined;
    answer.textContent = value.choices?.[0]?.message?.content || button.dataset.empty;
    const receipt = value.dynamis_billing;
    if (receipt) {
      const charge = new Intl.NumberFormat(undefined, {style: "currency", currency: "USD",
        minimumFractionDigits: 5, maximumFractionDigits: 5}).format(receipt.charged_usd);
      answer.textContent += `\n\n${charge} · ${receipt.completion_tokens} tok · ${receipt.id}`;
    }
  } catch {
    answer.textContent = button.dataset.error;
  } finally {
    button.disabled = false;
  }
});

loadMode();
