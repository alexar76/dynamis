/** Mounts the forge behind the hero and tells the reader whether it shows the live relay. */
import { mountForge } from "./forge.js?v=20261211";

const canvas = document.getElementById("forge");
const badge = document.getElementById("scene-badge");
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

function onLive(list) {
  if (!badge) return;
  badge.hidden = false;
  badge.classList.toggle("live", Boolean(list));
  badge.dataset.state = list ? "live" : "sim";
  // GPU names come from the relay; inserted as text, never as HTML.
  badge.dataset.detail = list ? list.map((p) => p.name).join(" · ") : "";
  if (typeof window.dynamisApplyLang === "function") window.dynamisApplyLang();
}

// After the page has loaded and painted: creating the WebGL context takes the main thread for a moment,
// and the text should never wait for a picture. Without WebGL the static illustration stays.
const text = (key, fallback) => (typeof window.dynamisText === "function" && window.dynamisText(key)) || fallback;
function start() {
  const scene = canvas ? mountForge(canvas, { reducedMotion, onLive, text }) : null;
  if (scene) {
    document.body.classList.add("has-3d");
    window.dynamisRelabel = () => scene.relabel();
  }
}
if (document.readyState === "complete") setTimeout(start, 0);
else window.addEventListener("load", () => setTimeout(start, 0), { once: true });
