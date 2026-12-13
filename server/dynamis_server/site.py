"""Public quickstarts. Every guide has an indexable URL and works without JavaScript."""

import os
from html import escape
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response

WEB = Path(__file__).parent / "web"
router = APIRouter()
PAGE_HEADERS = {
    "Cache-Control": "no-cache",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
}
USE_URL = "https://dynamis.modelmarket.dev"
LANGUAGES = {"en": "English", "ru": "Русский", "es": "Español", "fr": "Français", "zh": "简体中文"}
TEXT = {  # (use title, use description, share title, share description, navigation label)
    "en": ("DYNAMIS OpenAI-compatible API quickstart",
           "Call shared GPU models with your ModelMarket balance or pay for one Dynamis chat call from a Base wallet.",
           "Share a GPU with DYNAMIS",
           "Connect a Windows, macOS or Linux machine running Ollama or LM Studio to the DYNAMIS GPU pilot.",
           "Quickstart navigation"),
    "ru": ("Как вызвать модель через API Dynamis",
           "Вызовите модель через OpenAI-совместимый API Dynamis с баланса ModelMarket или оплатите один вызов из кошелька Base.",
           "Как подключить GPU к Dynamis",
           "Подключите компьютер с Ollama или LM Studio на Windows, macOS или Linux к пилоту Dynamis.",
           "Навигация по справке"),
    "es": ("Guía rápida de la API de DYNAMIS compatible con OpenAI",
           "Llame a modelos en GPU compartidas con su saldo de ModelMarket o pague una llamada de Dynamis desde Base.",
           "Compartir una GPU con DYNAMIS",
           "Conecte al piloto de GPU de DYNAMIS un equipo con Windows, macOS o Linux que ejecute Ollama o LM Studio.",
           "Navegación de la guía"),
    "fr": ("Démarrage rapide de l’API DYNAMIS compatible OpenAI",
           "Appelez des modèles sur des GPU partagés avec un solde ModelMarket ou payez un appel Dynamis depuis Base.",
           "Partager un GPU avec DYNAMIS",
           "Connectez au pilote GPU de DYNAMIS une machine Windows, macOS ou Linux qui fait tourner Ollama ou LM Studio.",
           "Navigation du guide"),
    "zh": ("DYNAMIS 兼容 OpenAI 的 API 快速入门",
           "使用 ModelMarket 余额调用共享 GPU 上的模型，或通过 Base 钱包按次支付 Dynamis 调用。",
           "与 DYNAMIS 共享 GPU",
           "把运行 Ollama 或 LM Studio 的 Windows、macOS 或 Linux 电脑接入 DYNAMIS GPU 试点。",
           "快速入门导航"),
}


def route_for(language: str, audience: str) -> str:
    return f"/{audience}" if language == "en" else f"/{language}/{audience}"


PAGES = {
    route_for(lang, audience): (lang, *(t[0:2] if audience == "use" else t[2:4]))
    for lang, t in TEXT.items() for audience in ("use", "share")
}


def public_url() -> str:
    return os.environ.get("DYNAMIS_PUBLIC_BASE", USE_URL).rstrip("/")


@router.get("/", include_in_schema=False)
async def landing():
    text = (WEB / "index.html").read_text(encoding="utf-8").replace("__CANONICAL__", escape(public_url() + "/"))
    return HTMLResponse(text, headers=PAGE_HEADERS)


async def guide(request: Request):
    route = request.url.path
    language, title, description = PAGES[route]
    audience = route.rsplit("/", 1)[-1]
    root = escape(public_url())
    other = "share" if audience == "use" else "use"
    other_href = route_for(language, other)
    fields = {
        "LANG": language, "TITLE": escape(title), "DESCRIPTION": escape(description),
        "CANONICAL": root + escape(route), "BASE": root,
        "BODY": (WEB / f"{audience}-{language}.html").read_text(encoding="utf-8").replace("__BASE__", root),
        "OTHER_HREF": escape(other_href), "OTHER_LABEL": escape(PAGES[other_href][1]),
        "NAV_LABEL": escape(TEXT[language][4]),
        "SCRIPT": '<script src="/quickstart.js" defer></script>' if audience == "use" else "",
    }
    for lang in LANGUAGES:  # guide.html holds the link markup; only escaped addresses and a fixed attribute go in
        fields[f"HREF_{lang.upper()}"] = escape(route_for(lang, audience))
        fields[f"CURRENT_{lang.upper()}"] = ' aria-current="page"' if lang == language else ""
    text = (WEB / "guide.html").read_text(encoding="utf-8")
    for marker, value in fields.items():
        text = text.replace(f"__{marker}__", value)
    return HTMLResponse(text, headers=PAGE_HEADERS)


for _route in PAGES:
    router.add_api_route(_route, guide, methods=["GET"], include_in_schema=False)


@router.get("/site.js", include_in_schema=False)
@router.get("/quickstart.js", include_in_schema=False)
async def javascript(request: Request):
    return FileResponse(WEB / request.url.path[1:], media_type="text/javascript", headers=PAGE_HEADERS)


@router.get("/catalogue.css", include_in_schema=False)
async def catalogue_css():
    return FileResponse(WEB / "catalogue.css", media_type="text/css", headers=PAGE_HEADERS)


@router.get("/robots.txt", include_in_schema=False)
async def robots():
    return PlainTextResponse(f"User-agent: *\nDisallow: /p/\nDisallow: /session/\nSitemap: {public_url()}/sitemap.xml\n")


@router.get("/sitemap.xml", include_in_schema=False)
async def sitemap():
    links = "".join(f"<url><loc>{xml_escape(public_url() + route)}</loc></url>" for route in ["/", *PAGES, "/earnings"])
    return Response('<?xml version="1.0" encoding="UTF-8"?>'
                    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + links + "</urlset>",
                    media_type="application/xml")
