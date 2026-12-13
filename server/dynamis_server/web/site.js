const T={
 en:{fee_incl:"incl. DYNAMIS fee",tagline:"GPUs and models shared in the federation, live",s_prov:"providers online",s_vram:"GB of GPU memory",s_models:"models served",s_speed:"best measured tok/s",online:"Who is connected",join:"Share your GPU in one command",win_note:"PowerShell. Installs the agent for this user, starts it at logon. Needs a model engine (Ollama or LM Studio).",unix_note:"Terminal. Installs the agent for this user and starts it in the background.",use:"Use a model",use_note:"OpenAI-compatible. Click a provider above to put it in the example.",privacy:"Pilot: requests are served without payment. A provider sees the requests sent to it: do not send private data to the open market.",foot:"DYNAMIS pilot",gpu:"GPU",mem:"Memory",bw:"Bandwidth",engine:"Engine",price:"Price",speed:"Measured",seen:"Seen",empty:"No provider is connected right now.",per_m:"per 1M output tokens",ago:"s ago",serving:"serving",idle:"online",paused:"paused",unified:"unified"},
 ru:{fee_incl:"с комиссией DYNAMIS",tagline:"Видеокарты и модели федерации, вживую",s_prov:"поставщиков в сети",s_vram:"ГБ памяти GPU",s_models:"моделей",s_speed:"лучшая скорость, ток/с",online:"Кто подключён",join:"Поделиться своей видеокартой одной командой",win_note:"PowerShell. Ставит агента для этого пользователя и запускает при входе. Нужен движок моделей (Ollama или LM Studio).",unix_note:"Терминал. Ставит агента для этого пользователя и запускает в фоне.",use:"Воспользоваться моделью",use_note:"Совместимо с OpenAI. Нажмите на карточку поставщика выше, чтобы подставить его в пример.",privacy:"Пилот: запросы обслуживаются без оплаты. Поставщик видит отправленные ему запросы: не отправляйте частные данные на открытый рынок.",foot:"Пилот DYNAMIS",gpu:"GPU",mem:"Память",bw:"Пропускная способность",engine:"Движок",price:"Цена",speed:"Измерено",seen:"В сети",empty:"Сейчас ни один поставщик не подключён.",per_m:"за 1M выходных токенов",ago:"с назад",serving:"принимает задания",idle:"в сети",paused:"на паузе",unified:"общая"},
 es:{fee_incl:"con comisión DYNAMIS",tagline:"GPUs y modelos compartidos en la federación, en vivo",s_prov:"proveedores en línea",s_vram:"GB de memoria GPU",s_models:"modelos",s_speed:"mejor tok/s medido",online:"Quién está conectado",join:"Comparte tu GPU con un comando",win_note:"PowerShell. Instala el agente para este usuario y lo inicia al iniciar sesión. Requiere un motor (Ollama o LM Studio).",unix_note:"Terminal. Instala el agente para este usuario y lo inicia en segundo plano.",use:"Usar un modelo",use_note:"Compatible con OpenAI. Pulsa un proveedor arriba para usarlo en el ejemplo.",privacy:"Piloto: las solicitudes se atienden sin pago. Un proveedor ve las solicitudes que recibe: no envíes datos privados al mercado abierto.",foot:"Piloto DYNAMIS",gpu:"GPU",mem:"Memoria",bw:"Ancho de banda",engine:"Motor",price:"Precio",speed:"Medido",seen:"Visto",empty:"Ningún proveedor conectado ahora.",per_m:"por 1M tokens de salida",ago:"s",serving:"atendiendo",idle:"en línea",paused:"en pausa",unified:"unificada"},
 fr:{fee_incl:"commission DYNAMIS incluse",tagline:"GPU et modèles partagés dans la fédération, en direct",s_prov:"fournisseurs en ligne",s_vram:"Go de mémoire GPU",s_models:"modèles",s_speed:"meilleur jet/s mesuré",online:"Qui est connecté",join:"Partagez votre GPU en une commande",win_note:"PowerShell. Installe l’agent pour cet utilisateur et le lance à l’ouverture de session. Nécessite un moteur (Ollama ou LM Studio).",unix_note:"Terminal. Installe l’agent pour cet utilisateur et le lance en arrière-plan.",use:"Utiliser un modèle",use_note:"Compatible OpenAI. Cliquez sur un fournisseur ci-dessus pour l’utiliser dans l’exemple.",privacy:"Pilote : requêtes servies sans paiement. Un fournisseur voit les requêtes qu’il reçoit : n’envoyez pas de données privées au marché ouvert.",foot:"Pilote DYNAMIS",gpu:"GPU",mem:"Mémoire",bw:"Bande passante",engine:"Moteur",price:"Prix",speed:"Mesuré",seen:"Vu",empty:"Aucun fournisseur connecté pour l’instant.",per_m:"par 1M jetons en sortie",ago:"s",serving:"en service",idle:"en ligne",paused:"en pause",unified:"unifiée"},
 zh:{fee_incl:"含 DYNAMIS 佣金",tagline:"联盟中共享的显卡与模型，实时",s_prov:"在线提供方",s_vram:"GB 显存",s_models:"模型",s_speed:"最佳实测 token/秒",online:"当前连接",join:"一条命令共享你的显卡",win_note:"PowerShell。为当前用户安装代理并在登录时启动。需要模型引擎（Ollama 或 LM Studio）。",unix_note:"终端。为当前用户安装代理并在后台运行。",use:"使用模型",use_note:"兼容 OpenAI。点击上方的提供方，将其填入示例。",privacy:"试点：请求免费处理。提供方能看到发给它的请求：不要向公开市场发送私密数据。",foot:"DYNAMIS 试点",gpu:"显卡",mem:"显存",bw:"带宽",engine:"引擎",price:"价格",speed:"实测",seen:"在线",empty:"目前没有提供方连接。",per_m:"每百万输出 token",ago:"秒前",serving:"接单中",idle:"在线",paused:"已暂停",unified:"统一内存"}};
function storedLanguage(){try{return localStorage.getItem("dyn-lang")}catch{return null}}
let L=(new URLSearchParams(location.search).get("lang"))||storedLanguage()||(navigator.language||"en").slice(0,2);if(!T[L])L="en";
const sel=document.getElementById("lang");sel.value=L;sel.onchange=()=>{L=sel.value;try{localStorage.setItem("dyn-lang",L)}catch(e){}apply();render(last)};
const t=k=>T[L][k]??T.en[k]??k;
const intro = {
  en: ["OpenAI-compatible models on shared GPUs", "Run chat and embeddings through an OpenAI-compatible API, or connect a GPU you own.", "Try the API", "Connect a GPU"],
  ru: ["Модели на общих GPU через OpenAI API", "Запустите чат или эмбеддинги через OpenAI-совместимый API либо подключите свою видеокарту.", "Попробовать API", "Подключить GPU"],
  es: ["Modelos compatibles con OpenAI en GPU compartidas", "Usa chat y embeddings mediante una API compatible con OpenAI o conecta tu propia GPU.", "Probar la API", "Conectar una GPU"],
  fr: ["Modèles compatibles OpenAI sur des GPU partagés", "Utilisez le chat et les embeddings via une API compatible OpenAI ou connectez votre GPU.", "Essayer l’API", "Connecter un GPU"],
  zh: ["共享 GPU 上的 OpenAI 兼容模型", "通过兼容 OpenAI 的 API 使用聊天和嵌入模型，或连接你自己的 GPU。", "试用 API", "连接 GPU"]
};
let paidChat = false;
const paidCopy = {
  en: "Chat is billed to your ModelMarket balance per output token. Providers can read submitted prompts.",
  ru: "Чат оплачивается с баланса ModelMarket за выходные токены. Поставщик видит отправленный запрос.",
  es: "El chat se paga con el saldo de ModelMarket por token de salida. El proveedor puede leer la solicitud.",
  fr: "Le chat est facturé au jeton de sortie sur le solde ModelMarket. Le fournisseur reçoit la requête.",
  zh: "聊天按输出 token 从 ModelMarket 余额扣费。提供方可以读取提交的请求。"
};
function apply(){
  document.documentElement.lang=L;
  document.querySelectorAll("[data-i]").forEach(e=>e.textContent=t(e.dataset.i));
  ["hero-title","hero-summary","use-link","share-link"].forEach((id,i)=>document.getElementById(id).textContent=intro[L][i]);
  const prefix=L === "en" ? "" : "/" + L; // guides exist in all five languages
  document.getElementById("use-link").href=prefix+"/use";
  document.getElementById("share-link").href=prefix+"/share";
  if(paidChat){
    document.querySelector('[data-i="privacy"]').textContent=paidCopy[L];
    document.querySelector('[data-i="foot"]').textContent="DYNAMIS";
  }
}
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function price(p){const c=(p.buyerTariffs||[]).find(x=>x.capability==="gpu.chat@v1"&&x.unit==="per_m_out");
  return c&&+c.price>0?"$"+esc((+c.price).toFixed(3))+" "+esc(t("per_m"))+" ("+esc(t("fee_incl"))+")":"—"}
function checkText(p){const c=p.checks||{};const ru=L==="ru";
  const word={verified:ru?"проверен":"verified",probation:ru?"испытательный срок":"probation",failing:ru?"не проходит":"failing"}[c.status]||"—";
  const n=c.passes!=null?` · ${(+c.passes)|0}/${((+c.passes)|0)+((+c.fails)|0)}`:"";
  return `<a href="/v1/checks?provider=${encodeURIComponent(p.id)}">${esc(word+(p.approved&&c.status!=="failing"?(ru?" · допущен":" · approved"):"")+n)}</a>`}
let last=[];
function render(ps){
  last=ps;const box=document.getElementById("providers");
  const vram=ps.reduce((a,p)=>a+(+p.gpu?.vramTotalGb||0),0),models=new Set(ps.flatMap(p=>(p.models||[]).map(m=>m.id)));
  const best=Math.max(0,...ps.map(p=>+p.measuredTokPerSec||0));
  document.getElementById("s-prov").textContent=ps.length;document.getElementById("s-vram").textContent=vram.toFixed(0);
  document.getElementById("s-models").textContent=models.size;document.getElementById("s-jobs").textContent=best?best.toFixed(1):"—";
  if(!ps.length){box.innerHTML=`<div class="empty">${esc(t("empty"))}</div>`;return}
  box.innerHTML=ps.map(p=>{const g=p.gpu||{},st=["serving","idle","paused"].includes(p.status)?p.status:"idle";
    const used=g.vramTotalGb?Math.max(0,Math.min(1,1-(g.vramFreeGb??g.vramTotalGb)/g.vramTotalGb)):0;
    return `<article class="card" data-id="${esc(p.id)}"><div class="card-head"><div><h3>${esc(g.name||p.name||p.id)}</h3><div class="sub" title="${esc(p.id)}">${esc(p.name||p.id)}</div></div><span class="pill ${st}"><span class="dot"></span>${esc(t(st))}</span></div>
    <div class="kv"><div>${esc(t("mem"))}</div><div>${(+g.vramTotalGb||0).toFixed(1)} GB${g.unified?" ("+esc(t("unified"))+")":""}<div class="bar"><i style="width:${(used*100).toFixed(0)}%"></i></div></div>
    <div>${esc(t("bw"))}</div><div>${esc(g.bandwidthGbs||"—")} GB/s</div>
    <div>${esc(t("engine"))}</div><div>${esc((p.models||[])[0]?.engine||"—")}${p.os?" · "+esc(p.os):""}</div>
    <div>${esc(t("speed"))}</div><div>${p.measuredTokPerSec?(+p.measuredTokPerSec).toFixed(1)+" tok/s":"—"}</div>
    <div>${esc(t("price"))}</div><div>${price(p)}</div>
    <div>${esc(L==="ru"?"Проверки":"Checks")}</div><div>${checkText(p)}</div>
    <div>${esc(t("seen"))}</div><div>${(+p.seenSecondsAgo||0).toFixed(0)} ${esc(t("ago"))}</div></div>
    <div class="models">${(p.models||[]).map(m=>`<span class="m ${m.loaded?"on":""}" title="${esc(m.kind||"")}">${esc(m.id)}</span>`).join("")}</div></article>`}).join("");

}
async function poll(){
  try{
    const r=await fetch("/v1/providers",{cache:"no-store",signal:AbortSignal.timeout(6000)});
    if(!r.ok) throw new Error("catalogue unavailable");
    render((await r.json()).providers||[]);
  }catch{
    document.getElementById("providers").textContent=({ru:"Каталог временно недоступен.",es:"El catálogo no está disponible.",fr:"Catalogue indisponible.",zh:"目录暂不可用。"})[L]||"Provider catalogue temporarily unavailable.";
  }finally{setTimeout(poll,5000)}
}
apply();poll();
fetch("/v1/terms",{cache:"no-store",signal:AbortSignal.timeout(6000)})
  .then(r=>r.ok?r.json():null).then(terms=>{
    paidChat=terms?.payments==="modelmarket_credits";
    apply();
  }).catch(()=>{});
fetch("/v1/market/totals",{signal:AbortSignal.timeout(6000)}).then(r=>r.ok?r.json():null).then(m=>{
  if(m) document.getElementById("market-totals").textContent=`${m.paid_calls} paid calls · $${m.buyers_paid_usd} paid · $${m.providers_credited_usd} to providers`;
}).catch(()=>{});
