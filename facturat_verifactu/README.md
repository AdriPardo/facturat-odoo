# facturaT+ VERI*FACTU para Odoo (`facturat_verifactu`)

Conecta la facturación de Odoo (`account.move`) con [facturaT+](https://seredon.com/productos/facturat), el servicio en la nube de SEREDON para VERI*FACTU. El módulo solo habla con la API remota de facturaT+: no instala facturaT+ en el servidor de Odoo.

- Odoo 17.0 y 18.0, Community y Enterprise.
- Licencia LGPL-3. Gratuito; el servicio facturaT+ se contrata aparte.
- Soporte: contacto@seredon.com

## Qué hace

| Momento | Qué pasa |
| --- | --- |
| Validar una factura o rectificativa de cliente | Queda «Pendiente» y se avisa a la tarea programada. La validación no espera a facturaT+. |
| Tarea programada (cada 5 minutos) | Envía las pendientes con `POST /api/v1/facturas`. Si facturaT+ no responde (red, 429, 5xx), reintenta con esperas de 2, 4, 8… minutos, hasta 6 horas, y lo deja tras 10 intentos. Si facturaT+ rechaza los datos (4xx), pasa a «Error» y no reintenta. |
| Respuesta de facturaT+ | Guarda el ID remoto, la huella, la URL del QR, la leyenda, el CSV de la AEAT y el modo (`dry_run`, `sandbox`, `production`). Estado «Registrada» o, cuando la AEAT acepta, «Aceptada». |
| Después | La tarea consulta el estado de las «Registradas» cada 10 minutos (cada 6 horas si la cuenta está en modo de pruebas). |
| PDF | Imprime el «QR tributario» (32 mm, corrección M) y la leyenda que devuelve facturaT+, como piden los arts. 20 y 21 de la Orden HAC/1177/2024. |
| Volver a borrador | Bloqueado mientras la factura esté registrada. Antes hay que anular su registro VERI*FACTU (solo si se emitió por error) o emitir una rectificativa. |

### Qué se envía

- `numero`: el nombre de la factura; `fecha`: la fecha de factura; `id_externo`: `odoo-<uuid de la base>-<id>`, para que reenviar no duplique.
- `tipo`: F1 si el cliente tiene NIF; F2 (simplificada) si no. Rectificativas: R1 por defecto (ajustable a R2–R4 por empresa), R5 si corrigen una simplificada; siempre por diferencias (`I`), con importes negativos y la factura rectificada. En la pestaña facturaT+ de cada factura se puede fijar otro tipo («Tipo VERI*FACTU») antes de enviarla; si no casa con el documento (una R en una factura, una F en una rectificativa), no se envía.
- `cliente`: NIF sin el prefijo `ES`; los extranjeros van con país y su identificador. El tipo se elige en la ficha del cliente («Tipo de identificación VERI*FACTU»); si se deja vacío, 02 (NIF-IVA) en la UE y 06 fuera.
- `lineas`: agrupadas por tratamiento, tipo de IVA y recargo. Las cuotas se ajustan a los apuntes de impuesto de Odoo, así que el total coincide con el de la factura. Las retenciones (impuestos negativos) no se envían.
- El tratamiento de cada impuesto (S1, S2, N1, N2, E1–E6) se elige en la ficha del impuesto. El recargo de equivalencia se detecta por nombre («recargo», «RE») o se marca a mano.

## Configuración

1. En facturaT+: **Mi cuenta > Conexión con tu programa (API) > Crear clave**. La clave (`ftk_…`) solo se muestra una vez.
2. En Odoo: **Ajustes > Contabilidad > facturaT+ (VERI*FACTU)**. Pega la clave (campo solo para administradores) y pulsa **Probar conexión**. Avisa si el NIF de la empresa no es el de la cuenta de facturaT+.
3. Opcional: desactiva el envío automático y usa el botón **Enviar a facturaT+** en cada factura.

Cada empresa de Odoo tiene su propia URL y su propia clave.

## Convivencia con otros módulos

Para que una factura no se registre dos veces en la AEAT:

- Si en la empresa está activado el Veri*Factu propio de Odoo (`l10n_es_edi_verifactu`, incluido en Community 17 y 18), el módulo no envía.
- Si está instalado alguno de `l10n_es_edi_verifactu`, `l10n_es_verifactu_oca`, `l10n_es_verifactu`, `l10n_es_facturae_verifactu`, `l10n_es_edi_sii`, `l10n_es_aeat_sii_oca`, `l10n_es_edi_tbai`, `l10n_es_ticketbai`, `l10n_es_ticketbai_api`, no envía hasta que un administrador marque en Ajustes que ese módulo no se usa para esa empresa.

## Seguridad

- La clave se guarda en `res.company` con `groups="base.group_system"`. Se muestra como contraseña y viaja solo en la cabecera `Authorization: Bearer`.
- El cliente HTTP exige HTTPS (salvo `localhost` para desarrollo) y borra la clave de cualquier texto de error que venga del servidor. Los registros solo anotan método, ruta, código y tiempo.
- `facturat.log` guarda cada llamada sin la clave, con regla por empresa. La anulación (`facturat.cancel.wizard`) es solo para gestores contables.

## Límites conocidos

- Un solo IVA por línea (más el recargo).
- La empresa debe llevar la contabilidad en euros.
- Los tiques del Punto de Venta sin factura no pasan por aquí.
- Anular un registro exige que la AEAT ya conozca el alta; en modo `dry_run` facturaT+ lo rechaza.
- La cuenta de facturaT+ necesita la API: incluida en la prueba gratuita y en los planes Esencial y Profesional.

## Pruebas

```bash
# Desde integraciones/odoo, con Docker y PostgreSQL en la red "odoonet"
python3 scripts/preparar_version.py 17.0 /tmp/build17
docker run --rm --network odoonet -e HOST=pg -e USER=odoo -e PASSWORD=odoo \
  -v /tmp/build17:/mnt/extra-addons:ro odoo:17.0 -- -d prueba17 -i facturat_verifactu \
  --test-enable --test-tags=/facturat_verifactu --stop-after-init --without-demo=all
```

25 pruebas (`tests/test_facturat.py`) con la API simulada: envío, error sin reintento, reintentos con espera creciente, abandono, multiempresa, permisos de la clave, regla de registros por empresa, que la clave no salga en registros ni mensajes, desglose con recargo y exentas, rectificativas, simplificadas, clientes extranjeros, tipo por factura, módulos en conflicto, anulación, modo de pruebas y prueba de conexión.

## Traducciones

`i18n/facturat_verifactu.pot` se exporta de Odoo (`--i18n-export`). `i18n/es.po` se genera con `scripts/traduccion_es.py`, que falla si queda algún texto sin traducir.
