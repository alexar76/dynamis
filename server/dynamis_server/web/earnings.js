// Provider earnings: wallet signature -> account key -> balance -> withdrawal. Talks only to this origin.
(() => {
  const RU = {
    title: "Заработок провайдера",
    intro: "Каждый платный ответ вашей видеокарты начисляет ваш тариф на кошелёк, который объявляет агент. Комиссия DYNAMIS добавляется сверху для покупателя: ваша цена — это то, что получаете вы. Заработок от покупателей, плативших USDC на Base, выводится в USDC на Base. Начисления от бесплатных грантов остаются балансом ModelMarket.",
    s1: "Один раз укажите кошелёк в агенте: dynamis-agent -set -wallet 0xВашАдрес, затем перезапустите его.",
    s2: "Подключите здесь тот же кошелёк и подпишите одно сообщение. Это доказывает, что кошелёк ваш, и выдаёт ключ аккаунта. Подпись бесплатна и деньги не двигает.",
    s3: "Вывод: сумма уходит только на этот кошелёк, её отправляет воркер выплат ModelMarket в течение нескольких минут.",
    connect: "Подключить кошелёк и подписать", earned: "USD начислено", withdrawable: "USDC можно вывести",
    keynote: "Ключ аккаунта (показан один раз; нужен для API; новая подпись его заменяет):",
    amount: "Сумма, USDC", withdraw: "Вывести на мой кошелёк", api: "Без кошелька в браузере",
    apinote: "Те же шаги по HTTP (подпишите полученное сообщение любым кошельком с EIP-191 personal_sign):",
    market: "Рынок на сейчас:",
  };
  const MSG = {
    en: {nowallet: "No browser wallet found. Use the HTTP steps below.", signing: "Sign the message in your wallet…",
         loading: "Reading your account…", done: "Withdrawal requested: ", none: "Nothing to withdraw yet.",
         calls: " paid calls, buyers paid $", credited: ", providers credited $"},
    ru: {nowallet: "Кошелёк в браузере не найден. Используйте шаги по HTTP ниже.", signing: "Подпишите сообщение в кошельке…",
         loading: "Читаю ваш аккаунт…", done: "Вывод запрошен: ", none: "Пока выводить нечего.",
         calls: " платных вызовов, покупатели заплатили $", credited: ", провайдерам начислено $"},
  };
  const $ = (id) => document.getElementById(id);
  const sel = $("lang");
  const english = {};
  document.querySelectorAll("[data-i]").forEach((el) => { english[el.dataset.i] = el.textContent; });
  let lang = (localStorage.getItem("dynamis-lang") || navigator.language || "en").startsWith("ru") ? "ru" : "en";
  let state = {wallet: "", key: ""};
  const say = (text) => { $("status").textContent = text; };
  function apply() {
    sel.value = lang;
    document.documentElement.lang = lang;
    document.querySelectorAll("[data-i]").forEach((el) => {
      el.textContent = lang === "ru" && RU[el.dataset.i] ? RU[el.dataset.i] : english[el.dataset.i];
    });
  }
  sel.addEventListener("change", () => { lang = sel.value; localStorage.setItem("dynamis-lang", lang); apply(); });
  apply();

  async function json(path, opts = {}) {
    const headers = {"Content-Type": "application/json"};
    if (state.key) headers["X-API-Key"] = state.key;
    const r = await fetch(path, {...opts, headers});
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.detail || body.error?.message || ("HTTP " + r.status));
    return body;
  }
  const hex = (text) => "0x" + Array.from(new TextEncoder().encode(text), (b) => b.toString(16).padStart(2, "0")).join("");
  const sign = (text) => window.ethereum.request({method: "personal_sign", params: [hex(text), state.wallet]});

  async function refresh() {
    const a = await json("/v1/earnings/account");
    $("withdrawable").textContent = Number(a.withdrawable_usdc || 0).toFixed(5);
    $("amount").value = a.withdrawable_usdc ? String(a.withdrawable_usdc) : "";
    $("withdraw").disabled = !a.enabled || !a.withdrawable_usdc;
    const table = $("history");
    table.replaceChildren(...(a.withdrawals || []).map((w) => {
      const row = document.createElement("tr");
      for (const text of [new Date(w.created_at * 1000).toISOString().slice(0, 16) + "Z", String(w.status)]) {
        const cell = document.createElement("td");
        cell.textContent = text;
        row.append(cell);
      }
      const cell = document.createElement("td");
      if (/^0x[0-9a-f]{64}$/i.test(w.tx_hash || "")) {
        const link = document.createElement("a");
        link.href = "https://basescan.org/tx/" + w.tx_hash;
        link.rel = "noopener";
        link.textContent = "tx";
        cell.append(link);
      }
      row.append(cell);
      return row;
    }));
  }

  $("connect").addEventListener("click", async () => {
    if (!window.ethereum) { say(MSG[lang].nowallet); return; }
    try {
      $("connect").disabled = true;
      [state.wallet] = await window.ethereum.request({method: "eth_requestAccounts"});
      const offer = await json("/v1/earnings/message?wallet=" + encodeURIComponent(state.wallet));
      say(MSG[lang].signing);
      const signature = await sign(offer.message);
      const doc = await json("/v1/earnings/key", {method: "POST",
        body: JSON.stringify({wallet: state.wallet, issued_at: offer.issued_at, signature})});
      state.key = doc.api_key;
      $("key").textContent = doc.api_key;
      $("earned").textContent = Number(doc.earned_usd || 0).toFixed(5);
      $("account").hidden = false;
      say(MSG[lang].loading);
      await refresh();
      say("");
    } catch (e) { say(e.message); } finally { $("connect").disabled = false; }
  });

  $("withdraw").addEventListener("click", async () => {
    const amount = $("amount").value.trim();
    if (!amount || Number(amount) <= 0) { say(MSG[lang].none); return; }
    try {
      $("withdraw").disabled = true;
      const request_id = "dyn-" + Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16).padStart(2, "0")).join("");
      const terms = {request_id, amount_usdc: amount, recipient: state.wallet.toLowerCase()};
      const quote = await json("/v1/earnings/withdraw/quote", {method: "POST", body: JSON.stringify(terms)});
      say(MSG[lang].signing);
      const signature = await sign(quote.message);
      const w = await json("/v1/earnings/withdraw", {method: "POST",
        body: JSON.stringify({...terms, issued_at: quote.issued_at, signature})});
      say(MSG[lang].done + w.withdrawal_id + " (" + w.status + ")");
      await refresh();
    } catch (e) { say(e.message); $("withdraw").disabled = false; }
  });

  fetch("/v1/market/totals").then((r) => r.json()).then((t) => {
    $("totals").textContent = t.paid_calls + MSG[lang].calls + t.buyers_paid_usd + MSG[lang].credited + t.providers_credited_usd;
  }).catch(() => {});
})();
