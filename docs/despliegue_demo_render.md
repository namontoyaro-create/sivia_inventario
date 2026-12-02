# Preparación de SIVIA de demostración en Render

Esta configuración crea un Web Service, no una base de datos ni cuentas. El
archivo `render.yaml` está preparado para Render Free, con despliegues
automáticos desactivados. No incluye credenciales ni archivos locales.

## Antes de publicar

1. Revisar los archivos ya rastreados en `datos/imagenes/`: `.gitignore` no
   oculta archivos que Git ya conoce. No publicar fotos privadas.
2. Revisar los cambios locales antes de cualquier commit. No subir `.env`,
   SQLite, evidencias, respaldos, datos personales ni pesos sin autorización.
3. Preparar una base PostgreSQL externa nueva y exclusiva para demostración.
   No apuntar el servicio a la base real ni copiar los datos reales. Aplicar
   la migración controlada solo después de verificar el destino; PostgreSQL no
   recibe automáticamente los ocho productos simulados de SQLite.
4. Asegurar que los pesos YOLO estén disponibles en Render mediante un
   mecanismo autorizado y verificado. Los archivos `.pt` actuales están
   ignorados por Git y no llegarán por el repositorio. La configuración
   propuesta no descarga ni publica pesos automáticamente.

## Inicializar el catálogo en Neon

Desde el panel de Neon, confirma personalmente que el endpoint seleccionado
pertenece al proyecto `sivia-demo`. El nombre de proyecto no puede comprobarse
solo a partir de la URL PostgreSQL. En Git Bash, introduce `DATABASE_URL` de
forma oculta y el host de ese endpoint en `SIVIA_DEMO_NEON_HOST`. No copies
credenciales en archivos ni en conversaciones.

```bash
read -rs -p 'DATABASE_URL: ' DATABASE_URL; echo
export DATABASE_URL
read -r -p 'SIVIA_DEMO_NEON_HOST: ' SIVIA_DEMO_NEON_HOST
export SIVIA_DEMO_NEON_HOST
if poetry run python -c 'import os; from sivia_inventario.importar_catalogo_demo import validar_destino; from sivia_inventario.migraciones_postgres import aplicar_migraciones_postgres; validar_destino(os.environ["DATABASE_URL"], os.environ["SIVIA_DEMO_NEON_HOST"]); print("Versión de esquema:", aplicar_migraciones_postgres())'; then
  poetry run python -m sivia_inventario.importar_catalogo_demo --confirmar-demo
else
  echo 'Migración detenida; no se importó el catálogo.'
fi
unset DATABASE_URL SIVIA_DEMO_NEON_HOST
```

Detén el procedimiento si falla cualquier comando: no conectes Render aún.
La migración solo crea el esquema. El importador exige SSL, un host Neon
confirmado y una transacción; rechaza productos incompatibles. Una repetición
no duplica productos ni sobrescribe cambios de stock hechos después de la carga
inicial. No acredita por sí mismo a qué proyecto Neon pertenece el endpoint.

## Crear el servicio

En Render: **New → Web Service → conectar GitHub → seleccionar el repositorio
privado**. Si se usa Blueprint, seleccionar el repositorio con `render.yaml`.
El comando de inicio es:

```sh
poetry run uvicorn sivia_inventario.web:app --host 0.0.0.0 --port $PORT
```

En las variables privadas del servicio, configurar `DATABASE_URL` con la base
de demostración y `SIVIA_BOOTSTRAP_TOKEN` con un valor aleatorio. El Blueprint
genera `SIVIA_SESION_SECRETA`; no compartir ninguno de estos valores. Mantener
`SIVIA_ENTORNO=produccion`, `SIVIA_HTTPS_ONLY=1` y no configurar
`SIVIA_SIN_AUTENTICACION`. Crear el primer administrador desde la pantalla
protegida, con una contraseña elegida por la persona administradora.

## Limitaciones pendientes

- Render Free pierde archivos locales al reiniciar o entrar en reposo. Una
  base PostgreSQL externa conserva los registros, pero las fotos, evidencias y
  anotaciones que se guarden en el disco local seguirán siendo temporales.
- El modelo YOLO y Faster-Whisper pueden superar los recursos disponibles en
  Free. No se ha comprobado el consumo ni la instalación Linux en Render.
- Solo se puede verificar el despliegue cuando el servicio, la base exclusiva
  de demostración y el mecanismo de entrega del modelo estén configurados.
- No hay que usar una foto de prueba para actualizar stock automáticamente.
