# Proveedor DYNAMIS aislado: guía breve

[English](isolated-provider.md) · [Русский](isolated-provider.ru.md) · [Français (court)](isolated-provider.fr.md) · [中文（简明）](isolated-provider.zh.md)

Un proveedor que acepta colocaciones ejecuta archivos de nuestro almacén de modelos. Las firmas y las sumas SHA-256
prueban que el archivo es el publicado en Hugging Face, no que sea inofensivo: los analizadores GGUF ya han tenido
fallos de memoria. Por eso el agente **y** el motor corren donde sus archivos, claves y red local quedan fuera de
alcance. Desde el agente 0.2.1 las colocaciones solo llegan a un proveedor que declara aislamiento.

Esta es una guía breve. La guía completa, con lo que el aislamiento protege y lo que no, cómo cerrar la red local y
qué hacer ante una sospecha de compromiso, está en inglés ([isolated-provider.md](isolated-provider.md)) y en ruso
([isolated-provider.ru.md](isolated-provider.ru.md)).

## Qué instala cada sistema

- **Linux:** dos servicios de sistema, `dynamis-engine` (su propio Ollama en 127.0.0.1:11435) y `dynamis-agent`, con
  usuarios dinámicos, sin acceso a `/home` y sin red privada.
- **macOS:** su propio Ollama firmado por Ollama y un segundo agente en `~/.dynamis-isolated`, cada uno como
  LaunchAgent bajo un perfil `sandbox-exec` que parte de «denegar todo». Sin sudo.
- **Windows:** un servicio, `DynamisProvider`, con cuenta virtual, SID restringido, privilegios mínimos, una regla de
  cortafuegos contra las redes privadas y su propio Ollama en `C:\ProgramData\Dynamis`. Con `-Wsl`, en cambio, una
  distribución WSL2 propia.

Su propio Ollama, LM Studio y su agente DYNAMIS habitual no se tocan.

## Comandos

Cada agente aislado tiene su panel en **127.0.0.1:7842**; un agente habitual en el mismo equipo sigue en 7841. El
comando del panel abre el navegador con el token de este equipo, o imprime la dirección si no hay navegador. Volver a
ejecutar el instalador actualiza la instalación y conserva la identidad del proveedor y los modelos colocados.

**macOS** (sin sudo):

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --isolated            # instalar o actualizar
DYNAMIS_HOME=$HOME/.dynamis-isolated/agent DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  $HOME/.dynamis-isolated/bin/dynamis-agent -panel                                     # panel
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --uninstall-isolated  # desinstalar
```

**Linux** (root):

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --isolated            # instalar o actualizar
sudo DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  /opt/dynamis/bin/dynamis-agent -panel                                                     # panel
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --uninstall-isolated  # desinstalar
```

**Windows** (PowerShell como administrador). Instalar o actualizar:

```powershell
& ([scriptblock]::Create((irm https://dynamis.modelmarket.dev/install.ps1))) -Isolated
```

Panel. La carpeta `C:\ProgramData\Dynamis` solo la leen SYSTEM, los administradores y el propio servicio, así que
también hace falta PowerShell como administrador:

```powershell
$env:DYNAMIS_HOME="$env:ProgramData\Dynamis\agent"; $env:DYNAMIS_PANEL_ADDR='127.0.0.1:7842'; & "$env:ProgramData\Dynamis\bin\dynamis-agent.exe" -panel
```

Desinstalar: la misma línea de instalación con `-UninstallIsolated` en lugar de `-Isolated` (`-Purge` borra también la
clave del proveedor).

**Windows con WSL2** (`-Isolated -Wsl`). El comando del panel imprime la dirección; ábrala en el navegador de Windows,
porque WSL reenvía 127.0.0.1 a Windows por defecto:

```powershell
wsl -d dynamis -u root -- env DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 /opt/dynamis/bin/dynamis-agent -panel
```

Notas:
- Desde 0.2.7 cada instalador imprime al final el comando de su panel. Antes de 0.2.7 los agentes de Linux y WSL
  tenían el panel en 7841; volver a ejecutar el instalador lo pasa a 7842.
- El servicio de Windows se instala en un Windows que no está en inglés desde 0.2.8. El instalador 0.2.7 nombraba
  el grupo Administradores en inglés y se detenía en un Windows ruso con `IdentityNotMappedException`; 0.2.8 usa SID
  conocidos. Ejecutar el instalador 0.2.8 sobre esa instalación a medias la completa y conserva el Ollama ya descargado.
- Los comandos de macOS se ejecutaron en un Mac M4 el 2026-12-13. Los comandos del panel para Linux, Windows y WSL
  siguen las rutas de los instaladores y aún no se han ejecutado en esos sistemas.

## Versiones

Las colocaciones requieren el agente 0.2.4 o posterior (exige la firma del propietario en cada modelo colocado; la
0.2.5 comprueba además que el motor conversa con la plantilla del agente), Ollama 0.17.1 o posterior y una de estas
instalaciones aisladas. Con un agente anterior los instaladores dejan las colocaciones desactivadas.
