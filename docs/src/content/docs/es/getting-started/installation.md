---
title: Instalación
description: Instalar el sensor de Undenia en Windows, macOS, Linux o Kubernetes.
---

:::caution[Versión temprana]
Descargue los archivos desde las [versiones de GitHub](https://github.com/undenia/undenia/releases/latest) y [compruebe su firma](https://github.com/undenia/undenia/blob/main/SECURITY.md#supply-chain). Los paquetes de Windows y macOS aún no están firmados con un certificado de editor, por lo que el sistema muestra una advertencia. En Linux, use la versión 0.1.2 o posterior: el sensor 0.1.0 no arranca, y el sensor 0.1.1 se detiene justo después de arrancar en núcleos anteriores a 6.4, como los de Ubuntu 22.04 y Debian 12.
:::

El sensor funciona como servicio del sistema. Necesita derechos de administrador para observar el sistema operativo; sus agentes, no.

| Plataforma | Paquete | Comando |
| --- | --- | --- |
| Windows 10 y 11 (x64) | MSI | Ejecutar `undenia-sensor-<version>-x64.msi` |
| macOS 13 o posterior | PKG | `sudo installer -pkg undenia-sensor-<version>-macos.pkg -target /` |
| Linux (núcleo 5.8 y glibc 2.34, o posteriores) | DEB, RPM | `sudo apt install ./undenia-sensor_<version>-1_amd64.deb` o `sudo dnf install ./undenia-sensor-<version>-1.x86_64.rpm` |
| Kubernetes | Chart de Helm | `helm install undenia undenia/sensor` (consulte [Kubernetes](/es/guides/kubernetes/)) |

## Ejecute sus agentes sin derechos de administrador

El sensor se protege para que un usuario sin derechos de administrador no pueda detenerlo, desinstalarlo ni reconfigurarlo. Si un agente se ejecuta **con** derechos de administrador, podría detener el sensor. Undenia registra una parada, o la muestra como latidos ausentes si el sensor se termina, pero no puede impedirla: la configuración más segura es una cuenta dedicada y sin privilegios para cada agente.

## Windows

El MSI instala el sensor como servicio de Windows. No instala ningún controlador de núcleo: en Windows, el sensor observa a los agentes con Event Tracing for Windows (ETW), y cada informe de estado del sensor indica este modo de captura (`capture_mode: etw`).

| Qué ocurre | Sensor de Windows |
| --- | --- |
| Procesos iniciados y terminados por un agente, con su línea de comandos | Registrado |
| Archivos abiertos, escritos, eliminados o renombrados por un agente | Registrado, a posteriori |
| Conexiones de red de un agente | Registrado |
| Eventos de modelo, MCP y aprobación enviados por los SDK | Registrado |
| Un agente que modifica los archivos, la configuración o las claves del sensor | Registrado, no impedido |
| Otro programa (por ejemplo, el terminal de un administrador) que modifica los archivos del sensor | No registrado |
| Un administrador que detiene o termina el sensor | No impedido. Una parada se registra; un sensor terminado aparece como latidos ausentes |

Los permisos de Windows impiden que un usuario sin derechos de administrador detenga, reconfigure o lea el sensor. No detienen a un administrador.

## macOS

El paquete instala el sensor como servicio del sistema (launchd). No instala **ninguna extensión del sistema** ni necesita ningún permiso especial de Apple: en macOS el sensor observa los agentes **en espacio de usuario**, tomando muestras periódicas de la lista de procesos (cada 500 ms por defecto) y de lo que tienen abierto. Cada informe de estado indica este modo de captura (`capture_mode: userspace`).

Esta captura es **parcial** y lo indica: cada evento que produce lleva `completeness: best_effort`. El verificador lo señala y la consola muestra una insignia **Captura parcial** junto al estado de la cadena. Los eventos presentes son auténticos; la ausencia de un evento no demuestra que no haya pasado nada.

| Qué ocurre | Sensor de macOS |
| --- | --- |
| Procesos iniciados y terminados por un agente, con sus argumentos | Registrado si duran lo suficiente para ser muestreados; los procesos muy cortos pueden faltar |
| Archivos abiertos o escritos por un agente | Solo los archivos que siguen abiertos al tomar la muestra |
| Archivos eliminados o renombrados por un agente | No registrado |
| Conexiones de red de un agente | Solo las conexiones que siguen abiertas al tomar la muestra |
| Eventos de modelo, MCP y aprobación enviados por los SDK | Registrado |
| Un agente que modifica los archivos del sensor | Registrado solo si se le ve escribiéndolos, no se impide |
| Un administrador que detiene o mata el sensor | No se impide. Una parada se registra; un sensor matado aparece como ausencia de latidos |

Permisos que conceder:

- la contraseña de administrador durante la instalación;
- mantener **Undenia** permitido en *Ajustes del Sistema > General > Ítems de inicio y extensiones > Permitir en segundo plano* (un perfil MDM puede imponerlo);
- se recomienda el **acceso total al disco** para `/Library/Application Support/Undenia/bin/undenia-sensor` (*Ajustes del Sistema > Privacidad y seguridad*): sin él, los cambios en Escritorio, Documentos, Descargas y otras carpetas protegidas no provocan una muestra inmediata.

Una captura más completa, basada en Endpoint Security de Apple, está prevista para una versión posterior.

## Comprobar la instalación

| Sistema | Comando |
| --- | --- |
| Linux | `sudo undenia-sensor health` |
| Windows | `sc.exe query UndeniaSensor` |
| macOS | `sudo "/Library/Application Support/Undenia/bin/undenia-sensor" health` |

En Linux y macOS, el comando termina con el código 0 cuando el sensor está en marcha. En Windows, el estado es `RUNNING`.

Siguiente paso: [primer uso](/es/getting-started/first-run/).
