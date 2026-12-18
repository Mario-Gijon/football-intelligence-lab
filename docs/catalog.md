# Captura y procesamiento del catálogo

La captura parcial original y sus enlaces se conservan. La Jornada 36 ya está guardada en `catalog_17073_53271_round36_validation.har` y su archivo de enlaces correspondiente. El recopilador no sobrescribe un HAR ni un archivo de enlaces existente. Para recuperar las tres vistas pendientes, ejecutar desde la raíz:

```bash
env -u WAYLAND_DISPLAY -u OZONE_PLATFORM -u ELECTRON_OZONE_PLATFORM_HINT XDG_SESSION_TYPE=x11 \
  xvfb-run -a -s "-screen 0 1366x768x24" \
  .venv-sofascore/bin/python acquisition/collect_catalog.py \
  --round 'Jornada 37' --round 'Jornada 38' --round 'Semifinales' \
  --out captures/catalog_17073_53271_remaining.har
```

La navegación inicial puede observar otras respuestas, pero solo se seleccionan las vistas solicitadas. Si se interrumpe, se guarda lo observado; usar otra ruta para un nuevo intento. Los nombres de las rondas deben coincidir exactamente con las opciones observadas.

Combinar y validar sin modificar las capturas:

```bash
python acquisition/discover_matches.py --tournament-id 17073 --season 53271 \
  --har captures/catalog_17073_53271.har \
  --har captures/catalog_17073_53271_round36_validation.har \
  --har captures/catalog_17073_53271_remaining.har \
  --links captures/catalog_17073_53271.links.json \
  --links captures/catalog_17073_53271_round36_validation.links.json \
  --links captures/catalog_17073_53271_remaining.links.json \
  --output data/catalogs/catalog_17073_53271
```

Se fusionan respuestas y enlaces idénticos. Las respuestas diferentes de una misma ruta y las URL distintas de un mismo ID producen error, sin descartar información silenciosamente. Se comprueban identidad, integridad y cobertura de todas las rutas anunciadas; las rutas ausentes o incompletas impiden la exportación completa. El resumen informa de observaciones, duplicados, conflictos y campos desconocidos. La cobertura solo acredita las rutas anunciadas, no la integridad de los datos del proveedor. Si falta el listado de temporadas, el identificador numérico se contrasta con los metadatos de los eventos.

Para procesar solo la captura original, añadir `--allow-partial` y pasar únicamente su HAR y sus enlaces. Los partidos aplazados y sus nuevas fechas tienen ID distintos y se conservan como eventos diferentes.
