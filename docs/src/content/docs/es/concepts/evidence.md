---
title: Prueba
description: Por qué un registro de Undenia es infalsificable.
---

Cada evento contiene la huella (hash SHA-256) del anterior. Modificar, eliminar o mover un solo evento cambia su huella, que deja de coincidir con la que figura en el evento siguiente: el resto de la cadena se rompe en ese punto exacto.

El sensor **firma** periódicamente la cabeza de su cadena con su propia clave Ed25519, como mínimo cada 1000 eventos o cada 10 segundos, y siempre al detenerse. Una firma demuestra qué sensor registró los eventos y que nada ha cambiado desde entonces.

Después, las huellas se **anclan** en registros independientes (Bitcoin mediante OpenTimestamps, autoridades de sellado de tiempo). Una vez anclada, una huella demuestra que el registro existía en esa forma exacta en esa fecha.

Solo se publican las huellas, nunca sus datos.

## Completitud

Una cadena puede estar intacta y tener huecos si la captura se detuvo. Undenia hace visibles esas interrupciones:

- cada sensor numera sus eventos sin huecos;
- el propio sensor registra los eventos perdidos (desbordamiento del búfer, fallo) como un evento `sensor.gap`;
- los latidos revelan un sensor que ha dejado de emitir.

## Datos personales

Los contenidos grandes o sensibles, como los prompts o el contenido de los archivos, nunca se incluyen en la cadena. Solo se encadena su huella; el contenido se almacena aparte. Por eso un dato personal puede borrarse sin romper la cadena.

Las reglas exactas están en el [formato de prueba](/es/reference/evidence-format/).
