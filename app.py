import csv
import io
import os
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pyotp
import qrcode
from flask import Flask, flash, g, redirect, render_template, request, send_file, url_for

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get('DB_PATH', os.path.join(BASE_DIR, 'attendance.db'))
APP_SECRET = os.environ.get('APP_SECRET', 'cambia-esta-clave')
QR_SECRET = os.environ.get('QR_SECRET', 'JBSWY3DPEHPK3PXP')
TIMEZONE = os.environ.get('APP_TIMEZONE', 'America/Argentina/Buenos_Aires')
QR_INTERVAL = int(os.environ.get('QR_INTERVAL_SECONDS', '10'))

app = Flask(__name__)
app.config['SECRET_KEY'] = APP_SECRET


# ---------- DB ----------
def get_db():
    if 'db' not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute('PRAGMA foreign_keys = ON')
    return g.db


@app.teardown_appcontext
def close_db(error=None):
    db = g.pop('db', None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.execute('PRAGMA foreign_keys = ON')
    db.executescript(
        '''
        CREATE TABLE IF NOT EXISTS courses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS students (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL,
            full_name TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            UNIQUE(course_id, full_name),
            FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL,
            class_date TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            is_open INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            UNIQUE(course_id, class_date, label),
            FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS attendance_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'absent',
            source TEXT NOT NULL DEFAULT 'default',
            submitted_at TEXT,
            notes TEXT,
            UNIQUE(session_id, student_id),
            FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE,
            FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE
        );
        '''
    )
    db.commit()
    db.close()


# ---------- Helpers ----------
def now_local() -> datetime:
    return datetime.now(ZoneInfo(TIMEZONE))


def totp():
    return pyotp.TOTP(QR_SECRET, interval=QR_INTERVAL)


def valid_code(code: str) -> bool:
    return totp().verify(code, valid_window=1)


def normalize_name(name: str) -> str:
    return ' '.join((name or '').strip().split())


def ensure_attendance_records_for_course(db: sqlite3.Connection, course_id: int):
    db.execute(
        '''
        INSERT OR IGNORE INTO attendance_records(session_id, student_id, status, source)
        SELECT s.id, st.id, 'absent', 'default'
        FROM sessions s
        JOIN students st ON st.course_id = s.course_id
        WHERE s.course_id = ? AND st.active = 1
        ''',
        (course_id,),
    )


def ensure_attendance_for_session(db: sqlite3.Connection, session_id: int):
    db.execute(
        '''
        INSERT OR IGNORE INTO attendance_records(session_id, student_id, status, source)
        SELECT s.id, st.id, 'absent', 'default'
        FROM sessions s
        JOIN students st ON st.course_id = s.course_id
        WHERE s.id = ? AND st.active = 1
        ''',
        (session_id,),
    )


def get_course(db, course_id: int):
    return db.execute('SELECT * FROM courses WHERE id = ?', (course_id,)).fetchone()


def month_label(yyyy_mm: str) -> str:
    if not yyyy_mm:
        return 'Todos'
    year, month = yyyy_mm.split('-')
    return f'{month}/{year}'


def parse_dates_from_text(text: str):
    dates = []
    for raw in (text or '').replace(';', '\n').splitlines():
        value = raw.strip()
        if not value:
            continue
        date.fromisoformat(value)
        dates.append(value)
    return dates


# ---------- Routes ----------
@app.route('/')
def home():
    db = get_db()
    courses = db.execute(
        '''
        SELECT c.*, 
               (SELECT COUNT(*) FROM students st WHERE st.course_id = c.id AND st.active = 1) AS students_count,
               (SELECT COUNT(*) FROM sessions s WHERE s.course_id = c.id) AS sessions_count
        FROM courses c
        ORDER BY c.id DESC
        '''
    ).fetchall()
    open_sessions = db.execute(
        '''
        SELECT s.id, s.class_date, s.label, c.name AS course_name
        FROM sessions s
        JOIN courses c ON c.id = s.course_id
        WHERE s.is_open = 1
        ORDER BY s.class_date DESC, s.id DESC
        '''
    ).fetchall()
    return render_template('home.html', courses=courses, open_sessions=open_sessions, qr_interval=QR_INTERVAL)


@app.route('/course/create', methods=['POST'])
def create_course():
    name = normalize_name(request.form.get('name', ''))
    if not name:
        flash('Ingresá el nombre de la materia.')
        return redirect(url_for('home'))
    db = get_db()
    db.execute('INSERT INTO courses(name, created_at) VALUES (?, ?)', (name, now_local().isoformat()))
    db.commit()
    flash('Materia creada.')
    return redirect(url_for('home'))


@app.route('/course/<int:course_id>')
def course_detail(course_id):
    db = get_db()
    course = get_course(db, course_id)
    if not course:
        return 'Materia no encontrada', 404
    students = db.execute(
        'SELECT * FROM students WHERE course_id = ? AND active = 1 ORDER BY full_name COLLATE NOCASE',
        (course_id,),
    ).fetchall()
    sessions = db.execute(
        '''
        SELECT s.*, 
               SUM(CASE WHEN ar.status = 'present' THEN 1 ELSE 0 END) AS present_count,
               SUM(CASE WHEN ar.status = 'absent' THEN 1 ELSE 0 END) AS absent_count
        FROM sessions s
        LEFT JOIN attendance_records ar ON ar.session_id = s.id
        WHERE s.course_id = ?
        GROUP BY s.id
        ORDER BY s.class_date ASC, s.id ASC
        ''',
        (course_id,),
    ).fetchall()
    months = db.execute(
        '''
        SELECT DISTINCT substr(class_date, 1, 7) AS month
        FROM sessions
        WHERE course_id = ?
        ORDER BY month DESC
        ''',
        (course_id,),
    ).fetchall()
    return render_template('course_detail.html', course=course, students=students, sessions=sessions, months=months)


@app.route('/course/<int:course_id>/students/add', methods=['POST'])
def add_students(course_id):
    db = get_db()
    course = get_course(db, course_id)
    if not course:
        return 'Materia no encontrada', 404

    pasted = request.form.get('students_text', '')
    names = []
    for line in pasted.replace(';', '\n').splitlines():
        name = normalize_name(line)
        if name:
            names.append(name)
    if not names:
        flash('Pegá al menos un alumno, uno por línea.')
        return redirect(url_for('course_detail', course_id=course_id))

    inserted = 0
    for name in names:
        cur = db.execute(
            'INSERT OR IGNORE INTO students(course_id, full_name, created_at) VALUES (?, ?, ?)',
            (course_id, name, now_local().isoformat()),
        )
        inserted += cur.rowcount
    ensure_attendance_records_for_course(db, course_id)
    db.commit()
    flash(f'Se agregaron {inserted} alumnos.')
    return redirect(url_for('course_detail', course_id=course_id))


@app.route('/course/<int:course_id>/schedule/add', methods=['POST'])
def add_schedule(course_id):
    db = get_db()
    course = get_course(db, course_id)
    if not course:
        return 'Materia no encontrada', 404

    dates_text = request.form.get('dates_text', '')
    label_prefix = normalize_name(request.form.get('label_prefix', 'Clase'))
    try:
        dates = parse_dates_from_text(dates_text)
    except ValueError:
        flash('Las fechas deben estar en formato AAAA-MM-DD, una por línea.')
        return redirect(url_for('course_detail', course_id=course_id))

    if not dates:
        flash('Ingresá al menos una fecha.')
        return redirect(url_for('course_detail', course_id=course_id))

    inserted = 0
    for idx, class_date in enumerate(dates, start=1):
        label = f'{label_prefix} {idx}' if label_prefix else ''
        cur = db.execute(
            'INSERT OR IGNORE INTO sessions(course_id, class_date, label, created_at, is_open) VALUES (?, ?, ?, ?, 0)',
            (course_id, class_date, label, now_local().isoformat()),
        )
        inserted += cur.rowcount
    ensure_attendance_records_for_course(db, course_id)
    db.commit()
    flash(f'Se agregaron {inserted} clases al cronograma.')
    return redirect(url_for('course_detail', course_id=course_id))


@app.route('/course/<int:course_id>/schedule/generate', methods=['POST'])
def generate_schedule(course_id):
    db = get_db()
    course = get_course(db, course_id)
    if not course:
        return 'Materia no encontrada', 404

    start = request.form.get('start_date', '')
    end = request.form.get('end_date', '')
    weekdays = request.form.getlist('weekdays')
    label_prefix = normalize_name(request.form.get('label_prefix', 'Clase'))
    if not (start and end and weekdays):
        flash('Completá fecha inicial, final y al menos un día de cursada.')
        return redirect(url_for('course_detail', course_id=course_id))

    start_d = date.fromisoformat(start)
    end_d = date.fromisoformat(end)
    weekday_set = {int(x) for x in weekdays}
    inserted = 0
    n = 0
    current = start_d
    while current <= end_d:
        if current.weekday() in weekday_set:
            n += 1
            label = f'{label_prefix} {n}' if label_prefix else ''
            cur = db.execute(
                'INSERT OR IGNORE INTO sessions(course_id, class_date, label, created_at, is_open) VALUES (?, ?, ?, ?, 0)',
                (course_id, current.isoformat(), label, now_local().isoformat()),
            )
            inserted += cur.rowcount
        current += timedelta(days=1)
    ensure_attendance_records_for_course(db, course_id)
    db.commit()
    flash(f'Se generaron {inserted} clases.')
    return redirect(url_for('course_detail', course_id=course_id))


@app.route('/session/create', methods=['POST'])
def create_session():
    course_id = int(request.form.get('course_id'))
    class_date = request.form.get('class_date') or now_local().date().isoformat()
    label = normalize_name(request.form.get('label', ''))
    db = get_db()
    db.execute(
        'INSERT OR IGNORE INTO sessions(course_id, class_date, label, created_at, is_open) VALUES (?, ?, ?, ?, 1)',
        (course_id, class_date, label, now_local().isoformat()),
    )
    session = db.execute(
        'SELECT id FROM sessions WHERE course_id = ? AND class_date = ? AND label = ?',
        (course_id, class_date, label),
    ).fetchone()
    ensure_attendance_for_session(db, session['id'])
    db.execute('UPDATE sessions SET is_open = 1 WHERE id = ?', (session['id'],))
    db.commit()
    flash('Clase lista y abierta para tomar asistencia.')
    return redirect(url_for('session_qr', session_id=session['id']))


@app.route('/session/<int:session_id>/open', methods=['POST'])
def open_session(session_id):
    db = get_db()
    row = db.execute('SELECT course_id FROM sessions WHERE id = ?', (session_id,)).fetchone()
    if not row:
        return 'Clase no encontrada', 404
    ensure_attendance_for_session(db, session_id)
    db.execute('UPDATE sessions SET is_open = 1 WHERE id = ?', (session_id,))
    db.commit()
    flash('Clase abierta.')
    return redirect(url_for('session_qr', session_id=session_id))


@app.route('/session/<int:session_id>/close', methods=['POST'])
def close_session(session_id):
    db = get_db()
    db.execute('UPDATE sessions SET is_open = 0 WHERE id = ?', (session_id,))
    db.commit()
    flash('Clase cerrada.')
    return redirect(url_for('report_session_detail', session_id=session_id))


@app.route('/session/<int:session_id>/qr')
def session_qr(session_id):
    db = get_db()
    session = db.execute(
        '''
        SELECT s.id, s.class_date, s.label, s.is_open, c.name AS course_name, c.id AS course_id
        FROM sessions s
        JOIN courses c ON c.id = s.course_id
        WHERE s.id = ?
        ''',
        (session_id,),
    ).fetchone()
    if not session:
        return 'Clase no encontrada', 404
    ensure_attendance_for_session(db, session_id)
    db.commit()
    present_count = db.execute(
        "SELECT COUNT(*) AS qty FROM attendance_records WHERE session_id = ? AND status = 'present'",
        (session_id,),
    ).fetchone()['qty']
    total_count = db.execute(
        'SELECT COUNT(*) AS qty FROM attendance_records WHERE session_id = ?',
        (session_id,),
    ).fetchone()['qty']
    return render_template('session_qr.html', session=session, qr_interval=QR_INTERVAL, present_count=present_count, total_count=total_count)


@app.route('/qr-image/<int:session_id>.png')
def qr_image(session_id):
    db = get_db()
    session = db.execute('SELECT id, is_open FROM sessions WHERE id = ?', (session_id,)).fetchone()
    if not session:
        return 'Clase no encontrada', 404
    code = totp().now()
    target = request.url_root.rstrip('/') + url_for('student_form', session_id=session_id) + f'?code={code}'
    img = qrcode.make(target)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    return send_file(buf, mimetype='image/png', max_age=0)


@app.route('/a/<int:session_id>', methods=['GET', 'POST'])
def student_form(session_id):
    db = get_db()
    session = db.execute(
        '''
        SELECT s.id, s.class_date, s.label, s.is_open, c.name AS course_name, c.id AS course_id
        FROM sessions s
        JOIN courses c ON c.id = s.course_id
        WHERE s.id = ?
        ''',
        (session_id,),
    ).fetchone()
    if not session:
        return 'Clase no encontrada', 404

    if request.method == 'GET':
        code = request.args.get('code', '')
        return render_template('student_form.html', session=session, code=code)

    student_name = normalize_name(request.form.get('student_name', ''))
    code = request.form.get('code', '').strip()

    if not session['is_open']:
        return render_template('message.html', title='Clase cerrada', message='Esta clase ya no admite registros.'), 400
    if not student_name:
        return render_template('message.html', title='Dato faltante', message='Debés escribir apellido y nombre.'), 400
    if not valid_code(code):
        return render_template('message.html', title='QR vencido', message='El código QR venció. Volvé a escanear el QR de la pantalla.'), 400

    ensure_attendance_for_session(db, session_id)
    student = db.execute(
        'SELECT id, full_name FROM students WHERE course_id = ? AND lower(full_name) = lower(?) AND active = 1',
        (session['course_id'], student_name),
    ).fetchone()
    if not student:
        return render_template('message.html', title='Alumno no encontrado', message='Ese alumno no figura en el padrón de esta materia. Debe coincidir con apellido y nombre cargados.'), 400

    db.execute(
        '''
        UPDATE attendance_records
        SET status = 'present', source = 'qr', submitted_at = ?, notes = NULL
        WHERE session_id = ? AND student_id = ?
        ''',
        (now_local().isoformat(), session_id, student['id']),
    )
    db.commit()
    return render_template('message.html', title='Asistencia registrada', message=f'La asistencia de {student["full_name"]} fue tomada correctamente.')


@app.route('/session/<int:session_id>/attendance/<int:student_id>', methods=['POST'])
def update_attendance(session_id, student_id):
    status = request.form.get('status', 'absent')
    notes = normalize_name(request.form.get('notes', ''))
    if status not in {'present', 'absent'}:
        status = 'absent'
    db = get_db()
    ensure_attendance_for_session(db, session_id)
    db.execute(
        '''
        UPDATE attendance_records
        SET status = ?, source = 'manual', submitted_at = ?, notes = ?
        WHERE session_id = ? AND student_id = ?
        ''',
        (status, now_local().isoformat(), notes or None, session_id, student_id),
    )
    db.commit()
    flash('Asistencia corregida manualmente.')
    return redirect(url_for('report_session_detail', session_id=session_id))


@app.route('/reports/classes')
def report_classes():
    db = get_db()
    rows = db.execute(
        '''
        SELECT s.id, s.class_date, s.label, s.is_open,
               c.id AS course_id, c.name AS course_name,
               SUM(CASE WHEN ar.status = 'present' THEN 1 ELSE 0 END) AS present_count,
               SUM(CASE WHEN ar.status = 'absent' THEN 1 ELSE 0 END) AS absent_count,
               COUNT(ar.id) AS total_students
        FROM sessions s
        JOIN courses c ON c.id = s.course_id
        LEFT JOIN attendance_records ar ON ar.session_id = s.id
        GROUP BY s.id, s.class_date, s.label, s.is_open, c.id, c.name
        ORDER BY s.class_date DESC, s.id DESC
        '''
    ).fetchall()
    return render_template('report_classes.html', rows=rows)


@app.route('/reports/session/<int:session_id>')
def report_session_detail(session_id):
    db = get_db()
    session = db.execute(
        '''
        SELECT s.id, s.class_date, s.label, s.is_open, c.name AS course_name, c.id AS course_id
        FROM sessions s
        JOIN courses c ON c.id = s.course_id
        WHERE s.id = ?
        ''',
        (session_id,),
    ).fetchone()
    if not session:
        return 'Clase no encontrada', 404

    ensure_attendance_for_session(db, session_id)
    db.commit()

    rows = db.execute(
        '''
        SELECT st.id AS student_id,
               st.full_name,
               ar.status,
               ar.source,
               ar.submitted_at,
               ar.notes,
               (
                   SELECT COUNT(*)
                   FROM attendance_records ar2
                   JOIN sessions s2 ON s2.id = ar2.session_id
                   WHERE s2.course_id = s.course_id AND ar2.student_id = st.id AND ar2.status = 'absent'
               ) AS total_absences
        FROM attendance_records ar
        JOIN students st ON st.id = ar.student_id
        JOIN sessions s ON s.id = ar.session_id
        WHERE ar.session_id = ?
        ORDER BY st.full_name COLLATE NOCASE ASC
        ''',
        (session_id,),
    ).fetchall()
    return render_template('report_session_detail.html', session=session, rows=rows)


@app.route('/reports/months')
def report_months():
    db = get_db()
    rows = db.execute(
        '''
        SELECT substr(s.class_date, 1, 7) AS month,
               c.id AS course_id,
               c.name AS course_name,
               COUNT(DISTINCT s.id) AS classes_count,
               SUM(CASE WHEN ar.status = 'present' THEN 1 ELSE 0 END) AS total_present,
               SUM(CASE WHEN ar.status = 'absent' THEN 1 ELSE 0 END) AS total_absent
        FROM sessions s
        JOIN courses c ON c.id = s.course_id
        LEFT JOIN attendance_records ar ON ar.session_id = s.id
        GROUP BY substr(s.class_date, 1, 7), c.id, c.name
        ORDER BY month DESC, c.name ASC
        '''
    ).fetchall()
    return render_template('report_months.html', rows=rows, month_label=month_label)


@app.route('/reports/course/<int:course_id>/matrix')
def report_course_matrix(course_id):
    db = get_db()
    course = get_course(db, course_id)
    if not course:
        return 'Materia no encontrada', 404

    month = request.args.get('month', '').strip()
    params = [course_id]
    session_sql = 'SELECT id, class_date, label FROM sessions WHERE course_id = ?'
    if month:
        session_sql += ' AND substr(class_date, 1, 7) = ?'
        params.append(month)
    session_sql += ' ORDER BY class_date ASC, id ASC'
    sessions = db.execute(session_sql, params).fetchall()

    students = db.execute(
        'SELECT id, full_name FROM students WHERE course_id = ? AND active = 1 ORDER BY full_name COLLATE NOCASE ASC',
        (course_id,),
    ).fetchall()

    attendance_map = defaultdict(dict)
    total_absences_map = {st['id']: 0 for st in students}

    if sessions and students:
        session_ids = ','.join('?' for _ in sessions)
        rows = db.execute(
            f'''
            SELECT ar.session_id, ar.student_id, ar.status
            FROM attendance_records ar
            WHERE ar.session_id IN ({session_ids})
            ''',
            [s['id'] for s in sessions],
        ).fetchall()
        for row in rows:
            attendance_map[row['student_id']][row['session_id']] = row['status']
            if row['status'] == 'absent':
                total_absences_map[row['student_id']] += 1

    return render_template(
        'report_course_matrix.html',
        course=course,
        sessions=sessions,
        students=students,
        attendance_map=attendance_map,
        total_absences_map=total_absences_map,
        selected_month=month,
        month_label=month_label,
    )


@app.route('/health')
def health():
    return {
        'ok': True,
        'timezone': TIMEZONE,
        'window_seconds': QR_INTERVAL,
        'db_path': DB_PATH,
        'date': now_local().date().isoformat(),
    }


if __name__ == '__main__':
    init_db()
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', '5000')))
