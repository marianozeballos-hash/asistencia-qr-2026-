# App de asistencia con QR dinámico - versión 2

## Qué hace
- Crea materias o comisiones.
- Permite cargar el padrón de alumnos por materia.
- Permite dejar cargado todo el cronograma de clases:
  - manualmente, una fecha por línea
  - o generándolo entre dos fechas por día de cursada
- Abre una clase y muestra un QR que cambia cada 10 segundos.
- El alumno escanea el QR y escribe su apellido y nombre.
- Valida que el alumno exista en el padrón.
- Marca **presentes** por QR y deja al resto como **ausentes**.
- Permite hacer **correcciones manuales** por alumno y por clase.
- Muestra:
  - reporte por clase
  - reporte por mes
  - informe matricial por alumno con cada clase como columna y una columna final con el **total de ausentes**

## Instalación local
```bash
python -m venv .venv
source .venv/bin/activate   # en Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Abrir en navegador: `http://127.0.0.1:5000`

## Flujo recomendado
1. Crear la materia.
2. Cargar el padrón de alumnos.
3. Cargar o generar el cronograma completo.
4. Abrir la clase del día.
5. Proyectar el QR.
6. Revisar el detalle y corregir manualmente si hace falta.
7. Consultar el informe mensual o el informe completo por alumno.

## Estructura de datos
- `courses`: materias
- `students`: padrón por materia
- `sessions`: clases del cronograma
- `attendance_records`: estado por alumno y por clase (`present` / `absent`)

## Variables de entorno útiles
- `APP_SECRET`
- `QR_SECRET`
- `APP_TIMEZONE=America/Argentina/Buenos_Aires`
- `QR_INTERVAL_SECONDS=10`
- `DB_PATH=/ruta/a/attendance.db`

## Deploy en Render
1. Subí el proyecto a GitHub.
2. Creá un Web Service en Render.
3. Usá el `render.yaml` incluido.
4. Configurá las variables de entorno.

## Mejoras posibles
- importación de padrón desde CSV/Excel
- exportación a Excel
- login docente
- múltiples docentes por materia
- control por comisión / turno / aula
- validación por ubicación o Wi‑Fi
