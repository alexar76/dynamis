# Política de seguridad

[English](SECURITY.md) · [Русский](SECURITY.ru.md) · **Español** · [Français](SECURITY.fr.md) · [简体中文](SECURITY.zh.md)

## Informar de una vulnerabilidad

Escriba a **qwezzy721@gmail.com** con «DYNAMIS security» en el asunto. No abra un issue público para una vulnerabilidad. Indique qué encontró, cómo reproducirlo y qué gana un atacante. Leemos cada informe y respondemos por correo; denos tiempo para corregir el problema antes de publicarlo.

Dentro del alcance: el servidor de relé (`server/`), el nodo de federación (`node/`), el agente del proveedor y su panel local (`clients/agent/`), el panel de escritorio (`clients/provider-app/`), los instaladores (`server/dynamis_server/web/install.ps1`, `install.sh`) y el relé público https://dynamis.modelmarket.dev.

Fuera del alcance: el contenido de las respuestas de los modelos; la carga que simplemente agota un piloto gratuito; hallazgos que requieren la cuenta, el token o la clave de firma del propio proveedor.

## Qué protege DYNAMIS y qué no

- **Las solicitudes no son confidenciales.** El relé y el equipo del proveedor pueden leer cada solicitud y respuesta. Envíe al mercado abierto solo datos públicos o sintéticos.
- **El equipo del proveedor.** El agente no abre ningún puerto a la red: mantiene un único túnel TLS saliente. Solo responde a cuatro rutas (models, chat, completions, embeddings), reconstruye el cuerpo de cada solicitud desde una lista blanca (allowlist): solo texto, tamaños acotados, `max_tokens` forzado; sirve solo modelos del tipo correcto y, con LM Studio, solo los que el dueño cargó. Rechaza servir un motor accesible desde la red. Las respuestas se limitan a 16 MiB y las solicitudes terminan a los 5 minutos.
- **Aislamiento.** El agente se ejecuta con el usuario del dueño. En macOS, dentro de un perfil de sandbox que limita archivos y red; en Linux, bajo systemd con el sistema en solo lectura.
- **El panel local** escucha solo en 127.0.0.1, requiere el token del directorio de Dynamis del dueño, rechaza solicitudes cuyo Host no es local (DNS rebinding) y no puede incrustarse en marcos.
- **Descargas.** Los instaladores verifican un manifiesto SHA-256 firmado con una clave pública fijada y luego cada archivo contra el manifiesto. En Windows, el instalador de Ollama solo se ejecuta con una firma válida de Ollama; en macOS, solo si codesign y Gatekeeper lo aceptan.
- **Admisión.** El relé solo admite identidades de proveedores aprobadas por su operador; una identidad es la propia clave de firma del proveedor.

## Versiones soportadas

El piloto sigue `main`. Las correcciones de seguridad llegan ahí y al relé público; aún no hay ramas de versiones mantenidas.
