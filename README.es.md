<p align="center"><img src="docs/assets/hero.svg" alt="DYNAMIS: los equipos de los proveedores abren túneles salientes hacia el relé, que atiende a ARGUS, HESTIA, clientes de API y AIMarket Hub" width="100%"></p>

<p align="center">
  <a href="https://github.com/alexar76/dynamis/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/alexar76/dynamis/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="Licencia: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue"></a>
  <a href="https://alexar76.github.io/dynamis/"><img alt="Sitio" src="https://img.shields.io/badge/landing-3D-7c5cff"></a>
  <a href="https://dynamis.modelmarket.dev/"><img alt="Relé en línea" src="https://img.shields.io/badge/relay-live-22c3a6"></a>
  <img alt="Compatible con OpenAI" src="https://img.shields.io/badge/API-OpenAI--compatible-555">
</p>

<p align="center"><a href="README.md">English</a> · <a href="README.ru.md">Русский</a> · <b>Español</b> · <a href="README.fr.md">Français</a> · <a href="README.zh.md">简体中文</a></p>

# DYNAMIS

DYNAMIS dirige solicitudes compatibles con OpenAI a modelos alojados en equipos que comparten proveedores aprobados. El relé y el proveedor pueden leer las solicitudes y las respuestas. La disponibilidad depende de los equipos y modelos que estén en línea.

## Inferencia para los agentes de AIMarket

ARGUS puede elegir un proveedor de DYNAMIS para una llamada a un modelo. Un inquilino de HESTIA puede llamar al relé desde su entorno alojado. Otros clientes usan directamente la API compatible con OpenAI o invocan una capacidad de modelo a través de AIMarket Hub. Ollama o LM Studio ejecutan el modelo en el equipo del proveedor. Esta vía no usa ninguna clave de API comercial de modelos.

```mermaid
flowchart LR
    Argus["ARGUS"]
    Hestia["Inquilino de HESTIA"]
    Client["Cliente de API"]
    Hub["AIMarket Hub"]
    Node["Nodo de federación DYNAMIS"]
    Relay["Catálogo y relé DYNAMIS"]
    Provider["Agente del proveedor"]
    Engine["Ollama / LM Studio en la GPU del proveedor"]
    Argus -->|"elige proveedor y modelo"| Relay
    Hestia -->|"el agente alojado llama al modelo"| Relay
    Client -->|"HTTP compatible con OpenAI"| Relay
    Hub -->|"capacidad de chat o embeddings"| Node
    Node --> Relay
    Provider <-->|"el proveedor abre un túnel TLS saliente"| Relay
    Provider -->|"API del modelo en loopback"| Engine
```

La ruta pública depende del acceso a la red, del relé y de un proveedor con un modelo disponible. [Arquitectura del ecosistema AIMarket](https://github.com/alexar76/aicom/blob/main/docs/ecosystem-architecture.md)

## Cómo se atiende una solicitud

El relé envía cada solicitud al proveedor que previsiblemente la terminará antes: espera más tiempo de servicio, según el informe de carga del propio proveedor y las velocidades que midió en ese modelo. En cada proveedor queda siempre una ranura libre para solicitudes ligeras. Cuando todos están ocupados, la respuesta es `503 busy` con `freeInSec`, o el comprador espera en cola hasta `max_wait_sec`.

```mermaid
sequenceDiagram
    participant B as Comprador
    participant R as Relé
    participant A as Agente del proveedor
    participant E as Ollama / LM Studio
    B->>R: POST /market/v1/chat/completions
    R->>R: ordena proveedores por espera + servicio
    alt todos ocupados
        R-->>B: 503 busy, freeInSec, Retry-After (o espera hasta max_wait_sec)
    else hay una ranura libre
        R->>A: solicitud por el túnel del proveedor
        A->>A: reconstruye el cuerpo desde una lista blanca (allowlist), comprueba que el modelo esté cargado, toma una ranura ligera o pesada
        A->>E: llamada por loopback
        E-->>A: respuesta
        A-->>R: respuesta y nuevo informe de carga
        R-->>B: respuesta
    end
```

## Qué protege a un proveedor

```mermaid
flowchart TB
    In["Solicitud del relé"] --> Paths{"¿una de cuatro rutas?<br/>models, chat, completions, embeddings"}
    Paths -- no --> R404["404"]
    Paths -- sí --> Body["cuerpo reconstruido desde una lista blanca:<br/>solo texto, tamaños acotados, max_tokens forzado"]
    Body --> Kind{"¿modelo del tipo correcto<br/>y cargado por el dueño?"}
    Kind -- no --> R503["503 model_not_loaded"]
    Kind -- sí --> Slot{"¿ranura libre?<br/>una queda para solicitudes ligeras"}
    Slot -- no --> R429["429 busy, freeInSec"]
    Slot -- sí --> Engine["motor solo en 127.0.0.1;<br/>el agente rechaza un motor accesible desde la red"]
    Engine --> Out["respuesta de hasta 16 MiB, plazo de 5 minutos"]
```

El agente se ejecuta con el usuario del dueño. En macOS se ejecuta dentro de un perfil de sandbox que limita archivos y red; en Linux, bajo systemd con el sistema en solo lectura. Su panel escucha solo en 127.0.0.1 y requiere el token del directorio de Dynamis del dueño.

## Galería

| Panel público del relé | Panel del proveedor |
|---|---|
| <img src="docs/assets/dashboard-en.png" alt="El panel público con dos proveedores en línea: un portátil con RTX 4060 y Ollama y un Apple M4 con LM Studio" width="100%"> | <img src="clients/provider-app/docs/screenshots/en-1-dashboard.png" alt="La pantalla principal del panel de escritorio: ingresos, tokens, trabajos e indicadores de GPU en vivo (datos de demostración)" width="100%"> |
| <img src="clients/provider-app/docs/screenshots/en-3-models.png" alt="El catálogo de modelos del panel: qué modelos caben en esta GPU, con cuantización y velocidad estimada (datos de demostración)" width="100%"> | <img src="clients/provider-app/docs/screenshots/en-4-pricing.png" alt="La página de precios del panel con rangos recomendados y una estimación mensual (datos de demostración)" width="100%"> |

Las capturas del panel usan sus datos de demostración. El panel público muestra el relé el 11 de diciembre de 2026.

## Pruebas de campo en equipos de proveedores

La prueba del 10 de diciembre de 2026 en Windows con RTX 4060 registra las entradas y respuestas exactas, los tiempos en frío y en caliente, el tiempo de espera de la solicitud de HESTIA y la respuesta vacía del primer intento de ARGUS.

[English](docs/field-tests/windows-2026-12-10/en.md) · [Русский](docs/field-tests/windows-2026-12-10/ru.md) · [Español](docs/field-tests/windows-2026-12-10/es.md) · [Français](docs/field-tests/windows-2026-12-10/fr.md) · [简体中文](docs/field-tests/windows-2026-12-10/zh.md)

## Llamar a un modelo

Abra la [guía rápida de la API](https://dynamis.modelmarket.dev/use) para enviar un ejemplo corto desde el navegador. Para otras llamadas, obtenga primero la lista de modelos y use un ID que devuelva.

```sh
curl -fsS https://dynamis.modelmarket.dev/market/v1/models
curl -fsS https://dynamis.modelmarket.dev/market/v1/chat/completions \
  -H 'Content-Type: application/json' \
  --data '{"messages":[{"role":"user","content":"Write a five-word greeting."}],"max_tokens":24}'
```

El ejemplo anterior funciona sin clave si está activado el piloto gratuito. Para obtener embeddings, use un modelo de embeddings y el campo `input` en `/market/v1/embeddings`. El piloto anuncia `dynamis.chat@v1` y `dynamis.embed@v1`. Tras un `404`, consulte de nuevo la lista de modelos. Ante un `429`, respete `Retry-After`.

En modo de pago, el chat sin streaming requiere una clave ModelMarket `aimk_…`, un ID exacto de modelo y un límite `max_tokens`. [Añada crédito en ModelMarket](https://modelmarket.dev/start). El hub reserva la suma máxima, cobra por los tokens de salida y libera el resto. La respuesta incluye el recibo firmado en `dynamis_billing`. Conserve `Idempotency-Key` al reintentar. ARGUS puede seguir usando las GPU de confianza sin cargo. La capacidad `dynamis.chat.pack@v1` de `dynamis-models` también admite un pago por llamada desde Base. Envíe `input.prompt` a `/ai-market/v2/invoke` de ModelMarket y consulte las condiciones de la respuesta HTTP 402. Una llamada a Qwen 2.5 7B cuesta 0,00006 USDC e incluye hasta 512 tokens de salida. [Métodos de pago](../aimarket-hub/docs/money-rails.md).

## Compartir un modelo

1. Siga la [guía del proveedor](https://dynamis.modelmarket.dev/share). Ejecute Ollama o LM Studio en loopback y deje disponible un modelo. Con LM Studio, cargue el modelo antes de compartirlo. Compruebe la licencia del modelo antes de servirlo a otros.
2. Obtenga el instalador de una copia del repositorio en la que confíe y revíselo. Verifica con una clave pública fijada el manifiesto SHA-256 firmado y luego verifica el agente contra el manifiesto. Para una comprobación independiente, use la clave pública de su copia y los comandos de verificación de abajo.
3. Para unirse, envíe el ID público de proveedor que imprime el instalador a **qwezzy721@gmail.com** con el asunto `DYNAMIS provider`. El agente se conecta solo cuando se aprueba el ID. Conserve el directorio de identidad del agente entre actualizaciones. El token del panel local y la clave de firma se quedan en su equipo.
4. Una vez aprobado, busque su ID de proveedor y su modelo en el catálogo. El instalador configura el arranque para el usuario actual. Use el panel local para pausar el uso compartido o limitarlo a ciertas horas. La cifra de uso de la GPU incluye todas las aplicaciones del equipo. Las ranuras de solicitudes cuentan solo el trabajo de Dynamis. En el piloto no hay pagos a proveedores.

El nombre público es `dynamis-` seguido de los 20 dígitos hexadecimales del ID de proveedor. DYNAMIS deriva el nombre de la clave de firma inscrita, con independencia del nombre del equipo o de la configuración. Reconectar y actualizar conservan el nombre mientras el proveedor mantenga la misma clave.

En Windows, el instalador fija para el usuario un contexto predeterminado de Ollama de 16 384 tokens antes de instalar el motor o de iniciarlo desde un estado detenido. Los ajustes de contexto existentes tienen prioridad. El instalador de Windows también ofrece mantener un modelo cargado 30 minutos tras cada solicitud (`OLLAMA_KEEP_ALIVE=30m`): si no, Ollama lo descarga a los 5 minutos, el siguiente comprador espera 10–15 s a que se recargue y el mercado prefiere proveedores en caliente. El instalador de Linux fija lo mismo en la unidad de Ollama que crea. En un Mac con la app de Ollama, fíjelo usted con `launchctl setenv OLLAMA_KEEP_ALIVE 30m` y reinicie Ollama. Volver a ejecutar el instalador normalmente actualiza solo el agente de Dynamis. La vía `-FullInstall` también comprueba el motor y omite los modelos ya instalados.

En un proveedor Windows, vuelva a ejecutar el instalador con `-UpdateOnly -WarmModel qwen2.5:7b` para activar la precarga del modelo instalado. Cuando Ollama está disponible y libre, Dynamis carga el modelo localmente y comunica de inmediato su estado al relé. La precarga respeta las pausas, el horario de servicio y la configuración de contexto de Ollama. Los modelos ya cargados tienen prioridad. `-WarmModel off` desactiva la precarga y las actualizaciones sin este parámetro conservan el ajuste.

### Comandos

Un proveedor habitual comparte el motor que ya tiene en marcha. Volver a ejecutar el instalador actualiza el agente.

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh     # macOS, Linux: instalar o actualizar
~/.dynamis/bin/dynamis-agent -panel                             # panel
```

```powershell
irm https://dynamis.modelmarket.dev/install.ps1 | iex           # Windows: instalar o actualizar
& "$env:LOCALAPPDATA\Dynamis\dynamis-agent.exe" -panel           # panel
```

### Proveedor aislado (modelos de nuestro almacén)

Un proveedor que acepta colocaciones de nuestro almacén de modelos ejecuta esos archivos en una instalación aislada propia: su propio Ollama en 127.0.0.1:11435 y un segundo agente con su panel en 127.0.0.1:7842, así que un agente habitual en el mismo equipo sigue en 7841. Su propio Ollama, LM Studio y agente no se tocan.

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --isolated        # macOS (sin sudo)
DYNAMIS_HOME=$HOME/.dynamis-isolated/agent DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  $HOME/.dynamis-isolated/bin/dynamis-agent -panel                                 # panel

curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --isolated   # Linux
sudo DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  /opt/dynamis/bin/dynamis-agent -panel                                            # panel
```

```powershell
# Windows, PowerShell como administrador
& ([scriptblock]::Create((irm https://dynamis.modelmarket.dev/install.ps1))) -Isolated
$env:DYNAMIS_HOME="$env:ProgramData\Dynamis\agent"; $env:DYNAMIS_PANEL_ADDR='127.0.0.1:7842'; & "$env:ProgramData\Dynamis\bin\dynamis-agent.exe" -panel
```

Desinstalación, la variante con WSL2, qué protege el aislamiento y qué no: [guía del proveedor aislado](docs/isolated-provider.es.md). Los comandos del panel para Linux y Windows aún no se han ejecutado en esos sistemas; los de macOS se ejecutaron el 2026-12-13.

## Nuestros modelos

Un modelo entra en el almacén propio del relé solo cuando su operador lo aprueba en la página `/admin`: primero una
inspección del repositorio de Hugging Face, sin descargar nada, y después la aprobación de los archivos elegidos. El
almacén fija cada archivo por SHA-256 y solo sirve a su propio relé. Por defecto, las colocaciones van solo a
proveedores del ecosistema de este hub (las GPU de confianza del operador) y solo si el dueño del equipo las permite.
Quién puede hacer qué: [docs/store-and-placements.es.md](docs/store-and-placements.es.md).

## Operar un relé

- Ejecute `docker compose up -d --build` desde este directorio. El archivo Compose incluido enlaza ambos puertos a loopback. Termine TLS en el proxy inverso y use la plantilla de Nginx de `deploy/nginx/`. Asigne a `DYNAMIS_PUBLIC_BASE` el origen HTTPS canónico.
- Ponga los ID públicos aprobados en `config/provider-ids`, uno por línea. Escriba un archivo temporal en el mismo directorio y renómbrelo en su lugar. Manténgalo legible para el contenedor del servidor. El servidor lo vuelve a leer y aplica la revocación al trabajo siguiente. Los ID de `DYNAMIS_PROVIDER_IDS` también conceden admisión. Incluya solo ID recibidos directamente de dueños que usted aprobó. Por defecto el servidor rechaza la inscripción. El desarrollo local puede activar `DYNAMIS_ALLOW_OPEN_ENROLLMENT=1`.
- Compruebe `/healthz`, `/v1/terms`, `/v1/providers` y `/market/v1/models` antes y después de desplegar. Conserve los identificadores de imagen actuales y las descargas firmadas, compare las fuentes desplegadas con `main` y revise los ID inscritos. Conserve `node-data/` y su identidad de firma entre despliegues.
- Deje `DYNAMIS_SESSION_API_KEY` sin definir en el piloto público. En un relé donde el operador haya activado sesiones de GPU, envíe la clave del operador como credencial bearer a `POST /v1/market/session`. Envíe el token de sesión devuelto como credencial bearer en Authorization a la base `/session/v1` devuelta. No registre credenciales.
- En modo de pago, use `node/node-paid.toml` para publicar la disponibilidad en la federación. Active el modo con `DYNAMIS_PILOT=0` y fije la clave pública Ed25519 del hub ModelMarket en `DYNAMIS_MODELMARKET_SIGNER_PUBKEY`. Consulte el modo en `/v1/terms`.
- Las solicitudes HTTP de inferencia se limitan a 1 MiB y las respuestas de modelos retransmitidas a 16 MiB. El relé acepta JSON y flujos de eventos y reenvía solo las cabeceras permitidas. Un proveedor recibe la carga de la inferencia y puede devolver texto generado arbitrario. Una identidad aprobada confirma el control de la clave de firma inscrita.

## Compilar y verificar

```sh
# Asigne a DYNAMIS_RELEASE_KEY la clave de publicación local, fuera del repositorio.
sh clients/agent/build.sh
cd clients/agent/dist
openssl dgst -sha256 -verify ../release-public.pem -signature SHA256SUMS.sig SHA256SUMS
shasum -a 256 -c SHA256SUMS
```

Mantenga la clave privada de publicación fuera del relé. Publique juntos en `downloads/` los cuatro binarios del agente, `SHA256SUMS`, `SHA256SUMS.sig` y `server/dynamis_server/web/install.ps1`. La plantilla de Nginx sirve desde ese directorio el instalador de Windows y la firma separada. Incluya un archivo del panel de escritorio solo si se compiló y comprobó para esa publicación. Cambiar la clave de publicación exige instaladores actualizados y distribuir la nueva clave pública por un canal de confianza.

Ejecute `PYTHONPATH=server python -m pytest -q server/tests` tras instalar los requisitos del servidor, pytest y httpx. Ejecute `go test -race ./...` y `go vet ./...` en `clients/agent`. Para el panel de escritorio, ejecute `flutter analyze` y `flutter test` en `clients/provider-app`. Compruebe las descargas firmadas y envíe un chat corto y un embedding por el relé de prueba antes de cambiar producción.

## Incorporación y búsqueda

La guía de la API es para desarrolladores que ya usan API al estilo de OpenAI. La guía del proveedor es para dueños que ejecutan Ollama o LM Studio. Las guías existen en inglés, ruso, español, francés y chino (`/use`, `/share`, `/ru/use`, `/es/share`, …), cada una con su URL rastreable, su enlace canónico y alternativas de idioma. El despliegue sirve `/robots.txt` y `/sitemap.xml`. Para evaluar la incorporación, mida las primeras llamadas correctas y los primeros proveedores aprobados que sirven un modelo.

[Notas históricas de diseño (ruso)](docs/design.ru.md) · [Licencia Apache-2.0](LICENSE) · [Seguridad](SECURITY.es.md) · [Cómo contribuir](CONTRIBUTING.es.md)
