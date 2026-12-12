# Cómo contribuir

[English](CONTRIBUTING.md) · [Русский](CONTRIBUTING.ru.md) · **Español** · [Français](CONTRIBUTING.fr.md) · [简体中文](CONTRIBUTING.zh.md)

Gracias por ayudar a mejorar **DYNAMIS**: GPU y modelos compartidos por sus dueños, servidos a través de un solo relé.

## Antes de empezar

- Lea el [README](README.es.md), sobre todo lo que el piloto no promete: las solicitudes no son confidenciales y la disponibilidad depende de quién esté en línea.
- Prefiera pull requests pequeños y concretos. Un cambio en la protección del agente, el enrutamiento del relé o un instalador necesita una prueba que antes habría fallado.
- Un problema de seguridad se comunica por correo, no en un issue: vea [SECURITY.es.md](SECURITY.es.md).

## Desarrollo y pruebas

```sh
# servidor de relé
pip install -r server/requirements.txt pytest httpx
PYTHONPATH=server python -m pytest -q server/tests

# agente del proveedor (Go, solo biblioteca estándar)
cd clients/agent && go vet ./... && GOOS=windows go vet ./... && go test -race ./...

# panel de escritorio (Flutter)
cd clients/provider-app && flutter analyze && flutter test
```

La CI ejecuta los mismos comandos en cada push y pull request.

## Qué aceptamos

- Correcciones que mantienen seguro el equipo del proveedor: las listas blancas (allowlist) siguen siéndolo, el motor sigue en loopback, el panel sigue siendo local.
- Cambios de enrutamiento y carga con una prueba del caso que corrigen (un proveedor ocupado, una solicitud pesada, un informe de carga obsoleto).
- Documentación en los cinco idiomas (inglés, ruso, español, francés, chino) cuando un cambio altera lo que lee el usuario.
- Textos honestos: ninguna promesa de privacidad, pagos o disponibilidad que el piloto no ofrezca.

## No suba al repositorio

- Claves y tokens: la clave de publicación, la clave de firma de un proveedor, `app-token`, `node-data/`, `.env`.
- Binarios compilados (`clients/agent/dist/`) ni el directorio de descargas.
- Nombres de personas reales, hosts privados o identidades de proveedores que no sean públicas.

## Licencia

Al contribuir, acepta que sus aportaciones se licencian bajo la [Licencia Apache 2.0](LICENSE).
