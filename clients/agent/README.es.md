# Agente del proveedor DYNAMIS

[English](README.md) · [Русский](README.ru.md) · **Español** · [Français](README.fr.md) · [简体中文](README.zh.md)

El agente comparte con el relé de DYNAMIS un motor de modelos de este equipo (Ollama o LM Studio). Es un único programa en Go sin dependencias aparte de la biblioteca estándar, compilado para Windows, macOS y Linux.

## Instalación

Use el instalador de su sistema desde la [guía del proveedor](https://dynamis.modelmarket.dev/share). Busca la GPU, ofrece instalar Ollama, propone modelos que caben, pide una dirección de cobro en Base, arranca el agente al iniciar sesión y ofrece abrir el panel.

```mermaid
flowchart LR
    A["Buscar la GPU<br/>y su memoria"] --> B{"¿Motor de modelos<br/>en marcha?"}
    B -- no --> C["Ofrecer Ollama<br/>(firma comprobada)"]
    B -- sí --> D
    C --> D["Proponer modelos<br/>que caben"]
    D --> E["Verificar el agente<br/>(manifiesto SHA-256 firmado)"]
    E --> F["Dirección de cobro<br/>en Base (opcional)"]
    F --> G["Arranque al iniciar sesión"]
    G --> H["Abrir el panel"]
```

## Comandos

| Comando | Qué hace |
|---|---|
| `dynamis-agent` | Funciona: mantiene el túnel con el relé y atiende solicitudes. El instalador lo arranca al iniciar sesión. |
| `-status` | Muestra el agente en marcha: estado, enlace público, GPU, carga, dirección de cobro, modelos. |
| `-pause` / `-resume` | Rechaza compradores o vuelve a atenderlos. Se conserva tras reiniciar; el relé lo sabe al instante. |
| `-panel` | Abre el panel web local. Sin pantalla, indica cómo llegar a él por SSH. |
| `-set -wallet 0x…` | Guarda la dirección de cobro (USDC en Base); `-wallet clear` la elimina. Solo se guarda la dirección. |
| `-id` | Muestra el ID público de este proveedor. |
| `-version` | Muestra la versión. |

En un equipo sin pantalla, desde su propio equipo:

```sh
ssh -N -L 7841:127.0.0.1:7841 user@provider-host
# después, en el equipo del proveedor: dynamis-agent -panel   y abra el enlace que muestra
```

Un agente aislado (instalado con `--isolated` o `-Isolated`) tiene su propia carpeta y su panel en 127.0.0.1:7842, así
que `-panel` necesita ambas variables y el túnel usa 7842. Los comandos exactos para cada sistema están en la
[guía del proveedor aislado](../../docs/isolated-provider.es.md#comandos); los instaladores también los imprimen.

## Qué acepta

```mermaid
flowchart TB
    In["Solicitud del relé"] --> P{"¿models, chat,<br/>completions o embeddings?"}
    P -- no --> X1["404"]
    P -- sí --> G["Cuerpo reconstruido desde una lista blanca (allowlist)"]
    G --> M{"¿Modelo del tipo correcto,<br/>cargado por el dueño?"}
    M -- no --> X2["503 model_not_loaded"]
    M -- sí --> S{"¿Ranura libre? Una queda<br/>para solicitudes ligeras"}
    S -- no --> X3["429 busy, freeInSec"]
    S -- sí --> E["Motor en 127.0.0.1"]
```

- Solo texto: se descartan imágenes, gramáticas, formatos de respuesta y sesgos de logits. Las definiciones de funciones pasan en su forma simple; el agente no ejecuta nada y el comprador ejecuta en su lado cualquier llamada que pida el modelo.
- Tamaños y cantidades acotados, `max_tokens` forzado, plazo de 5 minutos y respuesta de hasta 16 MiB.
- Una solicitud de más de unos 20 segundos puede ocupar como máximo todas las ranuras menos una.
- El panel y la API locales escuchan solo en 127.0.0.1:7841, requieren el token del directorio de Dynamis y rechazan solicitudes cuyo Host no es local.

## Compilar y probar

```sh
go vet ./... && GOOS=windows go vet ./... && go test -race ./...
sh build.sh   # las cuatro plataformas y el manifiesto SHA256SUMS en dist/
```

Con licencia [Apache 2.0](../../LICENSE).
