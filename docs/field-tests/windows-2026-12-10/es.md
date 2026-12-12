# Prueba de campo de DYNAMIS en Windows con RTX 4060

[English](en.md) · [Русский](ru.md) · Español · [Français](fr.md) · [简体中文](zh.md)

El 10 de diciembre de 2026, Codex, HESTIA y ARGUS enviaron peticiones reales a un portátil Windows a través del relé público de DYNAMIS. El catálogo identificó el equipo como `windows/amd64`, con una NVIDIA GeForce RTX 4060 Laptop GPU, 8 GB de VRAM y el agente DYNAMIS `0.1.2`. Ollama ejecutó `qwen2.5:7b` para el chat y `nomic-embed-text:latest` para los embeddings.

| Cliente y condición | Entrada exacta | Respuesta observada | Tiempo |
|---|---|---|---|
| Codex, primera llamada con Qwen sin cargar | `Reply with exactly this word: CODEX_OK` | `CODEX_OK` | 52 s de extremo a extremo |
| Codex, repetición con Qwen cargado | `Reply with exactly this word: CODEX_OK` | `CODEX_OK` | 0,771 s de extremo a extremo |
| HESTIA, primer embedding | `Hello from HESTIA on Windows.` | `no answer within the hearth's 5-second fetch limit` | Se agotó el límite de 5 s de fetch |
| HESTIA, chat con Qwen cargado | `Reply with exactly HESTIA_OK` | `HESTIA_OK` en una respuesta firmada | 6 s de extremo a extremo |
| Codex, embedding directo para cargar el modelo | `Hello from HESTIA on Windows.` | Vector de 768 dimensiones | 16,345 s de extremo a extremo |
| HESTIA, embedding con el modelo cargado | `Hello from HESTIA on Windows.` | 768 dimensiones en una respuesta firmada | 6,743 s de extremo a extremo |
| CLI de ARGUS, primer intento, límite de 32 tokens de salida | `Reply exactly ARGUS_OK. No tools are needed.` | `empty answer` | 3,136 s para la llamada al modelo |
| CLI de ARGUS, segundo intento, límite de 128 tokens de salida | `What is two plus two? Answer briefly in plain text and include the result as a digit.` | `Two plus two is 4.` | 4 s de extremo a extremo, 2,558 s para la llamada al modelo |

Codex envió peticiones HTTP desde su sesión a la API del proveedor compatible con OpenAI. HESTIA utilizó el agente desplegado `dynamis.check@v1`. Su tiempo total incluye el procesamiento en HESTIA y dos llamadas de red, una para el catálogo y otra para el modelo. ARGUS ejecutó `argus ask` con el proveedor de mercado DYNAMIS y el modelo `qwen2.5:7b`. El registro identificó el proveedor Windows y consignó 2.050 tokens de entrada y 8 de salida en el intento exitoso. Entre los intentos cambiaron el texto y el límite de salida. La prueba no permite atribuir una causa a la primera respuesta vacía.

Los valores de 52, 6 y 4 s se midieron con resolución de un segundo. Las cifras decimales proceden de los tiempos HTTP o del registro de ARGUS, según se indica en la tabla. Son observaciones individuales en un portátil, que incluyen red y procesamiento. La prueba no midió la latencia exclusiva de la GPU, el consumo eléctrico, los percentiles altos de latencia ni la capacidad concurrente.

## Dónde se ejecutó el modelo

El agente Windows abrió un túnel TLS saliente hacia DYNAMIS. El relé envió las solicitudes por ese túnel y Ollama las ejecutó en la RTX 4060. Los clientes utilizaron el piloto gratuito sin una clave de API comercial de modelos. La ruta pública sigue dependiendo de la red, del relé y de un proveedor en línea. El relé y el proveedor pueden leer el contenido enviado.

## Repetición tras actualizar los nombres públicos

A las 21:14 CET del mismo día, el catálogo mostraba `dynamis-df1bb298b59f95d6ab8c` (Windows, agente 0.1.3, Ollama) y `dynamis-63a34763158190ce5311` (Apple M4, agente 0.1.1, LM Studio). Antes de la primera petición, el catálogo indicaba Qwen cargado en Mac y sin cargar en Windows. Se enviaron las mismas tres instrucciones a ambos equipos. La tabla muestra tiempos de extremo a extremo.

| Cliente | Windows RTX 4060 | Mac Apple M4 |
|---|---|---|
| Codex | `CODEX_OK` · 2,501 s | `CODEX_OK` · 1,800 s |
| HESTIA | `HESTIA_OK` · 1,556 s | `HESTIA_OK` · 1,854 s |
| ARGUS | `Two plus two is 4.` · 2,845 s | `4` · 7,054 s |

Las cabeceras de Codex identificaron al proveedor esperado, se verificaron ambas firmas Ed25519 de HESTIA y los registros de ARGUS recogieron los identificadores y los nombres nuevos. ARGUS registró 1,843 s para la llamada al modelo en Windows y 5,660 s en Mac. Los motores declararon 2.050 y 13.590 tokens de entrada, respectivamente. Comparar las GPU directamente requeriría la misma carga.

## Recuento de tokens y carga equivalente

ARGUS registra `usage.prompt_tokens` tal como lo devuelve el motor. La captura de ambas peticiones `argus ask` confirmó el mismo mensaje del usuario y nueve definiciones de herramientas idénticas. El mensaje de sistema solo varió en la línea que nombra el modelo. Sin ese campo, el JSON ocupó 49.727 bytes en Mac y 49.718 en Windows. Los motores declararon 13.590 y 2.050 tokens de entrada, respectivamente.

Insertamos el código `ORCHID927` en la mitad de entradas sintéticas. Ambos motores lo devolvieron con 1.121 y 3.239 tokens de entrada. En la entrada más larga, LM Studio declaró 5.379 tokens y devolvió el código. Ollama declaró 2.050 y perdió el código. El resultado concuerda con la configuración de 4k documentada para ese nivel de VRAM y con el truncamiento descrito por Ollama. La configuración efectiva del proceso de Windows no se leyó a distancia. Los 32.768 tokens del catálogo corresponden a la capacidad del modelo.

Realizamos cinco pares secuenciales por el mismo relé público, alternando el orden de los equipos. Cada par usó los mismos mensajes y ajustes de chat salvo el identificador de modelo, con temperatura 0, sin herramientas y con un límite de 40 tokens de salida. Los prefijos distintos redujeron la reutilización de caché. Los motores declararon el mismo número de tokens de entrada y salida dentro de cada par. Una prueba previa de completions en bruto produjo recuentos distintos y quedó fuera de la comparación.

| Prueba | Entrada | Salida | Windows RTX 4060 | Mac Apple M4 |
|---|---|---|---|---|
| 7151 | 1041 | 40 | 2,164 s | 10,579 s |
| 7152 | 1037 | 25 | 1,315 s | 9,375 s |
| 7153 | 1036 | 25 | 1,567 s | 9,269 s |
| 7154 | 1032 | 25 | 1,433 s | 9,210 s |
| 7155 | 1036 | 40 | 2,088 s | 10,294 s |

La mediana de extremo a extremo fue de **1,567 s en Windows** y **9,375 s en Mac**, una diferencia de 5,98 veces en esta prueba. El texto de respuesta coincidió en 4 de los cinco pares. En esos pares las medianas fueron de 1,500 y 9,322 s.

Windows ejecutó Qwen 2.5 7B Q4_K_M con Ollama. Mac ejecutó Qwen 2.5 7B MLX de 4 bits con LM Studio. Los tiempos incluyen los entornos instalados y el relé público. Comparar solo las GPU requeriría el mismo motor, pesos y cuantización.

[Datos de medición](matched-load.json) · [Documentación de contexto de Ollama](https://docs.ollama.com/context-length) · [Explicación del truncamiento de Ollama](https://github.com/ollama/ollama/issues/17427)

## Repetición tras configurar Ollama con 16K

El operador de Windows configuró Ollama con 16.384 tokens de contexto y la reinició. La comprobación directa en Windows insertó `ORCHID927` en la mitad de una entrada larga. Ollama declaró 13.405 tokens de entrada y devolvió `ORCHID927` en 19,460 s.

Repetimos `argus ask` con el mismo problema aritmético y nueve definiciones de herramientas. En cada plataforma, el JSON coincidía con el capturado en el ensayo anterior de esa misma plataforma.

| Ejecución | Tokens de entrada | Tokens de salida | Tiempo HTTP del modelo | Tiempo total de ARGUS | Respuesta |
|---|---|---|---|---|---|
| Windows, contexto anterior | 2.050 | 8 | 2,637 s | — | `Two plus two is 4.` |
| Windows, 16K | 13.391 | 8 | 8,904 s | 10,078 s | `2 + 2 = 4` |
| Mac, contexto existente en LM Studio | 13.590 | 2 | 28,259 s | 29,539 s | `4` |

Con 16K, Windows procesó la entrada larga que había truncado. El tiempo anterior de Windows procede del registro de intentos de ARGUS. La repetición midió por separado la llamada HTTP y la ejecución completa del CLI. La comprobación del código se ejecutó primero en Windows, así que ARGUS encontró el modelo cargado.

[Datos de medición](matched-load.json) · [Ajustes de contexto de Ollama](https://docs.ollama.com/context-length)

[Descripción de DYNAMIS](../../../README.md) · [Diagrama del ecosistema AIMarket](../../../../aimarket-protocol/ecosystem.md)


## Nueva prueba de Windows con contexto de 32K

El 11 de diciembre el operador ajustó Ollama a 32K y reanudó Dynamis. Qwen 2.5 7B recibió 22 416 y 29 126 tokens de entrada en llamadas de 17,978 y 23,322 segundos de extremo a extremo. Ambas respuestas devolvieron los marcadores del principio, el centro y el final del texto.

Un proceso aislado de ARGUS simuló la caída del Mac con un límite de 32K para el equipo de reserva. Windows procesó dos pasos con 19 definiciones de herramientas y registró 13 561 y 13 774 tokens de entrada. ARGUS encontró `weather.witness@v1` en ModelMarket y devolvió el precio de 0,002 USD en 11,524 segundos. La búsqueda se hizo sin comprar.
