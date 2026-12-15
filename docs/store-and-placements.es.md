# Nuestro almacén de modelos y las colocaciones: quién puede hacer qué

[English](store-and-placements.md) · [Русский](store-and-placements.ru.md) · [Français](store-and-placements.fr.md) · [中文](store-and-placements.zh.md)

Un relé de DYNAMIS puede guardar modelos en su propio almacén y colocarlos en las GPU de los proveedores. Por defecto,
ambas cosas funcionan dentro del ecosistema de un hub y están cerradas para todos los demás.

## Por defecto

- **Las colocaciones solo van a proveedores del ecosistema de este hub.** Son los proveedores que el operador del relé
  marcó como de confianza en la página `/admin` del relé. Los demás proveedores, incluidos los nuevos en periodo de
  prueba, no reciben colocaciones.
- **El operador puede abrir las colocaciones a cualquier proveedor** con `DYNAMIS_PLACEMENT_SCOPE=open`. Es una
  decisión deliberada, no el valor por defecto.
- **La decisión sigue siendo del dueño del equipo.** Una colocación llega a un equipo solo si su agente se ejecuta con
  `-accept-placements on` y declara cómo está aislado, con `-isolation machine`, `vm` o `user` (agente 0.2.1 o
  posterior). Los instaladores aislados lo configuran; véase [isolated-provider.md](isolated-provider.md) (en inglés).

## Quién ve el almacén

- **Solo su propio relé y el operador mediante `/admin`.** Para listar los modelos y leer sus manifiestos hace falta el
  token de administración del almacén. Lo tiene el relé y nunca se publica.
- **Los archivos de modelo requieren un token de colocación.** El relé lo emite para un modelo y un proveedor, válido
  como máximo 6 horas. Las versiones anteriores podían marcar un modelo como público; esa opción ya no existe.
- **Público:** solo la clave pública de firma del almacén (`/store/v1/key`), con la que los proveedores verifican los
  manifiestos, y una respuesta de estado de una línea.

## Cómo entra un modelo en el almacén

Un modelo entra en el almacén solo con la aprobación del operador en `/admin`. La página está protegida con la
contraseña del operador.

1. **Inspeccionar.** El operador introduce un repositorio de Hugging Face, por ejemplo
   `Qwen/Qwen2.5-0.5B-Instruct-GGUF`. El almacén lee la ficha del modelo y la lista de archivos: el commit, la licencia,
   si el modelo es de acceso restringido, y el tamaño y el tipo de cada archivo. **No se descarga ningún archivo de modelo**; el texto de la licencia se lee para su comprobación (abajo). Para cada
   archivo de pesos, la página muestra la memoria de GPU que necesita y en cuántas GPU del ecosistema cabe.
2. **Aprobar.** El operador elige un archivo de pesos y los archivos adicionales que quiera, da nombre al modelo y
   confirma la licencia.
3. **Descargar.** El almacén descarga exactamente esos archivos en el commit inspeccionado. Comprueba cada archivo con
   el registro del propio Hugging Face (el SHA-256 de LFS, o el hash git blob para archivos pequeños), fija cada archivo
   por SHA-256 y firma el manifiesto con su clave. El manifiesto registra quién lo aprobó y cuándo.

Lo que el almacén rechaza:
- **Formatos pickle** (`.bin`, `.pt`, `.pth`, `.ckpt`, `.pkl` y similares): ejecutan código al cargarse.
- **Modelos restringidos sin acceso:** solo se descargan si la cuenta de Hugging Face del almacén aceptó las
  condiciones y su token está configurado.

**Nada más puede añadir un modelo.** Ni un proveedor, ni un comprador, ni el relé por su cuenta. La antigua llamada de
descarga directa responde `410`.

## Lo que los proveedores pueden y no pueden hacer

**Los proveedores pueden:**
- permitir o rechazar colocaciones, elegir su aislamiento y limitar el disco dedicado a modelos;
- recibir modelos solo de este almacén. El agente verifica la firma del almacén y el SHA-256 de cada archivo antes de
  que su motor vea el archivo;
- retirar un modelo colocado.

**Los proveedores no pueden:**
- añadir modelos al almacén ni iniciar una descarga desde Hugging Face a través de DYNAMIS;
- listar el almacén;
- obtener un modelo que no se les haya colocado.

El motor de un proveedor puede seguir ejecutando modelos que su dueño instaló en él fuera de DYNAMIS. Son modelos
propios del dueño, no colocaciones. Con `-placed-only on`, el agente solo sirve modelos colocados.

## Las respuestas se venden en la federación; los modelos se quedan dentro

- **Respuestas.** Las capacidades de inferencia de LLM siguen visibles e invocables en toda la federación, como
  antes, según el ajuste de listado en la federación que ya existe.
- **Modelos.** Los archivos de modelo nunca salen del perímetro de este hub.
- **Modelos colocados.** Un modelo colocado atiende a compradores externos solo si el operador autorizó la venta de
  sus respuestas según su licencia (abajo). Si no, solo sirve a este hub.

## La comprobación de licencia antes de aprobar

Cuando el operador inspecciona un modelo, dos comprobaciones leen su licencia.

1. **Reglas.** Las reglas leen el id de la licencia. Las licencias permisivas (`apache-2.0`, `mit` y otras) permiten
   vender. Las licencias comunitarias (Llama, Gemma, Qwen) lo permiten con sus propias condiciones. Los id o nombres
   que indican uso no comercial o de investigación (`*-nc`, «research licence») lo prohíben. Lo demás queda como
   «no está claro».
2. **Analizador.** El analizador lee el texto de la licencia y responde permitido, no permitido o no está claro, con
   sus razones y las cláusulas en que se basa.
   - Es cualquier servicio compatible con OpenAI configurado en `/admin`: URL base, modelo y clave de API. DeepSeek
     es el predeterminado.
   - La clave se queda en el relé y solo se muestra enmascarada.
   - Se puede desactivar, y «Llamada de prueba» comprueba otro proveedor sin guardarlo.
   - Solo se le envía el texto público de la licencia.

Si cualquiera de las dos dice no permitido, el veredicto es no permitido: un analizador que no vio el texto de la licencia no puede anular un id que indica uso no comercial. Ambas comprobaciones son un consejo. Decide el operador, modelo por modelo:

| Decisión | Efecto |
|---|---|
| **vender** | El modelo se coloca y sus respuestas se venden en el mercado abierto. |
| **solo interno** | El modelo se coloca solo para este hub y nunca se ofrece a la venta fuera. |
| **bloqueado** | El modelo no se coloca. |

Por defecto la decisión sigue el veredicto: **vender** si la venta está permitida, **bloqueado** en otro caso. El
operador puede cambiarla en cualquier momento. Cada decisión queda registrada con hora y dirección.

## La comprobación de estructura

El almacén comprueba cada archivo GGUF antes de firmar el manifiesto. Un archivo que no la supera no se guarda. La
comprobación lee la cabecera con límites en cada contador, longitud de cadena y desplazamiento de tensor, así que
detecta archivos malformados del tipo que hacía fallar a los analizadores de GGUF. También rechaza una plantilla de
chat incrustada que intenta llegar al código, como `__globals__` o `popen`: es el patrón de escape del sandbox de
Jinja de CVE-2024-34359.

La comprobación no carga el modelo en un motor. Está prevista una carga de prueba en un sandbox.

## Acceso a la administración y registro

- **Direcciones permitidas.** `/admin` y todas las llamadas de operador pueden limitarse a direcciones o redes de una
  lista fijada en `/admin`. Una lista vacía significa cualquier dirección. La lista siempre conserva la dirección de
  quien la guarda.
- **Registro.** Las aprobaciones, decisiones de venta, ajustes, colocaciones y borrados se registran con hora y
  dirección, y el registro se muestra en `/admin`.

## Qué protege a un proveedor que acepta colocaciones (agente 0.2.3)

- **Solo el almacén de este hub.** El agente acepta una colocación solo si la firma la clave del almacén fijada en su
  compilación, y solo desde el propio host de este relé. Las claves y direcciones de almacén que el dueño enumere en
  los ajustes del agente ya no cuentan. Los agentes hasta la 0.2.2 todavía las aceptaban.
- **Nuestra plantilla de chat.** El almacén detecta la familia de plantilla del modelo (ChatML, Llama 3, Mistral,
  Gemma) y la firma en el manifiesto. El agente crea el modelo con su propia plantilla revisada, así que la plantilla
  incrustada en el archivo nunca se usa. Una familia desconocida se rechaza. Un Ollama reciente aún puede elegir la plantilla incrustada en el
  GGUF en lugar de la del modelo (visto en 0.40.22). Por eso los instaladores aislados arrancan el motor con
  `OLLAMA_GO_TEMPLATE=1`, y desde la 0.2.5 el agente pregunta al motor qué plantilla eligió (`/api/show`,
  `template_source`). Si no es la nuestra, retira el modelo.
- **Qwen3 y Qwen3.5** (agente 0.2.10 o posterior). Una plantilla ChatML que puede razonar en un bloque `<think>` es su
  propia familia, `qwen3`. La plantilla del agente abre la respuesta con un bloque `<think>` vacío, la forma del propio
  Qwen de desactivar el razonamiento: sin él, Qwen3.5-9B gastó 200 tokens razonando antes de responder con una palabra.
  Los agentes anteriores rechazan esta familia.
- **Llamadas a herramientas en Qwen3.5** (agente 0.2.14 o posterior). La plantilla `qwen3` ofrece herramientas en la
  forma de la plantilla propia de Qwen3.5 (`<tool_call><function=…><parameter=…>`), y el modelo se crea con el
  analizador integrado `qwen3.5` de Ollama, que devuelve las llamadas como `tool_calls` de OpenAI. Ese analizador es
  código de Ollama; nada viene del archivo. El motor informa entonces `template_source: parser`, y el agente lo acepta
  solo con exactamente ese analizador y sin renderizador. Cada petición de chat a ese modelo va con
  `reasoning_effort: "none"`. Sin ello, el analizador archiva la respuesta como razonamiento y el contenido llega vacío.
  Por la misma razón el modelo responde solo en `/v1/chat/completions`. Antes de anunciarlo, el agente le ofrece una
  herramienta y espera la llamada. Los modelos colocados por 0.2.10–0.2.13 se crean de nuevo con la plantilla nueva al
  arrancar 0.2.14, a partir de los pesos que ya tiene el motor; no se descarga nada. Antes de 0.2.14 la plantilla no
  tenía sección de herramientas, el motor no declaraba soporte de herramientas y los pasos de los agentes no
  encontraban oferta. Una plantilla ChatML con razonamiento sin la forma XML de herramientas se llama `qwen3-plain` en
  el almacén y conserva la plantilla anterior, sin herramientas.
- **Un modelo de chat colocado sigue cargado** (agente 0.2.11 o posterior). Con Ollama, el agente carga el modelo de
  chat colocado más reciente cuando no hay ninguno cargado y, mientras espera compradores, lo vuelve a pedir una vez por
  minuto, para que Ollama reinicie su propio temporizador keep-alive en lugar de descargarlo. Qwen3.5-9B en frío tardó
  50 s en cargarse en un M4, más de lo que esperan algunos clientes. Con el proveedor en pausa o fuera de su horario, el
  agente deja de pedirlo y Ollama libera la memoria como antes. El `-warm-model` del propietario tiene prioridad. Desde
  0.2.12, un modelo de embeddings colocado en memoria ya no impide recuperar el modelo de chat: en una GPU pequeña una
  petición de embedding puede expulsar el modelo de chat, y el agente lo vuelve a cargar.
- **Los modelos de embeddings colocados también siguen cargados** (agente 0.2.14 o posterior). Con el modelo de chat en
  memoria, el agente carga a su lado cada modelo de embeddings colocado y lo vuelve a pedir una vez por minuto mientras
  espera. Cada carga en frío en el M4 del propietario compilaba sombreadores Metal durante 36–68 s. La comprobación de
  HESTIA se rinde a los 12 s y Ollama abandona entonces la carga, así que un modelo de embeddings descargado por
  inactividad no volvía solo. Si cargarlo expulsa al modelo de chat (una GPU que solo admite uno de los dos), el agente
  deja de cargarlo por adelantado durante una hora.
- **Contexto de los modelos de chat colocados** (agente 0.2.15 o posterior). Si nada lo fija, Ollama elige el contexto
  de un modelo según la memoria total de la GPU: 4096 tokens por debajo de 23 GiB, así que el M4 del propietario y el
  portátil con RTX 4060 servían Qwen3.5-9B con 4096, poco para un ciclo con herramientas. El agente escribe ahora
  `num_ctx` en cada modelo de chat colocado, al colocarlo y al arrancar: el mayor de 32768, 16384 y 8192 para el que el
  modelo fue entrenado y cuya caché K/V cabe en la memoria de la GPU junto con los pesos de todos los modelos colocados
  y 0,75 GiB para el motor (en una tarjeta dedicada, toda su memoria; en un Mac, el 75 % de la memoria unificada que la
  GPU puede reservar). El tamaño de la caché sale de `model_info` del motor: Qwen3.5 la guarda solo en una capa de cada
  cuatro, así que 32K cuesta 1 GiB y cabe en el portátil de 8 GB junto a nomic. Si no cabe nada, queda la elección del
  motor.
- **Las cargas se esperan** (agente 0.2.15 o posterior). El agente espera hasta 30 minutos una carga que pidió. Con un
  límite de 5 minutos, un Mac muy cargado abandonaba mientras se compilaban los shaders de Metal, Ollama dejaba la carga
  abandonada en marcha y el siguiente intento iniciaba otra.
- **Descargas por cuatro conexiones** (agente 0.2.13 o posterior; 0.2.12 fallaba con HTTP/2). Un archivo de 64 MB o más llega por cuatro
  conexiones HTTP/1.1 a la vez, cada una con su propio rango de bytes. Un registro junto al archivo `.part` guarda hasta
  dónde llegó cada rango, así que tras un corte o un reinicio cada rango sigue donde se detuvo y reintenta por su cuenta.
  Al final se calcula el SHA-256 del archivo entero y se compara con el manifiesto firmado. Un solo flujo hacia una
  conexión doméstica iba muy por debajo de la línea: Qwen3.5-9B llegó a 0,81 MB/s a un Mac y a 0,45 MB/s a un portátil
  con Windows. Se conserva el archivo `.part` que haya dejado un agente anterior.
- **Modelos de embeddings** (agente 0.2.9 o posterior). El almacén firma el tipo con el que se aprobó el modelo. Un
  modelo de embeddings no conversa, así que no lleva plantilla de chat y su manifiesto no puede nombrar una. Antes de
  anunciarlo, el agente pide al motor un embedding en lugar de un token y lo anuncia como modelo de embeddings. Los
  agentes anteriores a 0.2.12 leían solo 4 KB de esa respuesta. nomic-embed-text-v1.5 responde con 768 números, unos
  15 KB, así que esos agentes volvían a retirar el modelo. Coloque modelos de embeddings en 0.2.12 o posterior.
- **Versión mínima del motor.** Las colocaciones solo se ejecutan en Ollama 0.17.1 o posterior: ahí está corregida la
  CVE-2026-7482, una lectura fuera de límites en el heap al analizar tensores GGUF, y la 0.1.46 corrigió la
  CVE-2024-39720. No hay colocaciones en LM Studio. El agente no puede comprobar su runtime de llama.cpp, y las CVE
  recientes del analizador GGUF de llama.cpp (CVE-2026-131828, CVE-2026-131830) no indican una versión corregida. La
  comprobación de estructura del almacén detecta antes esa clase de fallos.
- **Archivos.** Ninguna ruta absoluta ni con `..`. Cada archivo debe quedar dentro de la carpeta de su modelo. Hay
  límites de 64 GB por archivo y 128 GB por modelo.
- **Fallos.** El agente pide un token antes de anunciar un modelo colocado. Un modelo que el motor no puede ejecutar se
  retira de inmediato. Un fallo del motor al servir un modelo colocado retira la colocación y se notifica al relé.
- **Instalaciones aisladas, cada una con un comando.**

  | Sistema | Qué se ejecuta y dónde | Nivel |
  |---|---|---|
  | Linux | servicios systemd con cuentas que crea systemd (`user`) | una cuenta aparte más un sandbox de archivos y dispositivos |
  | macOS | motor y agente en un sandbox dentro de su cuenta (`sandbox`) | aproximadamente una cuenta aparte, más débil que una VM |
  | Windows | un servicio con su propia cuenta virtual, un SID de escritura restringida y una regla de cortafuegos (`user`) | una cuenta aparte |

  Ninguna toca su propio Ollama, LM Studio, WSL o Docker. Véase [isolated-provider.md](isolated-provider.md)
  (en inglés).

## Quién firma un modelo colocado (agente 0.2.4)

Dos firmas, desde dos lugares:

1. **El almacén** comprueba los archivos frente a Hugging Face, revisa la estructura GGUF y firma el manifiesto con su
   propia clave. Esa clave está en el servidor. Tras la aprobación de un administrador y esas comprobaciones, el modelo
   queda **pendiente de firma**. El relé no coloca nada que esté pendiente de firma.
2. **El dueño** firma en su propio Mac, con una clave de firma de modelos que solo existe allí y en una copia de
   seguridad en el disco del dueño. El comando `dynamis-store sign` ([clients/store-sign](../clients/store-sign/README.md)):
   - lista los modelos pendientes (repositorio, commit, tamaño, SHA-256 de cada archivo, licencia, familia de
     plantilla, comprobación de estructura);
   - deduce todo de los bytes firmados por el almacén, no de lo que dice el servidor;
   - comprueba cada archivo frente a Hugging Face directamente desde el Mac, en el commit del manifiesto: compara el
     SHA-256 y el tamaño de LFS, y descarga y calcula el hash de los archivos pequeños. Cualquier discrepancia, un
     archivo ausente, otra licencia en la ficha del modelo, la falta de familia de plantilla o de comprobación de
     estructura impide la firma;
   - pregunta s/n por cada modelo y envía la firma por el punto de administración autenticado del relé.

El agente 0.2.4 coloca un modelo solo con ambas firmas. La clave pública del dueño está fijada en la compilación del
agente, y la propia versión se firma con la clave de versiones del dueño, fuera de línea. La firma del almacén sola ya
no basta.

**Lo que un servidor comprometido todavía puede hacer:**
- rechazar, retrasar o retirar colocaciones, y ver qué proveedor sirve qué modelo;
- leer las peticiones del nivel provider-visible mientras las enruta, como antes. Las peticiones selladas siguen
  selladas;
- colocar en agentes 0.2.3 y anteriores cualquier cosa firmada con su propia clave, porque esos agentes solo comprueban
  la clave del almacén. Los proveedores deben actualizar a 0.2.4;
- ocultar la lista de revocación del dueño a los agentes que aún no la han recibido. Los agentes 0.2.12 y posteriores
  guardan cada entrada recibida, así que un servidor no puede deshacer una revocación para ellos.

**Lo que no puede hacer con el agente 0.2.4:**
- hacer que un proveedor ejecute un modelo, un archivo o una lista de archivos que el dueño no firmó: el SHA-256 de
  cada archivo está dentro del manifiesto firmado y el agente comprueba cada uno;
- cambiar la familia de plantilla, el commit de origen o la licencia de un modelo firmado;
- falsificar la firma del dueño: la clave no está en ningún servidor;
- sustituir el agente: las versiones se firman con la clave de versiones fuera de línea.

## Retirar una firma (agente 0.2.12)

El dueño revoca con la misma clave sin conexión:
- `dynamis-store revoke -model ID -reason TEXTO` revoca la compilación actual del modelo;
- `-model ID -digest sha256:…` revoca una compilación concreta;
- `-key owner-…` revoca todos los modelos que firmó esa clave (por ejemplo, si la clave se perdió).

El comando lee la lista actual del relé y la comprueba con las claves fijadas del dueño. Después añade la entrada con un
número de serie mayor, pregunta s/n, firma la lista entera en el Mac y la entrega al endpoint de administración del
relé. El mensaje firmado es `dynamis-owner-revocation/1\n` seguido de los bytes exactos de la lista.

**Qué ocurre después:**
- **El relé** (`POST /v1/operator/revocations`) acepta una lista solo si la firma es válida, el número de serie es
  mayor y repite todas las entradas anteriores. Una revocación no se puede deshacer.
- El relé rechaza las colocaciones nuevas que cubre la lista y retira las ya hechas. Envía la lista a todos los agentes
  conectados y a cada agente que se conecta.
- Cualquiera puede leer la lista, junto a las claves fijadas, en `GET /v1/owner/revocations`.
- **Los agentes 0.2.12 y posteriores** comprueban la firma con las claves del dueño fijadas en su compilación y guardan
  cada entrada en `revocations.json`. Rechazan una colocación que la lista cubre, antes de la descarga y otra vez antes
  de anunciarla.
- Eliminan del motor y del disco los modelos colocados que cubre la lista. Un modelo colocado antes de 0.2.12 no tiene
  clave registrada, así que una revocación de clave también lo elimina.
- **Los agentes anteriores** ignoran la lista. La retirada del relé sigue quitando sus modelos, pero aceptarían la misma
  compilación de nuevo de un servidor que ignore la lista.

## Niveles de privacidad

No cambian; véase [private-models.md](private-models.md) (en inglés).
- **provider-visible:** el proveedor puede leer las solicitudes que atiende.
- **Sellado de extremo a extremo:** el relé no puede leer la solicitud; el proveedor sí.
- **confidential:** una VM AMD SEV-SNP atestada con una GPU NVIDIA de computación confidencial. Ningún proveedor tiene
  este nivel todavía.

## La página de administración

`https://<relé>/admin`, protegida con la contraseña del operador. El operador fija la contraseña él mismo en los
ajustes de operador del relé (`DYNAMIS_ADMIN_PASSWORD`).

- **Proveedores:** confiar en una GPU (así entra en el ecosistema) y elegir quién puede usarla.
- **Modelos:** inspeccionar, aprobar y seguir una descarga; borrar un modelo del almacén.
- **Colocaciones:** colocar un modelo en una GPU del ecosistema que acepte colocaciones, seguir su estado y retirarlo.
  Mientras un modelo se descarga, su fila muestra una barra de progreso, cuánto ha llegado del total, la velocidad del
  último minuto y el tiempo restante, y se actualiza cada 5 s. Una colocación fallida muestra su error.
