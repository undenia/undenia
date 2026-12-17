---
title: Seguridad
description: Cómo se protege Undenia y cómo informar de una vulnerabilidad.
---

Undenia está diseñado como una herramienta de seguridad, porque funciona con privilegios elevados y su registro es sensible.

## Sensor

- De código abierto, escrito en Rust, sin ningún puerto a la escucha.
- Funciona como servicio del sistema que un usuario sin derechos de administrador no puede detener, depurar ni modificar.
- Registra cada una de sus paradas y arranques en el registro firmado. Una parada que no puede registrar (proceso terminado por un administrador, máquina apagada) aparece como latidos ausentes y una pérdida declarada.
- Guarda su clave de firma en hardware cuando está disponible (TPM, Secure Enclave).

## Datos

- Los secretos (claves de API, tokens, contraseñas) se enmascaran en el momento de la captura.
- Los contenidos grandes o sensibles se almacenan aparte y solo se encadena su huella.
- Los contenidos capturados se tratan como datos inertes, nunca se ejecutan ni se interpretan.
- En la plataforma alojada, puede aportar sus propias claves y su propio bucket de almacenamiento.

## Versiones

- Actualizaciones firmadas, verificadas antes de instalarse.
- Compilaciones reproducibles, procedencia SLSA, firmas Sigstore y lista de materiales de software (SBOM) en cada versión.

## Informar de una vulnerabilidad

Escriba a **contact@undenia.com** con una descripción, los pasos para reproducirla, las versiones afectadas y el impacto observado. No abra una incidencia pública. Acusamos recibo en un plazo de 48 horas, enviamos una primera evaluación en 7 días y coordinamos con usted la corrección y su publicación.
