# Ensayo de migración de datos SIVIA

La herramienta `sivia_inventario.migrar_datos_prueba` está limitada a ensayos
locales en `sivia_pruebas` y un esquema independiente con nombre generado para
pruebas. No migra ni admite la base principal. El ensayo de una copia real solo
debe realizarse con autorización y en una instalación local protegida.

El ensayo abre una base SQLite ficticia en modo solo lectura, verifica su
integridad y claves foráneas, compara las columnas, exige el destino vacío y
copia en orden de dependencias dentro de una transacción PostgreSQL. Comprueba
los conteos y el stock total y por producto. Conserva identificadores, roles y
valores de autenticación sin mostrarlos. Reinicia las secuencias mediante
`ALTER SEQUENCE`, dentro de la transacción. Si falla, la copia se revierte.

Las tablas de versiones de esquema no se copian: SQLite y PostgreSQL tienen
versiones propias. Las referencias a evidencias y fotografías se copian como
datos, pero los archivos no se copian ni se comprueba aquí su existencia.

Para ensayar con PostgreSQL, usa una base local `sivia_pruebas` y configura
`TEST_DATABASE_URL` sin contraseña en la URL. Introduce `PGPASSWORD` de forma
privada en la terminal. Ejecuta `poetry run pytest tests/test_postgres.py -q -rs
-p no:cacheprovider`; la prueba crea un esquema temporal y lo retira después.
No pegues credenciales, hashes ni sales en informes o repositorios.

Para un respaldo SQLite autorizado, `python -m sivia_inventario.ensayar_copia_sqlite
--origen RUTA_DEL_RESPALDO` crea un esquema aislado en `sivia_pruebas`, ensaya
la copia y pide la contraseña de `camiromero` sin mostrarla para verificar el
acceso. Borra el esquema temporal creado al finalizar; si se interrumpe el
proceso abruptamente, podría quedar un esquema temporal con datos sensibles que
deberá revisar el administrador. No escribe en la base principal.

Antes de plantear una migración real: detener escrituras; respaldar SQLite con
la API de respaldo existente y comprobar `PRAGMA integrity_check`; respaldar
PostgreSQL con `pg_dump` y verificar la restauración en una base aislada;
ensayar con copias; comparar cantidades, relaciones, roles y existencias por
producto; y comprobar autenticación y operaciones. Mantener los respaldos en
una ubicación privada y fuera de Git. Solo tras revisar esos resultados y
autorizar el cambio se debe diseñar y validar el procedimiento de producción.

Ante un fallo, conservar SQLite como fuente original y no cambiar la selección
de base de SIVIA. Para recuperar PostgreSQL, restaurar el respaldo probado en
un destino apropiado siguiendo un procedimiento revisado; no borrar ni
sobrescribir datos sin verificar el destino y contar con autorización.
